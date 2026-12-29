# Dental Practice Admin

Admin scripts and a staff chat for dental practices that use [Principle
Dental](https://principle.dental), the patient management system. Staff get a small web page of task
results and a chat interface; the application owns schedules and Windows launches its runner.

Developed for and by Massey Smiles, and released to the world. It is deeply tied to Principle;
there is no abstraction over the patient management system and none is wanted.
[Installing at a practice](#installing-at-a-practice) takes a practice from a clean Windows Server
to a working installation.

It is small on purpose, judged by Greybeard's Simplicity First rather than a fixed line cap,
because a tool one practice has to maintain should be a tool one person can read. The counter
reports what runs in production, which is the only code that can break for staff. Tests, comments
and tooling are reported separately: none of them has ever caused a phone call.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the design and its constraints.

> Practice reports and other tasks live in each practice's private repository. The application
> supplies chat, execution, review, results and scheduling.

## Licence, and why AGPL

[GNU AGPL-3.0](LICENSE).

AGPL rather than GPL, deliberately. A practice that self-hosts this never *distributes* it, so
the GPL's trigger would never fire and improvements could stay private indefinitely. AGPL section 13
closes that: run a modified version as a network service your staff log into and you owe them its
source. If anyone does pick this up, their improvements come back.

Not affiliated with Principle Dental. The API is used as a customer.
[`tests/spec/fingerprint.json`](tests/spec/fingerprint.json) is a normalized description of the
published read operations, used for [generation](#generated-principle-interface). The original
specification and its examples are not redistributed here.

## Three Principles

The application code is identical against all three; only the transport's bottom inch changes,
so auth, paging and error handling are exercised for real everywhere.

| | What it is | Used by |
| --- | --- | --- |
| **fake** | [`tests/fake/`](tests/fake/) — a real implementation with its own SQLite state, no network | the default suite, the [E2E tier](#running-the-tests), local development |
| **staging** | `api.staging.principle.dental` | writes that probe Principle ([ADR 0006](docs/adr/0006-read-from-production.md)) |
| **production** | `api.principle.dental` | the practice; the [integration tier](#running-the-tests) and the [recorder](scripts/record_principle_wire.py), reading |

Configuration refuses to address production unless it says `PRINCIPLE_ENVIRONMENT=production`,
and refuses to call itself production while addressing anything else.

## Running the application

Python 3.14 is required. Run `uv sync --locked` once, then use
**Terminal > Run Task > Run** in VS Code. uv selects a compatible interpreter from
[`pyproject.toml`](pyproject.toml) and recreates an incompatible project virtual environment; it
can download Python when needed. After upgrading Python, run `uv sync --locked` again in each
development directory before starting the application. On the server,
[`scripts/install_server.ps1`](scripts/install_server.ps1) does this.

For a separate [nightly Romexis desktop exit](docs/romexis-exit.md), use the optional desktop mode.

The ordinary setup is Principle staging, Google login, real OpenAI, and your ngrok address. The
command is
`uv run python -m scripts.run --preset staging --sign-in google`.
Stop it with Ctrl+C; the launcher stops its child processes. Only one local run can hold port
8080: the launcher refuses to start while something else already has it.

Keep every setting in the gitignored `.env`. The fields of `Settings` in
[`config.py`](src/dental_practice_admin/config.py) are the complete list, and startup names any
that is missing; nothing falls back to a value in the code. Register the Google callback
`https://<your ngrok address>/auth/callback` and configure
`ADMIN_CHATKIT_DOMAIN_KEY` for that hostname. Install ngrok and authenticate it through its own
configuration. Fake Principle credentials are accepted only by the simulation, not staging.

Google login protects every route except GET `/auth/login`, `/auth/callback`, and `/health`.
Health exposes readiness metadata, not reports or filesystem paths. Settings are read once at
startup; restart after changing credentials, access lists, or configuration.

### Diagnostic commands

For a read-only check of the Principle staging API, website login, and Firestore:

```powershell
uv run python -m scripts.check_staging
uv run python -m scripts.check_staging --only api
uv run python -m scripts.check_staging --only browser --ui-env-file ../od_data/.env
```

The API uses the application's `PRINCIPLE_API_KEY_STAGING` and
`PRINCIPLE_PRACTICE_ID_STAGING` configuration. Browser checks need `PRINCIPLE_UI_EMAIL`
and `PRINCIPLE_UI_PASSWORD` in `.env`, the shell, or an explicitly supplied `--ui-env-file`.
Install Chromium once with `uv run playwright install chromium`. Use `--headed` to watch,
or `--workspace "Workspace name"` to select a different staging workspace.

Output is JSON containing counts and statuses, without credentials or record contents.
Exit code 1 means a check failed or could not confirm access. Login success alone does not
prove workspace access; Firestore transport HTTP 200 does not prove a document exists.
The Firestore probe GETs up to three staging document references observed during login.
A practice-ID mismatch is reported even if the API can read the sole returned practice.
No records, screenshots, or authenticated session files are saved.

Further scripts can import `check_api` and `staging_browser` from
[`scripts.check_staging`](scripts/check_staging.py). Within `with staging_browser() as session`,
call `session.login(email, password)`, use `session.page` for Playwright navigation, and
`session.read_document(name)` for an exact Firestore GET under that user's permissions. Record
bodies and tokens remain in memory; callers must keep them out of logs and version control.

To run one practice task by hand and see what it produced:

```powershell
uv run python -m scripts.try_task ../your-tasks/tasks/day_sheet date=2026-09-28
uv run python -m scripts.try_task ../your-tasks/tasks/day_sheet --environment staging --real
```

It runs against the fake Principle, whose seeded day is 2026-09-28, saves the result, and
prints a task that can print to an A4 PDF. Staging and production need `--real`, because a
task may write and staging holds a copy of real patients. `--help` says the rest.

### Presets and configuration

Principle, sign-in, and AI are independent. These examples change only the choices named:

```powershell
uv run python -m scripts.run --preset fake --sign-in developer  # local fakes, NO GOOGLE LOGIN
uv run python -m scripts.run --principle fake                   # Google and real AI, fake records
uv run python -m scripts.run --ai fake                          # Google and staging records, fake AI
uv run python -m scripts.run --preset production                # explicit live-data investigation
```

The fake preset selects the two simulations and local access; disabling Google still requires
`--sign-in developer`. It creates one example report if fake history is empty. Production
Principle always requires Google. A production investigation needs production credentials;
the loader selects credentials from the chosen environment's section.

CLI selections override `.env` and the shell. For settings not selected on the command line,
shell variables override `.env`. No setting has a value in the code: each is either required,
or empty until set and refused by the startup check of the feature that uses it, so a missing
one fails startup. `ADMIN_DATA_ROOT` must be an
existing folder, so a mistyped one is refused rather than starting an empty database. `PRINCIPLE_ENVIRONMENT` selects
Principle. Group its endpoint, key and practice ID under matching `_FAKE`, `_STAGING`, and
`_PROD` settings in `.env`, such as `PRINCIPLE_API_BASE_URL_STAGING`. Shared, unscoped Principle
credentials are not used.
`--principle` overrides `--preset`, which overrides the configured environment.
`ADMIN_SIGN_IN` configures authentication; `OPENAI_BASE_URL` (`https://api.openai.com/v1` for
the real model), `OPENAI_API_KEY`, and `ADMIN_AGENT_MODEL` configure AI. Use only the
`OPENAI_*` spellings for its key and endpoint. `ADMIN_PUBLIC_BASE_URL` is the access address;
set it empty, in `.env`, to take the address from each request (setting a variable to empty
from a Windows shell deletes it instead). The fake preset sets the fake bank, the
fake AI and `http://localhost:8080` itself. The fake Principle is whatever the `_FAKE` settings
in `.env` name, and the launcher serves it on the port `PRINCIPLE_API_BASE_URL_FAKE` gives. Presets are shortcuts,
not restrictions on mixing providers. Developer identity is prominently announced and has no
sign-out button because it does not establish a Google session.

## Running the tests

Run `./scripts/release_gate.ps1 -LocalOnly` on Windows before merging. It installs
locked dependencies and runs lint, type checks, the interface check, the fake and
browser suites and the code size check. Install Chromium and Chrome for Testing once
as described in this README. Report the counts in the PR. A clean checkout also prints
the Git tree hash for comparison with `git rev-parse 'HEAD^{tree}'`. GitHub runs only
Ruff on pull requests.

```powershell
uv sync
uv run pytest                          # fake only: hermetic, fast, needs no credentials
uv run pytest -m e2e                   # fake, task and web app as separate processes, in a browser
uv run pytest -m integration           # reads the real production API; refuses if unconfigured
uv run pytest -m llm                   # bounded real OpenAI check with synthetic text; costs tokens
uv run python -m scripts.code_size     # application size, counted
```

The integration tier needs `PRINCIPLE_API_KEY_PROD` and `PRINCIPLE_PRACTICE_ID_PROD`, and only
reads. It is a release gate, deliberately absent from
[CI](.github/workflows/ci.yml), which stays hermetic.

[`scripts/release_gate.ps1`](scripts/release_gate.ps1) runs the fixed release checks: installed
imports, Caddy validation, lint, types, local tests, browser tests, reads of Principle production, and the
synthetic real-model check. It requires Caddy, Playwright Chromium, network access, and
production/OpenAI credentials. Missing prerequisites fail the gate. Run individual test commands for
diagnosis; partial checks do not certify a release. No release command writes to production.

## Principle interface and workflow promotion

FastMCP builds operations from `src/dental_practice_admin/principle_openapi.json`, the
released example-free OpenAPI snapshot. Chat, Python drafts and scheduled tasks share
its executor, practice scope, response validation and pagination. No endpoint generator
or generated adapter needs maintaining.

```powershell
uv run python -m scripts.refresh_spec --check          # offline schema validation
uv run python -m scripts.refresh_spec --upstream-check # compare published interface
uv run python -m scripts.refresh_spec --update         # explicit reviewed update
```

Updates enter production through a release. The pre-commit hook validates the staged
snapshot; CI validates the committed snapshot. Live release checks compare content,
since the upstream version string does not reliably identify changes.

Chat can use scoped API reads and writes, verified Firestore reads, deterministic
Playwright scripts and an AI browser fallback. Search results and pages carry partial
coverage unless completeness is established. Scripts share the tested API pagination.
Read saved state after a write and before retrying an uncertain operation.

`run_script` saves an immutable Python or Playwright draft, its explicit inputs and its
owner, then runs it in a supervised process. This is trusted automation under the service
account, not a sandbox. The owner can export source from the returned draft link.
Both languages return `summary`, `detail` and `coverage` (`complete` or `partial`).
`detail.for_staff`, if present, lists records a person must fix: objects with the same keys,
plus an optional `href`. Staff pages announce it while it is a scheduled task's latest run.
Python defines `async run(services, inputs)`; Playwright defines `async (page, inputs)`.
`services.api`, `services.firestore.read` and `services.browser` share the chat integrations.

Task development creates local Git history under the environment's data directory. Pass the
returned `task_id` when refining the same task. Draft repositories have no remote. Direct chat
calls also save source and an execution audit. Patient inputs and results stay on the host;
credentials are excluded. The Results page links to each run's local JSONL audit.

Open **Reports & scripts** from Results to run installed reports, inspect recent results and
logs, or set automatic runs. Input contracts appear as labelled fields. Running a report shows
activity immediately and opens its result when execution finishes.

In chat, **Save to Reports & scripts** prepares the selected answer as a deterministic script.
The preparation action can create files and run synthetic tests, but cannot execute against the
practice. The **Test run** button explicitly runs the candidate with the entered inputs; **Save**
requires successful execution of that exact source and never repeats it. An identical previously
executed draft can reuse its evidence. Saved scripts are available to all signed-in staff while
the source conversation and draft executions remain private. Reports and scripts are one type.

A saved script runs at once but can't be scheduled until it is approved. On Reports & scripts,
tick "I've checked this contains no patient data" and click **Submit for approval**: the app opens
a pull request in the practice's private repository with the script, its input contract and
synthetic tests, and the page links to it. Approving is merging that pull request; within five
minutes the app installs it, the approved version replaces the saved one, and it can be scheduled.
Shared packages survive private draft cleanup. Back them up with the runtime data directory.

Configure `ADMIN_TASK_REPOSITORY` as `owner/private-repository` and `ADMIN_GITHUB_TOKEN` with
access to its contents and pull requests. Startup refuses to run without them, as for every
other setting (ADR 0002: a missing setting stops the whole application even if only one
feature uses it). The repository must already have a default branch.
Only `task.json`, `source.txt` and `test_task.py` are exported; local history and audits stay
on the host. Setting up the repository, and approving, happen on GitHub.

The `dental-practice-admin` command (also `python -m dental_practice_admin.schedules`) checks
which installed tasks are due and exits with failure if any execution is missed or untrustworthy.

Practice tasks do not require an application release. Development branches expire after 90 days
without edits or runs when
the task page is opened or another draft is saved; open reviews are protected. Local audit files
and immutable source snapshots survive cleanup. Back up the entire runtime data directory.

The app owns schedules through APScheduler's SQLite job store in the existing database. Staff
choose an installed revision, inputs, calendar time/days or an interval, and can edit, pause,
resume or remove it. Installing another revision does not change existing schedules. Windows
runs `dental-practice-admin run-due` every five minutes. Executions more than five minutes late
are recorded as missed. Failed or interrupted executions are uncertain and are not retried.
Inspect saved state before repeating a change. Installed execution needs neither Git nor GitHub.

### Automation installation and login

Install Node.js and the locked server and browser under the automation identity:

```powershell
npm ci
node node_modules/@playwright/mcp/cli.js install-browser chrome-for-testing
uv sync --locked
```

Set `PRINCIPLE_UI_EMAIL`, `PRINCIPLE_UI_PASSWORD`, `PRINCIPLE_FIREBASE_KEY`,
`PRINCIPLE_FIREBASE_PROJECT`, `PRINCIPLE_FIRESTORE_ROOT`, `PRINCIPLE_WORKSPACE` and
`PRINCIPLE_WORKSPACE_SLUG`, each suffixed `_STAGING` or `_PROD`, alongside the API
settings, and `ADMIN_GOOGLE_MAPS_API_KEY`, a Google key with the Geocoding API enabled, which
the contact-details clean-up uses. Unscoped Principle credentials are ignored. The workspace value is the exact
accessible dropdown option; the slug is the URL segment, which can differ from the
option's subtitle. The Firestore root is `organisations/{org}/brands/{brand}`.

Browser login runs automatically before each workflow. The persistent profile, browser
output and cross-process lock live under the environment's data directory. Only one
browser workflow runs at a time; API and Firestore work can continue. Firebase reads
refresh their tokens and sign in once if a refresh is rejected. Invalid credentials
fail explicitly. No Firestore writes are exposed. `ADMIN_PLAYWRIGHT_MCP_PATH` locates the
locked Node package's command-line entry point under `node_modules`.

### Production incompatibility warning

Normal production reads detect incompatible response shapes, invalid JSON, repeated cursors,
duplicate rows and HTTP 404/405/410/422 responses. A deduplicated warning persists in SQLite
and appears on authenticated admin pages when loaded. It says **possible incompatibility**:
an endpoint error can also mean a missing resource, and an unchanged response shape cannot
prove unchanged business meaning. Authentication failures, rate limits and server outages
remain ordinary request failures rather than interface-change alerts.

Only operation names, reason codes, interface hashes and timestamps are stored in these warnings.
The app does not retry through Firestore or the browser, regenerate itself, send email, or poll
in the background. The warning survives restarts and successful responses from the same
interface. A successful response for the affected operation after release of a changed interface
clears it. Investigation and interface updates belong to the development/release workflow.

Firestore reads are checked like the API: the fake renders each collection it serves, and
[`tests/integration/test_fake_conformance.py`](tests/integration/test_fake_conformance.py)
compares its shapes with recordings from staging.

## Why the fake is built the way it is

The fake computes every answer from its own state. It never replays a stored response, because
a stored answer stops being true the moment state changes. It refuses rather than guesses in
three places: a route it does not serve, a query parameter it does not apply, and an error body
nobody has recorded.

It covers what the application's tasks read, and grows a route at a time:

- **API:** practices, practitioners, appointments, patients (`getPatient`, `searchPatients`,
  `createPatient`), invoices and transactions.
- **Firestore**, at the paths Google serves it on: patients, appointment documents, treatment
  steps, treatment categories, schedule summaries, roster schedules and calendar events, with
  Firebase sign-in and token refresh. Queries apply `EQUAL`, the range operators and `AND`;
  anything else raises.

API and Firestore answer from one SQLite store, so a patient created through
`POST /v1/patients` is the document `patients/{id}` returns. The fake is DocketWorks' fake Xero
(`corrin/docketworks`, ADR 0060) applied to Principle: recordings are the oracle, never the
mechanism.

This is not theoretical. Building the fake from the published specification produced a fake that
was wrong in five ways, each found by pointing the recorder at a real staging tenant:

| The specification says | Principle actually does |
| --- | --- |
| `meta.total` is the total number of items | it is the current page's row count; `limit=1` answers `total: 1` |
| `nextOffsetId` is "the id of the last record" | it is the last record's `createdAt`, and the order is `createdAt` descending |
| an invalid `offsetId` is a client error | it is ignored, and the first page is returned |
| `/v1/.../practitioners` takes `limit` and pages | it ignores `limit` and returns no `meta` at all |
| (unstated) | the default `limit` is 20 |

Each is pinned in
[`tests/integration/test_pagination_contract.py`](tests/integration/test_pagination_contract.py),
so if Principle changes any of them a test fails rather than a report going quietly wrong. The
third one is the dangerous one: because a stale cursor is ignored rather than refused, a long walk
can silently restart and double-count, so
[`PrincipleClient.rows`](src/dental_practice_admin/principle.py) refuses on a repeated row id.

These are observations against one staging tenant on 2026-10-01, offered so the next person does
not have to rediscover them. If Principle has since changed, the tests will say so.

## Recordings are not distributed

Wire bodies captured from Principle derive from real patient records, and no key-based
anonymiser deserves the confidence needed to publish its output as health information. So
[`scripts/record_principle_wire.py`](scripts/record_principle_wire.py) reads your production
workspace and writes them under `ADMIN_DATA_ROOT`, in `production/recordings/`, never into
this checkout. The anonymiser denies by default — an unrecognised field is replaced and
reported rather than passed through — and it is still not a basis for publishing
patient-derived data.

They stay on the machine that made them. DocketWorks commits its recordings so a failed disk
cannot lose them; here the risk runs the other way. A lost recording costs one run of the
recorder, while a published one would put patient-derived data on GitHub.

Committed: [`tests/recordings/refusals/`](tests/recordings/refusals/), which are error bodies.
Those are Principle's own wording and carry no patient data, and the fake needs them so it can
only refuse in words nobody invented. See [tests/recordings/README.md](tests/recordings/README.md).

## Layout

```text
src/dental_practice_admin/     the application (counted with deploy/)
  config.py              which Principle, and where local data lives
  principle.py           the API client and the catalogue of calls it may make
  schedules.py           application schedules and the command Task Scheduler runs
  storage.py             run history
  app.py, templates/     staff pages
tests/
  fake/                  the fake Principle: its own store, its own routes
  recordings/            refusal bodies; the rest live under ADMIN_DATA_ROOT
  spec/                  the derived fingerprint of the operations we call
  integration/           reads of production and the specification drift check
  e2e/                   separate processes, real browser
scripts/                 tools: the recorder, the fingerprinter, the release gate, verify.ps1
.vscode/tasks.json       one Run entry; scripts.run starts the configured services
deploy/                  what runs in production: Caddy, WinSW, Task Scheduler (counted)
docs/adr/                rules for changing this codebase
docs/principle/          what tasks have learned about Principle's website and Firestore
```

## Installing at a practice

### What the practice needs

- An always-on **Windows Server 2019 or later** (Playwright's minimum) with internet access, and an
  administrator account on it. The install script installs everything else.
- A **hostname** for staff, such as `admin.your-practice.co.nz`: a DNS A record pointing at the
  practice's public address, and the router forwarding TCP 80 and 443 to the server. Nothing else
  on the server may use ports 80 or 443 (for example IIS).
- A **Principle Dental** workspace: an API key, and a staff login the automation can use.
- A **Google** account to own the sign-in client and the Maps key, and Google accounts for the
  staff who will sign in.
- An **OpenAI** API account.
- An **Akahu** personal app on the practice's bank account. Akahu is New Zealand open banking;
  the bank reconciliation page needs it.
- A **private GitHub repository** for the practice's own tasks, with at least one commit.

Every setting is required: the application refuses to start with any missing.

### Settings

The first run of the install script writes `C:\Program Files\DentalPracticeAdmin\.env` from
[`deploy/production.env.example`](deploy/production.env.example) and stops. Fill in each `...`:

| Setting | Where it comes from |
| --- | --- |
| `ADMIN_HOST` | The hostname above. |
| `ADMIN_GOOGLE_CLIENT_ID`, `ADMIN_GOOGLE_CLIENT_SECRET` | Google Cloud console, APIs & Services, Credentials: create an OAuth client ID of type *Web application*, with authorised redirect URI `https://<ADMIN_HOST>/auth/callback`. Set up the OAuth consent screen first if asked. |
| `ADMIN_SESSION_SECRET` | Any long random string, for example from `[guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')` in PowerShell. |
| `ADMIN_STAFF_EMAILS`, `ADMIN_STAFF_DOMAIN` | Who may sign in: Google addresses separated by commas, a Google Workspace domain, or both. Set the one not used to `""`. |
| `OPENAI_API_KEY` | platform.openai.com, API keys. |
| `ADMIN_CHATKIT_DOMAIN_KEY` | The OpenAI platform's domain allowlist: add `ADMIN_HOST`; it shows the domain's public key. |
| `ADMIN_AGENT_MODEL` | A model name the key can use (`GET https://api.openai.com/v1/models` lists them). |
| `PRINCIPLE_API_KEY_PROD` | Principle issues workspace API keys; ask Principle if the workspace has none. |
| `PRINCIPLE_PRACTICE_ID_PROD` | `(Invoke-RestMethod https://api.principle.dental/v1/practices -Headers @{ 'X-API-Key' = '<API key>' }).data \| Select-Object id, name` |
| `PRINCIPLE_UI_EMAIL_PROD`, `PRINCIPLE_UI_PASSWORD_PROD` | The Principle staff login for automation. |
| `PRINCIPLE_FIRESTORE_ROOT_PROD` | Sign in at app.principle.dental in Chrome with that login and open the workspace. In DevTools (F12), Network, filter `firestore`: request paths contain `documents/organisations/<org>/brands/<brand>/`. The setting is `organisations/<org>/brands/<brand>`. |
| `PRINCIPLE_WORKSPACE_PROD`, `PRINCIPLE_WORKSPACE_SLUG_PROD` | The workspace's name exactly as Principle's workspace list shows it, and the segment after `app.principle.dental/` in its page addresses. |
| `AKAHU_APP_TOKEN`, `AKAHU_USER_TOKEN` | my.akahu.nz/developers: create a personal app and connect the practice's account; it shows both tokens. |
| `ADMIN_HEALTHCHECKS_PING_URL` | healthchecks.io (the free plan is enough): create a project, then in its Settings copy the ping key. The setting is `https://hc-ping.com/<ping key>`. Each scheduled task and the launcher create their own check on first report, with a one-day period and an hour's grace. It emails you when a run fails or a check stops reporting. To hear sooner about checks that report more often, such as `launcher` every 5 minutes, shorten their period in its dashboard. Delete a task's check when you remove its schedule, or it keeps reporting it missing. |
| `ADMIN_GOOGLE_MAPS_API_KEY` | Google Cloud console: enable the Geocoding API and create an API key. |
| `ADMIN_GOOGLE_CONTACTS_USER` | Optional. The phone's Workspace email. Follow [caller ID setup](docs/caller-id.md) before enabling. |
| `ADMIN_TASK_REPOSITORY` | `owner/repository`, the private task repository. |
| `ADMIN_GITHUB_TOKEN` | GitHub, Settings, Developer settings, fine-grained token for that repository with read and write on Contents and Pull requests. |
| `ADMIN_OWNER_MOBILE`, `ADMIN_OWNER_EMAIL` | Your own mobile in international form (`+6421...`) and email. The recorder's staging test patient carries them, so the texts and emails it causes reach you and no patient. |

The template already holds the values that are the same for every practice, including
Principle's public web-app Firebase settings.

The install fills in `ADMIN_SMS_BRIDGE_URL` and `ADMIN_SMS_BRIDGE_API_KEY` itself, from
[SMS_Bridge](https://github.com/corrin/SMS_Bridge)'s `C:\ProgramData\SMS_Bridge\install-settings.json`.
Run this app's installer after installing SMS_Bridge. It also copies the bridge's
`SMS_REVIEW_KEY` to `ADMIN_SMS_REVIEW_KEY` when present. Only the local review
service on 127.0.0.1 port 5171 receives that key. Keep it out of Caddy.
Without the key the combined phone warning stays in place.

Open **Review text** in the warning or the review history in a Text check result.
Compare the original text with later messages to the same patient and number.
Use **Show timeline** for recorded events. If contact is still needed or uncertain,
leave the reminder open. Marking it reviewed records your signed-in email, time
and reason. It does not send a text or certify delivery. The bridge will not
retry a reviewed text if the phone later reports a failure. If saving fails, reopen
the record to check the decision before trying again. If status is unavailable,
check the phone inbox, call about urgent appointments and tell the administrator
if the warning persists.

The production app checks the bridge's phone status once a minute. Two consecutive
failures display a warning on signed-in staff pages. One healthy result clears it.
Open pages refresh warnings every minute. Text check counts only messages that
still need follow-up. Staff can review handled messages or undo a mark in the run.

### Install and upgrade

The Security updates task checks public releases every 15 minutes and at
startup. It verifies Admin provenance with GitHub CLI, checks the installed
SMS Bridge when present and uses Chocolatey for Caddy and weekly tool
updates. Windows handles its own updates. No GitHub token is required.
Configure Healthchecks with a 15-minute period and ten minutes of grace
for `security-updates`, `google-refusals` and, when using SMS Bridge,
`sms-handoff`. Each run checks the last 30 minutes for five or more
verified Google sign-ins denied by the allowlist or any failed handoff
of a signed webhook. Only check status is sent. A recovery means the
threshold cleared, so verify any affected messages in the Bridge log.
Review Google decisions in the Admin service error log under ProgramData.
On update failure, check the monthly logs in
DentalPracticeUpdates under Program Files and verify the affected service.
An alert can mean a missed one-hour target even after a successful install.

In an elevated PowerShell on the server, from any folder but the installation's own:

```powershell
Invoke-WebRequest https://raw.githubusercontent.com/corrin/dental_practice_admin/main/scripts/install_server.ps1 -OutFile $env:TEMP\install_server.ps1; Set-ExecutionPolicy Bypass -Scope Process -Force; & $env:TEMP\install_server.ps1
```

The first run asks for a password for `practice-app`, the account the application runs as, and
creates the account; upgrades ask nothing. (If the service or launcher is missing, or the launcher's definition changes, the run asks again:
enter the same password, from where you keep it.) It installs Git, uv, Node.js
and Caddy, the application, its service and its five-minute launcher, and Caddy for `ADMIN_HOST`.
It stops at the first problem and says what it needs; run it again once that is fixed. The same
command upgrades, and installs only the libraries that changed. `-Ref <commit>` installs an
earlier commit, to roll back.

The installer waits up to ten minutes for a fresh launcher audit and runs host checks. To repeat, run
`C:\Program Files\DentalPracticeAdmin\scripts\verify.ps1`, open `https://<ADMIN_HOST>`
and sign in. [`deploy/ACCEPTANCE.md`](deploy/ACCEPTANCE.md) holds what only a person can sign
off: the reboot, the unattended run and the restore drill. Back up `C:\ProgramData\DentalPracticeAdmin`.

Tasks come from the practice's private repository: within five minutes of a merge to its default
branch, the app installs it, and staff see it on the Reports & scripts page.
Change `tasks/` and `shared/` through pull requests. For each folder the launcher checks
that its latest change belongs to a PR merged into the default branch and its contents
match that merge. If verification fails, the installed reports keep running and staff
see a warning. Unrelated changes elsewhere in the repository do not block installation.

### How it runs

One Uvicorn process under WinSW and one five-minute Task Scheduler launcher, both as
`practice-app`, reading the installation's `.env`. Caddy fronts the application with HTTPS
([`deploy/Caddyfile`](deploy/Caddyfile)); other services on the same server add their own site
files to `C:\ProgramData\Caddy\sites`. Access is open to the internet so staff can work from
home, which makes the Google sign-in allowlist the only access control.

## Releasing

Before merging to `main`, run `scripts\release_gate.ps1` in a development checkout; it must end
"Release checks passed" (its production tier needs the recordings under `ADMIN_DATA_ROOT`).
