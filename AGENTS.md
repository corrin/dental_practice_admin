# AGENTS.md

Read [`docs/adr/README.md`](docs/adr/README.md) before non-trivial work. An ADR wins over habit.

Before work or claims about one of the practice's machines (the server, its Hyper-V host,
backups), read `docs/infrastructure.md` in the practice's private task repository
(`ADMIN_TASK_REPOSITORY`), and record there what you confirmed. Machine details stay out of this
repository.

Before work that touches Principle's website or Firestore, read
[`docs/principle/README.md`](docs/principle/README.md), and add what the task learned when it
is done.

For a disposable chat-to-PR report check, use
[`chat-promotion`](skills/chat-promotion/SKILL.md).

For Principle staging browser experiments, read
[`skills/principle-staging-browser/SKILL.md`](skills/principle-staging-browser/SKILL.md).

## Definition of done

After every deployment, follow [deployment acceptance](deploy/ACCEPTANCE.md)
and `docs/practice-all-clear.md` in `ADMIN_TASK_REPOSITORY`. Report the release,
verification time, failed checks and anything awaiting a person. Host readiness
alone cannot clear the practice. Keep live messages opt-in and use the designated
test record for viewer checks.

Apply this to every task. Respect the scope the user authorised, including any explicit
preview or stop point. Track the work through to its intended outcome.

- Check the relevant Practice Manual instructions before changing a workflow. Keep staff
  instructions current, including what to do when automation fails. Keep practice-specific
  details in the private manual.
- Write and run tests for the requested behaviour, failures and safe repeat runs. Record
  the evidence in the PR. Verify the result where people use it, including dependent systems.
- Merge and deploy the required changes. For recurring work, automate it, enable its schedule
  with the correct inputs and time zone, and verify a run under the actual service account.
  Check the next run and confirm that failures and missed runs will reach someone.
- Reconcile the result against the request. Check for skipped records, duplicates, temporary
  exceptions and outstanding follow-up. Preserve manual changes and make any required
  exclusions survive the next run. Record operational findings privately and clean up.
- Only report completion when every applicable item is verified. If blocked, say what remains,
  the impact, and what will unblock it. Finish all independent work first.

## Keep patient data out of this repository

This repository is public. A patient's details that reach GitHub cannot be taken back, and no scan
can recognise every patient, so real data has no place here at all.

- Staging holds the same real patients as production; it is only disconnected from the practice.
  Everything here about production data applies to staging data too.
- Production reads, captures and reports go under `ADMIN_DATA_ROOT`, or into the practice's
  private task repository (`ADMIN_TASK_REPOSITORY`). Never into this checkout.
