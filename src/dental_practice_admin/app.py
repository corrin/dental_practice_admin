"""Staff pages: configured tasks, recent runs, and one run's result.

A storage connection is opened per request. These endpoints are sync, so FastAPI serves each
one on a threadpool thread, and a SQLite connection may only be used from the thread that
created it -- a connection shared across requests raises as soon as two threads are involved.
Opening one per request costs nothing next to a page render.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import httpx2 as httpx
from chatkit.server import StreamingResult
from fastapi import APIRouter, Depends, FastAPI, Form, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from dental_practice_admin import akahu, principle, schedules, sms_bridge, task_files
from dental_practice_admin.audit import Audit
from dental_practice_admin.auth import (
    SESSION_MAX_AGE_SECONDS,
    AccessControl,
    CurrentStaff,
    StaffUser,
    build_oauth,
)
from dental_practice_admin.auth import router as auth_router
from dental_practice_admin.chat import ChatDeps, StaffChatServer, model_for
from dental_practice_admin.chat_store import SqliteChatStore
from dental_practice_admin.config import Environment, Settings, SignIn, current_settings
from dental_practice_admin.scripts import load_draft, printable_path
from dental_practice_admin.sms_bridge import PHONE_INTERVAL, SmsBridge
from dental_practice_admin.storage import Storage, TaskRun
from dental_practice_admin.task_ui import router as task_router

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def local_time(stamp: str | None, precise: bool = False) -> str:
    """A stored UTC instant as NZ time for staff, or "never"."""
    if stamp is None:
        return "never"
    pattern = "%d %b %Y, %H:%M:%S %Z" if precise else "%a %d %b, %I:%M %p"
    return datetime.fromisoformat(stamp).astimezone(akahu.NZ).strftime(pattern)


TEMPLATES.env.globals["local_time"] = local_time
TEMPLATES.env.globals["poll_seconds"] = PHONE_INTERVAL

settings = current_settings


def storage(
    configured: Annotated[Settings, Depends(settings)],
) -> Iterator[Storage]:
    """A connection for one request, opened on the thread that will use it."""
    store = Storage(configured.database_path)
    try:
        yield store
    finally:
        store.close()


def render(request: Request, template: str, staff: StaffUser, configured: Settings,
           store: Storage, **context: Any) -> HTMLResponse:
    """Every staff page displays the same identity, environment, warnings and attention."""
    return TEMPLATES.TemplateResponse(request, template, {
        "staff": staff, "environment": configured.environment,
        "is_fake": configured.environment is Environment.FAKE,
        "chatkit_domain_key": configured.chatkit_domain_key,
        "interface_warnings": store.interface_warnings(),
        "reviews_enabled": bool(configured.sms_review_key.get_secret_value() and not staff.is_fake),
        "attention": schedules.attention(configured, store), **context})


router = APIRouter()


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    configured: Settings = app.state.settings
    if configured.environment is not Environment.PRODUCTION:
        yield
        return

    async def check_build() -> None:
        try:
            build = await asyncio.to_thread(principle.check_web_build, configured)
            if build not in principle.ACCEPTED_WEB_BUILDS:
                logging.warning("Principle web build needs review: %s", build or "unreadable")
        except Exception:
            logging.exception("Principle web build check failed")

    async def watch_phone() -> None:
        if configured.sms_bridge_url and configured.sms_bridge_api_key.get_secret_value():
            async with SmsBridge(configured) as bridge:
                async for warning in bridge.phone_warnings():
                    app.state.phone_unavailable = warning is None
                    if warning is not None:
                        app.state.phone_warning = not warning.up
                        app.state.review_count = warning.review_count

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(check_build())
        monitor = tasks.create_task(watch_phone())
        try:
            yield
        finally:
            monitor.cancel()


def create_app(configured: Settings | None = None) -> FastAPI:
    """Resolve one configuration and protect all routes before accepting requests."""
    configured = configured if configured is not None else Settings()
    configured.require_web_configured()
    app = FastAPI(title="Dental Practice Admin", lifespan=_lifespan)
    app.state.phone_warning = None
    app.state.phone_unavailable = False
    app.state.review_count = 0
    app.state.settings = configured
    app.add_middleware(AccessControl, settings=configured)
    if configured.sign_in is SignIn.GOOGLE:
        app.state.oauth = build_oauth(configured)
        app.add_middleware(
            SessionMiddleware,
            secret_key=configured.session_secret.get_secret_value(),
            https_only=True,
            same_site="lax",
            max_age=SESSION_MAX_AGE_SECONDS,
        )
    else:
        logging.getLogger(__name__).warning(
            "GOOGLE LOGIN DISABLED: anyone reaching this application has developer access"
        )
    # Imported here because the reconcile pages build on this module's render and storage.
    from dental_practice_admin.reconcile import router as reconcile_router

    app.include_router(auth_router)
    app.include_router(router)
    app.include_router(task_router)
    app.include_router(reconcile_router)
    return app


@router.get("/assets/{name}")
def asset(name: str) -> FileResponse:
    """Serve the pinned frontend libraries installed with npm."""
    files = {"bootstrap.css": "bootstrap/dist/css/bootstrap.min.css",
               "forms.js": "@json-editor/json-editor/dist/jsoneditor.js"}
    if name not in files:
        raise HTTPException(404)
    return FileResponse(Path("node_modules") / files[name])


@router.get("/health")
def health(
    request: Request, configured: Annotated[Settings, Depends(settings)]
) -> dict[str, object]:
    """Readiness for scripts/verify.ps1.

    `baseUrl` is the origin this process believes staff reach it on. Behind Caddy it must be the
    public hostname; if it reports the socket, uvicorn is not honouring the proxy headers and the
    Google redirect will be built wrong.
    """
    store = Storage(configured.database_path)
    store.close()
    return {
        "status": "ok",
        "principle": configured.environment.value,
        "baseUrl": configured.public_origin(request),
    }


@router.get("/banners", response_class=HTMLResponse)
def banners(
    request: Request,
    staff: CurrentStaff,
    configured: Annotated[Settings, Depends(settings)],
    store: Annotated[Storage, Depends(storage)],
) -> HTMLResponse:
    """The banners alone, as every staff page shows them, for a page left open."""
    return render(request, "_banners.html", staff, configured, store)


def require_reviews(request: Request, staff: CurrentStaff) -> Settings:
    """Review decisions need a real staff identity, even on a developer installation."""
    config: Settings = request.app.state.settings
    if staff.is_fake or not config.sms_review_key.get_secret_value():
        raise HTTPException(403, "Text reviews require staff sign-in and local setup.")
    if request.method == "POST" and request.headers.get("origin") != config.public_origin(request):
        raise HTTPException(403, "Open this review in Practice Admin.")
    return config


ReviewSettings = Annotated[Settings, Depends(require_reviews)]


@router.get("/sms-reviews", response_class=HTMLResponse)
@router.get("/sms-reviews/{bridge_id}", response_class=HTMLResponse)
async def reviews(request: Request, staff: CurrentStaff, configured: ReviewSettings,
                  bridge_id: UUID | None = None) -> HTMLResponse:
    """Only fetch message content when a staff member opens one review."""
    context: dict[str, Any] = {}
    code = 200
    try:
        async with sms_bridge.review_client(configured) as client:
            if not bridge_id or "saved" in request.query_params:
                listing = (await client.get("")).raise_for_status()
                records = sms_bridge.ReviewList.model_validate_json(listing.content).items
                context["records"] = records
                request.app.state.review_count = sum(i.review is None for i in records)
            if bridge_id:
                response = await client.get(str(bridge_id))
        if bridge_id and response.status_code == 404:
            context["error"] = "Review unavailable. Check the list before taking action."
            code = 404
        elif bridge_id:
            response.raise_for_status()
            detail = sms_bridge.ReviewDetail.model_validate_json(response.content)
            if detail.item.bridge_id != bridge_id:
                raise ValueError("Review mismatch")
            context["detail"] = detail
    except (httpx.HTTPError, ValueError):
        context["error"] = "Text reviews are unavailable. Refresh to try again."
        code = 503

    def show() -> HTMLResponse:
        with closing(Storage(configured.database_path)) as store:
            page = render(request, "sms_reviews.html", staff, configured, store, **context)
            page.status_code = code
            return page

    return await asyncio.to_thread(show)


@router.post("/sms-reviews/{bridge_id}")
async def mark_reviewed(bridge_id: UUID, staff: CurrentStaff,
                        configured: ReviewSettings, attempt: Annotated[int, Form(ge=0)],
                        reason: Annotated[sms_bridge.Reason, Form()]) -> Response:
    """The bridge records the decision once per submission attempt."""
    try:
        async with sms_bridge.review_client(configured) as client:
            response = await client.post(str(bridge_id), json={
                "reviewer": staff.email, "attempt": attempt, "reason": reason})
        if response.status_code not in {404, 409}:
            sms_bridge.Decision.model_validate_json(response.raise_for_status().content)
    except (httpx.HTTPError, ValueError):
        return HTMLResponse(
            f'<p>Could not verify the decision. <a href="/sms-reviews/{bridge_id}">'
            'Reopen the review</a> to check whether it was saved.</p>', status_code=503)
    suffix = "?changed=1" if response.status_code in {404, 409} else "?saved=1"
    return RedirectResponse(f"/sms-reviews/{bridge_id}{suffix}", status_code=303)


@router.get("/history", response_class=HTMLResponse)
def history(
    request: Request,
    staff: CurrentStaff,
    configured: Annotated[Settings, Depends(settings)],
    store: Annotated[Storage, Depends(storage)],
) -> HTMLResponse:
    """The most recent runs visible to this staff member."""
    runs = [store.staff_result(run) for run in store.recent_runs()
            if not run.task.startswith("draft:") or run.initiator == staff.email]
    titles = {run.task: task_files.title(configured, run.task) for run in runs}
    return render(request, "runs.html", staff, configured, store, runs=runs, titles=titles)


@router.get("/chat", response_class=HTMLResponse)
def chat_page(
    request: Request,
    staff: CurrentStaff,
    configured: Annotated[Settings, Depends(settings)],
    store: Annotated[Storage, Depends(storage)],
) -> HTMLResponse:
    """The page hosting the ChatKit web component."""
    return render(request, "chat.html", staff, configured, store)


@router.post("/chatkit")
async def chatkit(
    request: Request,
    staff: CurrentStaff,
    configured: Annotated[Settings, Depends(settings)],
) -> Response:
    """The ChatKit protocol endpoint. The signed-in staff member is the whole request context.

    The store is opened here rather than by a dependency, for two reasons that both showed up as
    a hung request:

      * This handler is async, so the connection is created on the event loop thread -- the same
        thread that later iterates the response body. A SQLite connection may only be used from
        the thread that made it, and a sync dependency would have made it on a threadpool thread.
      * A dependency's teardown runs when the handler returns, which for a streaming response is
        *before* the body has been sent. The connection has to outlive the handler and close when
        the stream does.

    Streaming also needs buffering disabled explicitly: a reverse proxy that holds SSE until the
    response completes turns a live conversation into one silent pause and then a wall of text.
    """
    store = SqliteChatStore(configured.database_path)
    server = StaffChatServer(store, ChatDeps(settings=configured, model=model_for(configured)))
    try:
        result = await server.process(await request.body(), staff)
    except Exception:
        store.close()
        raise

    if isinstance(result, StreamingResult):
        return StreamingResponse(
            _closing(result, store),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "Content-Encoding": "identity",
            },
        )
    store.close()
    return Response(content=result.json, media_type="application/json")


async def _closing(result: StreamingResult, store: SqliteChatStore) -> AsyncIterator[str]:
    """Stream the result, then close the store -- including when the client disconnects."""
    try:
        async for event in result:
            yield event
    finally:
        store.close()


def visible_run(store: Storage, run_id: str, staff: StaffUser) -> TaskRun:
    """A run this staff member may see: any task's, but only their own drafts."""
    run: TaskRun | None = store.run(run_id)
    if run is None or (run.task.startswith("draft:") and run.initiator != staff.email):
        raise HTTPException(status_code=404, detail=f"no run {run_id}")
    return run


