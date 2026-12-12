"""Exercise staff chat and optionally submit a disposable review. See SKILL.md."""

import argparse
import asyncio
import json
import re
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from pydantic import SecretStr
from scripts.try_task import fake_principle
from tests.servers import DIARY_DATE

from dental_practice_admin import chat, saved_scripts, scripts, task_files
from dental_practice_admin.auth import StaffUser
from dental_practice_admin.chat_store import SqliteChatStore
from dental_practice_admin.config import FAKE_API_KEY, FAKE_PRACTICE_ID, Environment, Settings
from dental_practice_admin.principle import PrincipleClient
from dental_practice_admin.storage import Storage

USER = StaffUser(email="review@example.invalid", name="Promotion rehearsal")


async def prepare(settings, day, zone):
    """Follow the action attached to the answer, including its selected answer ID."""
    with closing(SqliteChatStore(settings.database_path)) as store:
        server = chat.StaffChatServer(store, chat.ChatDeps(settings, chat.model_for(settings)))

        async def send(kind, **params):
            request = json.dumps({"type": "threads." + kind, "params": params})
            result = await server.process(request.encode(), USER)
            stream = b"".join([chunk async for chunk in result])
            return [json.loads(line[6:]) for line in stream.splitlines()
                    if line.startswith(b"data: {")]

        question = (
            f"How many distinct patients did we see on {day} in {zone}? "
            "Completed appointments only. Use a read-only Python REST report with one "
            "date input named date. Return aggregate counts only. No writes or browser."
        )
        events = await send("create", input={"content": [{"type": "input_text", "text": question}],
                                            "attachments": [], "quoted_text": None,
                                            "inference_options": {}})
        items = [e["item"] for e in events if e["type"] == "thread.item.done"]
        print([c["text"] for i in items if i["type"] == "assistant_message" for c in i["content"]])
        with closing(Storage(settings.database_path)) as db:
            runs = db.db.execute("SELECT outcome, coverage FROM task_runs").fetchall()
            attempts = [tuple(row) for row in runs]
            print("Chat attempts:", attempts, flush=True)
            if attempts != [("succeeded", "complete")]:
                raise RuntimeError("Expected one complete chat run")
        widget = next(i for i in items if i["type"] == "widget")
        action = widget["widget"]["children"][0]["onClickAction"]
        events = await send("custom_action", thread_id=widget["thread_id"], item_id=widget["id"],
                            action={"type": action["type"], "payload": action["payload"]})
        match = re.search(r"/tasks/prepare/([0-9a-f]{32})", json.dumps(events))
        if not match:
            raise RuntimeError("Chat did not produce a testable candidate")
        return match[1]


def publish(settings, script, name, revision):
    """Verify the private review and close it without approving installation."""
    repo = task_files.repository(settings)
    if name in {item.name for item in repo.get_contents("tasks")}:
        raise ValueError("This name already belongs to a practice task")
    url = saved_scripts.publish_review(settings, name, revision, True, USER.email)
    print(url, flush=True)
    pr = repo.get_pull(int(url.split("/")[-1]))
    branch = "review/" + script.task_id
    if pr.head.ref != branch or pr.html_url != url:
        raise RuntimeError("Unexpected review, inspect it manually")
    try:
        expected = {f"tasks/{name}/{f}" for f in ("source.txt", "task.json", "test_task.py")}
        if pr.state != "open" or {f.filename for f in pr.get_files()} != expected:
            raise RuntimeError("Unexpected review contents or state")
    finally:
        pr.edit(state="closed")
        closed = repo.get_pull(pr.number)
        ref = repo.get_git_ref("heads/" + branch)
        if closed.state != "closed" or closed.merged or ref.object.sha != pr.head.sha:
            raise RuntimeError("Review changed, inspect it manually")
        ref.delete()
        print("Closed unmerged and deleted the review branch.")


async def rehearse(settings, day, zone):
    """Compare the answer with an independent walk without a status filter."""
    settings.data_dir.mkdir(parents=True)
    start = datetime.combine(day, time.min, zone)
    end = start + timedelta(days=1)
    async with PrincipleClient(settings) as api:
        patients = {row["patientId"] async for row in api.rows(
            "listAppointmentsByDateRange",
            query={"from": start.isoformat(), "to": end.isoformat()})
            if row["status"] == "complete" and start <= datetime.fromisoformat(
                row["event"]["from"]) < end}
    if not patients or not all(patients):
        raise ValueError("Choose a day with completed visits and identifiable patients")
    print("Independent count:", len(patients), flush=True)
    identifier = await prepare(settings, day, zone)
    script, data = saved_scripts.candidate(settings, identifier, USER.email)
    print(script.source, json.dumps(data["definition"], indent=2), data["tests"], sep="\n")
    if input("Read-only, patient-free and correct? Type test to run: ") != "test":
        return
    script.inputs = task_files.checked({"date": day.isoformat()}, data["definition"]["inputs"])
    run_id = await scripts.run(settings, script, "draft:" + identifier)
    with closing(Storage(settings.database_path)) as db:
        print(db.run(run_id).summary)
    revision = saved_scripts.save(settings, identifier, USER.email, "Test only - do not merge")
    if input("Counts agree and files safe to submit? Type publish for a real PR: ") == "publish":
        publish(settings, script, data["definition"]["name"], revision)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production", type=date.fromisoformat, metavar="YYYY-MM-DD")
    parser.add_argument("--zone", type=ZoneInfo, default="Pacific/Auckland")
    args = parser.parse_args()
    with TemporaryDirectory(dir=Settings().data_root) as root:
        if args.production:
            config = Settings(environment=Environment.PRODUCTION, data_root=Path(root))
            asyncio.run(rehearse(config, args.production, args.zone))
        else:
            with fake_principle() as url:
                config = Settings(environment=Environment.FAKE, data_root=Path(root),
                                  api_key=SecretStr(FAKE_API_KEY), api_base_url=url,
                                  practice_id=FAKE_PRACTICE_ID)
                asyncio.run(rehearse(config, date.fromisoformat(DIARY_DATE), args.zone))