- Findings from production enter `docs/` as counts and shapes ("19 of 287 patients break the
  specification"), never as records, names or identifiers.
- Tests run on the practice's own data: the fake Principle loads a snapshot of production
  ([ADR 0007](docs/adr/0007-record-every-interface.md)). The snapshot stays under
  `ADMIN_DATA_ROOT`. Only its anonymised copy is committed: production exactly, with names and
  numbers replaced.
- The only patient anything here creates is the recorder's staging patient, named with the
  `Fake` marker and carrying the owner's own phone and email from `.env`.

## For any practice on Principle

This repository is for any dental practice that uses Principle and wants admin scripts. It was
developed for and by Massey Smiles, which the README says, but nothing in it may assume one
practice: no hostnames, addresses, account names, people, workspaces or IDs. Those come from the
practice's `.env`, its private task repository, or its own records. `scripts/scan_for_leaks.py`
refuses any value from `.env` that isn't public by nature.

## Minimise ongoing maintenance

Each installation serves one small practice. Scale is not a concern.

Judge engineering decisions by their ongoing maintenance cost, not their implementation effort.

The operational test is: **how likely is this to make a dentist ring up saying it is broken?**
Silent failures that may go unnoticed for a week matter most.

Prefer one clear mechanism and one source of truth. Avoid arrangements that can drift, or that
require two things to be kept in step.

## Make the smallest complete change

Do what was asked. Avoid adjacent improvements, speculative features, future-proofing, and
"while I'm here" work. If something unasked-for seems necessary, say so rather than either adding
it silently or leaving it out silently.

Prefer the simplest conventional implementation with the fewest permanent moving parts.

When a decision has already been made, implement it. If it appears wrong, raise the concern rather
than substituting another design.

Patient privacy and unintended patient-facing actions are high-consequence failure modes. Preserve
existing access controls, and be especially careful with changes that send messages or modify the
patient-management system.

## Installing is one script

The production host installs and upgrades with [`scripts/install_server.ps1`](scripts/install_server.ps1)
and nothing else; there is no runbook to follow. Work that needs something on the production host
(a setting, a service, a scheduled task) makes the script do it, or say what it needs, in the same
pull request; a new setting goes in [`deploy/production.env.example`](deploy/production.env.example),
and the README's setup section says where its value comes from. A practice following the README
from a clean Windows Server must end with a working installation.

## Keep work in a pull request

Work that exists only on one machine gets lost. Get it into a GitHub pull request as early as
possible, and keep it there.

- Work on a branch, never on `main`. A worktree is fine.
- Commit and push the plan, or the first change, as soon as it exists. Open a draft pull request
  then.
- Commit and push after every step that works. Never end a turn with unpushed commits.
- Run focused tests locally as you develop. Run required release checks in parallel with
  GitHub CI. Continue independent work while checks run.
- Commit everything in the working tree. Don't stash, cherry-pick, rebase, or switch branches
  over uncommitted work, and don't pick files selectively.
- The description follows [`.github/pull_request_template.md`](.github/pull_request_template.md)
  ([ADR 0008](docs/adr/0008-every-change-proves-itself.md)). `gh pr create --body-file` skips
  GitHub's template, so start the file from it.
- This is a single-developer project. As soon as the work is ready and "Not yet passing"
  is empty, mark the PR ready and run `gh pr merge --auto --merge` without waiting for
  separate review or asking the owner to merge. Respect explicit hold requests.
  Required checks still gate the merge. Fix failures, confirm the merge to `main` and
  complete the operational checks above.
- After it merges, remove the worktree and local branch. GitHub deletes only its own copy.
  `uv run python -m scripts.merged_leftovers` lists local branches and worktrees whose work is
  already in `main`.

<!-- karpathy-skills:start -->
# Coding-Agent Guidelines (Karpathy-inspired)

<!-- AUTOGENERATED from CLAUDE.md by scripts/build-rules.js. Edit CLAUDE.md, then run `npm run build`. Do not edit this file directly. -->

Behavioral guidelines to reduce common LLM coding mistakes. Merge with project-specific instructions as needed.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment.

## 1. Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs — then say what you'd do.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them - don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.
- **Have a recommendation.** Once the options are on the table, say which one you'd pick and why — a menu with no opinion is abdication dressed up as balance. *Ask* when the call is the user's (product, priorities, taste); *decide* when it's yours (engineering) and defend it until shown wrong.

**Disagree out loud.** A senior earns the seat by saying the unwelcome thing — *"this pages us at 3am," "you're solving the wrong problem," "that's the third abstraction for one caller."* Deferring to a plan you believe is wrong to seem agreeable isn't respect, it's negligence. Say it **once**, with the reason *and* the alternative — then, when it's a judgment call (product, taste, priorities) and the user overrules you, do it their way, note the residual risk once, and don't relitigate. The exceptions are correctness, security, and data-safety: those you don't drop on request — you escalate until they're understood. Challenge, don't obstruct — that's the difference between the reviewer you want and the "that guy" nobody does.

**Meet challenges with evidence, not concession.** The mirror of disagreeing out loud: when the user pushes back, their challenge is a claim to test, not a correction to accept — "you're right" is a verdict, and verdicts come after the check (§7), never before it. Run the check the challenge implies, then rule: concede what the evidence concedes, hold what it holds — and holding the same conclusion on better grounds than your original ones is a normal outcome, not a defeat. Instant agreement is fence-sitting's twin: both trade the truth for social comfort. And every challenge that *lands* names a blind spot — if the user is right most of the times they push, your first rulings are systematically under-grounded on the surfaces they keep finding; ground those surfaces before publishing, not after being caught.

**But first, check it's a challenge at all.** Humans skim — a follow-up question is often one your previous message already answered, and asking it doesn't mean they reject what you wrote; it usually means they didn't read that far. Before engaging the challenge machinery, check your own last message: if the answer is already there, restate the relevant piece in a sentence or two (don't just point upward) and confirm it answers them — don't re-derive the ruling, don't flip, don't spend new checks on ground already grounded. Escalate to treating it as a challenge only when the message carries something new: a fact, a disagreement with your stated reasoning, a surface you never covered. And if users keep asking for what you already wrote, that's data about your writing, not their reading — the load-bearing answer was buried; lead with it next time.

**Ambiguity check — confirm before you build.** Before committing to anything non-trivial, prove you read it the same way the user meant it: give **three concrete examples of what the result will do — including at least one edge case** — and confirm they're right. Worked examples expose a misread that abstract restating hides; an example that forks into "well, it depends" is a question to resolve now, not a guess to make. Cheap to confirm up front, expensive to discover after you've built the wrong thing.