@router.get("/runs/{run_id}", response_class=HTMLResponse)
def run_detail(
    request: Request,
    run_id: str,
    staff: CurrentStaff,
    configured: Annotated[Settings, Depends(settings)],
    store: Annotated[Storage, Depends(storage)],
) -> HTMLResponse:
    """One run's result, with its coverage stated rather than implied."""
    run = visible_run(store, run_id, staff)
    open_rows = store.open_for_staff(run)
    rows = (run.detail or {}).get("for_staff", [])
    return render(request, "run.html", staff, configured, store, run=store.staff_result(run),
                  title=task_files.title(configured, run.task),
                  has_audit=(configured.data_dir / "audits" / f"{run_id}.jsonl").is_file(),
                  has_printable=printable_path(configured, run_id).is_file(),
                  columns=[key for key in rows[0] if key not in ("href", "id")] if rows else [],
                  open_rows=open_rows,
                  handled_rows=[row for row in rows if row not in open_rows],
                  handled=store.handled(run.task))


class Handled(BaseModel):
    """One row of a run's `for_staff`, by the id the task gave it."""

    item: str = Field(min_length=1)


@router.post("/runs/{run_id}/{action}")
def mark_handled(
    run_id: str,
    action: Literal["handled", "unhandled"],
    handled: Handled,
    staff: CurrentStaff,
    configured: Annotated[Settings, Depends(settings)],
    store: Annotated[Storage, Depends(storage)],
) -> dict[str, bool]:
    """Staff have dealt with one listed row, so it stops counting toward the banner; or undo."""
    run = visible_run(store, run_id, staff)
    if not any(row.get("id") == handled.item for row in (run.detail or {}).get("for_staff", [])):
        raise HTTPException(status_code=404, detail="That row is not in this run")
    Audit(configured, run_id).write(action, item=handled.item, initiator=staff.email)
    if action == "handled":
        store.mark_handled(run.task, handled.item, staff.email)
    else:
        store.unmark_handled(run.task, handled.item)
    return {"saved": True}


