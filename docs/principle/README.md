# Principle: what we know about its website and Firestore

Principle publishes an API specification. Its website and the Firestore database behind it
are undocumented, so this folder records what tasks in this repository have learned about
them. It grows one task at a time: document what a task used and verified, including what
the data means, and nothing speculative.

- [firestore.md](firestore.md): document paths, fields and what they mean, and how writes behave.
- [website.md](website.md): navigating the web app, and what its forms do.
- [api-gaps.md](api-gaps.md): what the day sheet and bank reconciliation need that the REST API
  does not provide, and how payments are recorded.
- [patient-writes.md](patient-writes.md): contact updates, patient tags and the address format the website saves.

The REST API is covered elsewhere: `tests/spec/` and the pagination contract table in the
top-level README.

Execution audits wrap the shared API, Firestore read and browser-tool boundaries, including
direct chat exploration. Authentication exchanges are outside the Firestore audit boundary;
the browser login script reads credentials from its process environment. The audit tests in
`tests/test_task_lifecycle.py` verify local call evidence and credential exclusion with synthetic
inputs. This establishes recording behaviour, not new website or Firestore business semantics.

## Entries

Caller ID (production read, 2026-12-13) uses the [patient document fields](firestore.md#patient-documents)
projected by the private `caller_id` task. Paging by document name with an exclusive cursor
yielded 2,499 distinct standard numbers and 466 skipped phone entries. A number can occur on
multiple records. Neither count is a patient count.

Each entry says what the thing is, what it means or is used for, how it was verified (the
script or test that exercises it), and the date and Principle build it was verified against.

Entries explain meaning and gotchas. Values (paths, IDs, selectors) live once, in the code
that uses them, and entries link to that code rather than restating them.

Record field names, selectors and meanings only. Never record values from patient records.

Web build check (production public page, 2026-12-21). Two reads of the production page with
`check_web_build` identified `main.9a1efe52041ea4f7.js`. With an isolated database the first
read cleared the prior release's warning and the second kept it clear.
`tests/test_web_build.py` exercises this for each accepted build and checks that an
unrecognised build still warns staff.

## Which way to change Principle data

Write through the REST API. It applies Principle's own handling and stamps `updatedAt` and
`updatedBy`. Read Firestore when the API cannot answer a question, for example which
patients changed since a given time. Use the website only for behaviour that exists
nowhere else. Never write to Firestore directly: see [firestore.md](firestore.md).

## When Principle releases a new version

The web app's build is identified by the hashed name of its main script, `main.<hash>.js`,
which changes with every release. `principle.check_web_build(settings)` records a warning when the production build differs from
the one this repository last accepted, and staff pages show it. The release integration test reads the live page with an isolated
database. Each production service start checks again in the background, including after
automatic updates. A failed check does not block startup. Check the service log and staff
banners after deployment. The generic due-task launcher does not fetch the website.

When the warning appears:

1. Run the scripts and tests for the tasks in use: reads against production, writes against
   staging ([ADR 0006](../adr/0006-read-from-production.md)).
2. Fix anything that broke, and update the entries it affects.
3. Accept the new build in a pull request. The warning clears when the check next runs.

### Desktop imaging pilot

On 30 December 2026 a manual production browser check with a designated
test record showed that the launch action in Files can offer a Bridge
device picker. An inactive device could not be selected. Choosing the
local device opened the desktop without a password prompt. Workstation
processes and the imaging system's sign-in and selection events confirmed
the destination. The browser build was not captured. Repeat the check
after upgrades. This verifies launch only. Verify image transfer separately
before wider deployment as described in [desktop exit](../romexis-exit.md).