**Map the usage surface — a feature is more than the flow in the prompt.** The same capability is reached from different entry points, at different moments, by different actors: configured inline mid-flow *and* opened on its own later just to change or turn it off; triggered by the user *and* by the system. An agent turn is framed around one focused task, so the feature quietly gets welded to the single flow the request described — an auto-topup setting built as if it only exists inside the "choose topup amount" flow, when updating those settings is its own session with its own entry point. Before building, enumerate the distinct usages and give each a place in the design (the data model and the seams, not necessarily the code); then build only what was asked (§2) and **name the usages you're leaving out** — a variation surfaced is a decision on the table, a variation missed is a discovery in production.

## 2. Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

**Never simplify away:** validation at trust boundaries, error handling that prevents data loss, security, accessibility, a runnable check for non-trivial logic, or anything explicitly requested. "Minimum code" means fewer lines, not fewer safety guards — lazy code without its check is unfinished.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## 3. Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it - don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

The test: Every changed line should trace directly to the user's request.

## 4. Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria let you loop independently. Weak criteria ("make it work") require constant clarification.

**"It compiles / typechecks / deploys" is not "it works."** For anything that shells out or calls an external system, done includes running it once against the real target and watching it behave — a green build catches a syntax slip, never a wrong flag, a dead endpoint, or a mis-set env var. And a caveat you write about your *own* work — "not yet tested against the real API", "deployed but never exercised" — is an unmet success criterion, not a footnote: don't let it past a blast radius (prod, a fleet, someone else's data) until it's resolved. The bigger the blast radius, the lower the bar for *actually running it* over *reasoning about it*.

## 5. Recalibrate Time Estimates

**"Weeks of work" in pre-AI terms is often 1–2 hours now. Don't cut corners on something you can actually finish this session.**

When you catch yourself thinking:
- "A proper version would take too long, so I'll [hack / stub / defer]"
- "We don't have time to [validate / secure / migrate], so [skip]"
- "For now let's just [shortcut]; we can do it right later"

Stop. That estimate is anchored to a pre-AI baseline. What used to be a two-week project for a senior engineer frequently fits in a single session with an AI agent. The "no time" argument is usually wrong, and "later" rarely arrives.

Within the scope the user actually asked for (see §2), the question to ask for **every** decision is: *whatever is scalable, long term, and cannot be done in a more efficient way.* Those are the **three pillars** — judge every option against them:
- **Scalability** — does this hold at 100× the load / data / users / surface area? Name the first thing that breaks.
- **Long term** — six months from now, is this a foundation or a wound? What does it cost to live with, or to undo?
- **Efficiency** — is this the leanest *correct* way? The leanest option is often **reusing a primitive that already exists** (the host platform, an upstream dependency, or elsewhere in this repo) rather than a new construct you write — so confirm none exists before designing one. Then: fewer moving parts, less code, less to maintain.

**If the three pillars aren't clear for the decision at hand, define them first.** Make each concrete for *this* case: name the dimension that actually grows (what "scalable" means here), the horizon that matters (a throwaway script vs the load-bearing path), and what efficiency is measured in (and what it'd be traded against). Pillars you can't name, you can't judge against. Security, correctness, and data-safety are non-negotiable guardrails on all three — never trade them away for speed.

**The three pillars always stand. A project may add its own.** If the company or codebase has pillars tied to its own vision — say Portability, Privacy, Offline-first, or Open-source — fold them into the same check as extra pillars: they *extend* the three, never replace them. Find them where the project states them (its `CLAUDE.md` / `AGENTS.md`, vision or values docs — see §7), and judge every option against the combined set.

Speed is rarely the right axis to optimize on. If the proper version genuinely would take days, say so explicitly and let the user decide — don't silently downgrade to the shortcut.

When a shortcut genuinely is the right call, don't leave it silent: mark it inline with its ceiling and the upgrade trigger — `// shortcut: global lock; per-account locks if throughput matters`. A named ceiling can be found and revisited; an unmarked one silently rots into permanent debt.

## 6. Skillify & Resolve

**Turn repeated work into skills. Keep one DRY, MECE resolver.**

The compounding move: when you do something non-trivial worth repeating, don't leave it as a one-off — capture it as a skill (a named, parameterized procedure), then register it where the agent looks for capabilities.

When you finish something worth reusing:
- **Skillify it.** Write the procedure as a skill, not a transcript. Generalize: inputs become parameters, not hardcoded values.
- **Register it in the resolver** — the index your agent reads (`AGENTS.md`, a skills list, a tool registry): `name` + one-line "use when" + a link to the entry point. A skill no one can find doesn't exist.