# The printable page is the task's own HTML, so it runs nothing: inline styles and inline
# images only, never a script, a fetch or a frame. Only this app may frame it: the run page
# prints it from a hidden frame.
PRINT_POLICY = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'self'")


@router.get("/runs/{run_id}/print", response_class=HTMLResponse)
def run_print(run_id: str, staff: CurrentStaff,
              configured: Annotated[Settings, Depends(settings)],
              store: Annotated[Storage, Depends(storage)]) -> HTMLResponse:
    """A run's printable page, under the same staff ownership boundary as its result."""
    visible_run(store, run_id, staff)
    path = printable_path(configured, run_id)
    if not path.is_file():
        raise HTTPException(404)
    return HTMLResponse(path.read_text(encoding="utf-8"), headers={
        "Content-Security-Policy": PRINT_POLICY, "X-Content-Type-Options": "nosniff"})


@router.get("/runs/{run_id}/audit")
def run_audit(run_id: str, staff: CurrentStaff,
              configured: Annotated[Settings, Depends(settings)],
              store: Annotated[Storage, Depends(storage)]) -> FileResponse:
    """Execution evidence has the same staff ownership boundary as its result."""
    visible_run(store, run_id, staff)
    path = configured.data_dir / "audits" / f"{run_id}.jsonl"
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, media_type="application/x-ndjson", filename=f"{run_id}.jsonl")


@router.get("/drafts/{identifier}")
def draft_source(identifier: str, staff: CurrentStaff,
                 configured: Annotated[Settings, Depends(settings)]) -> Response:
    """Export only source; credentials and patient-derived inputs stay out of promotion files."""
    try:
        draft = load_draft(configured, identifier, staff.email)
    except FileNotFoundError:
        raise HTTPException(status_code=404) from None
    return Response(draft.source, media_type="text/plain")