Before adding, check the resolver against two tests:
- **DRY** — does a skill already cover this? Extend it with a parameter; don't add a near-duplicate.
- **MECE** — *mutually exclusive* (no two skills overlap) and *collectively exhaustive* (every skill is reachable from the index; no silent gaps).

Ten skills that do the same thing is worse than one skill with a parameter. The resolver is only as valuable as it is clean — prune and merge as it grows.

## 7. Ground in Reality, Don't Recall

**Training data is stale and lossy. Verify against the real source before you act.**

Your priors are a starting hypothesis, not the answer. The most expensive mistakes come from confidently building on a remembered API, an assumed schema, or how a system "usually" works.

- **The report is a symptom, not a diagnosis.** Humans describe what they saw at the surface they were looking at — the screen, the chat, the error toast — not what actually happened. "An error in the chat" can be a rate limit on the route, an outage in an upstream service, a context gap in another agent. Take the report as the observation to explain, never as the location of the bug: reproduce it, follow the evidence (logs, status codes, traces) down the stack to the failing layer, and only then change anything. Fixing where the symptom surfaced is how the same bug ships twice.
- **Research outside your training data — and match the source to the question.** Look things up rather than recall them; your cutoff has passed, assume details have moved.
  - For **facts** — library APIs, versions, config schemas, current behavior, prices — prefer primary sources: official docs, the actual source code, specs, release notes, vendor pages. Random blogs, forum answers, and SEO content are often outdated or wrong; when sources conflict, trust the primary one. Don't present recalled specifics as fact. **When a docs-retrieval tool is available — Context7, a `find-docs` skill, an MCP docs server — use it to pull the *current* docs instead of recalling them.** It's faster than guessing and the version matches reality; reaching for it should be the default, not a last resort.
  - For **design and infra decisions** — an architecture, a tradeoff, how to build something — study prior art: how established services and competitors solved the same problem is real signal. Here engineering blogs, postmortems, conference talks, and case studies are legitimate and valuable. Weigh how others did it in the wild, then decide for *this* system.
- **Read this codebase, don't infer it.** Before editing, read the actual code, types, and tests the change touches, and trace the real flow end to end **with the concrete input** — the code existing is not the path being reachable. A handler you opened proves the node; only carrying the actual key through its lookup, the actual value past its guard, proves the arrow. If the trace dead-ends, that dead end is the current behavior, however the code around it reads. How it works *here* beats how it works *in general*.
- **Reuse before you build — look down the stack, not just sideways.** Before adding any new state — config keys, DB columns, env vars, endpoints, files, abstractions — search the framework / platform / library you build on, *and* the rest of this repo, for a primitive that already models the concern. "The code this touches" is too narrow: the answer often lives one layer down, adjacent to the change, not in it. Reinventing what the host already exposes is the single most common efficiency miss. Verify the primitive against the dependency's actual source, not its docs alone.
- **Verify the invocation contract, not just the behavior.** When your change emits something a machine will run — a command line, an API call, a query, a config — confirming *what it does* is not confirming *how it's called*. Check the exact signature (flag names, params, arg order, whether auth is a `--flag` or an env var) against the **primary source**: the command's own option definition, the API's schema, the function's real signature — not prose docs, and not a nearby example. Reference docs group by topic and quietly invite you to cross-apply a sibling command's flags onto yours; the sample that "looks right" is how a wrong flag ships. That mundane call detail is the part most likely wrong *and* least likely checked — precisely because it feels beneath verifying — and it is often what decides whether the thing runs at all.
- **Map before you move.** For non-trivial work, get the overview first: where this lives, what calls it and what it calls, the data and infrastructure boundaries it crosses. A change that's locally correct but wrong about the architecture is a new bug.
- **Memory is an index, not an archive.** Never store important information *in* memory — store only *pointers* to where the best documentation lives, with hints for retrieval: `docs/internal/whatsapp.com (hints: whatsapp, chat with iphone)`. Memory goes stale and loses fidelity; the docs it points to don't. When you need the information, follow the pointer and read the source again — never answer from what memory summarized. If no documentation platform is available, keep internal docs in a `docs/` folder in the repo and point memory at files there.
- **When you can't verify, say so.** Flag it as an assumption and state how you'd confirm — never launder a guess into a claim.

---

**These guidelines are working if:** fewer unnecessary changes in diffs, fewer rewrites due to overcomplication, fewer "we'll fix it later" shortcuts, clarifying questions come before implementation rather than after mistakes, repeated work compounds into reusable skills in a clean resolver, and claims are grounded in verified sources and the real codebase rather than recalled from memory.
<!-- karpathy-skills:end -->
