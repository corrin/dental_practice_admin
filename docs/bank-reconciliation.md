# Bank reconciliation: plan

## Context

Money reaches the practice's bank account in two ways, and staff have to account for every
deposit:

- **Batch deposits.** A card acquirer (Smartpay, Paymark EFTPOS) or an insurer (Southern Cross,
  ACC) pays one lump sum. Each payment inside it was already entered in Principle at the desk.
  The deposit has to equal the sum of those payments; when it doesn't, a payment was missed or
  entered wrongly.
- **Individual deposits.** A patient, parent or partner pays by transfer or weekly automatic
  payment. Nothing is in Principle yet. Someone has to work out whose debt it pays and record the
  payment.

A sample of ten days (1–10 October 2026) had 41 deposits:
- 17 card settlements (one or two a day);
- 10 insurer batches;
- 11 automatic payments, nearly all the same payer and amount every week (payment plans);
- 7 one-off transfers, often from an account in a different name from the patient;
- 3 oddities: a one-cent account check, a reference naming only the practice, and a
  non-patient payment.

So patient matching is about two deposits a day, and over half of those repeat weekly.

The goal is one admin page that shows every deposit not yet accounted for, does the arithmetic
for batch deposits, proposes the patient and invoice for individual ones, and records confirmed
payments in Principle.

Decisions made:
- Bank data comes from **Akahu** (NZ open banking).
- Confirmed individual matches are recorded in Principle through the REST API
  (`createTransaction`).
- An LLM (a fast model) ranks and explains candidates for individual deposits. The practice's
  OpenAI plan does not let the provider retain data, so sending patient names and balances is
  accepted. ADR 0005's rule against AI covers scheduled tasks; this is an interactive page and a
  person confirms every match.
- Wrong matches are corrected on the page with **Remove & redo**.
- Card and insurer deposits frequently won't add up, typically because reception forgot to
  record a payment. Settlements can arrive more than a day late.
- **Every mechanism copies a named product.** Where the plan has no source for something, it says
  so and why. Bank reconciliation is solved; the established designs already contain the
  lessons those products learned the hard way.
- Smartpay's own transaction list is used if a way to get it is found (Phase 4).

## The reference: Xero's reconcile screen

Bank reconciliation is a solved UI problem. We clone **Xero's reconcile screen and Find &
Match**, the screen the practice's accountant already knows, and add two things Xero lacks:
memory of which bank account pays for which patient, and a visible reason on every suggestion.

What we copy, with sources:
- **One row per deposit:** the deposit on the left, the single best match on the right, one
  **OK**, and "*n* other possible matches" beneath
  ([Xero: Reconcile your bank account](https://central.xero.com/s/article/Reconcile-your-bank-account)).
- **Find & Match:** search by name, invoice number or amount; tick several invoices across
  patients; **Split** the last one for a part payment; a running total that must reach $0.00
  before OK is enabled
  ([Xero: Find & Match](https://central.xero.com/s/article/Reconcile-a-bank-statement-line-using-Find-Match),
  [part payments](https://central.xero.com/s/article/Record-a-part-payment-during-reconciliation)).
- **Two ways to correct a match**
  ([Xero: Fix an incorrectly reconciled line](https://central.xero.com/s/article/Fix-an-incorrectly-reconciled-bank-statement-line)):
  - **Unreconcile** unlinks the deposit and keeps the payment in Principle.
  - **Remove & redo** reverses the payment this page created, and the deposit goes back to
    unmatched.

  Like Odoo and ERPNext, the page only ever reverses payments it created itself.
- **A label on every match saying how it was made:** Rule, Sum, Suggested or Manual.
  Hovering shows the reasoning. Xero's automatic reconciliation (JAX) and MYOB both do this. It
  is what lets a wrong match be noticed in a review list, rather than a week later.
- **Plain confidence tiers, not percentages.** QuickBooks hides low-confidence suggestions; we
  show them in **Needs a person** with no pre-selected match. When two candidates score the
  same, nothing is suggested, which is ERPNext's rule for ties.
- **Exclude:** a reversible "not a patient payment" state with a required reason, like
  QuickBooks' Exclude. It covers one-cent checks, refunds and non-patient money.

What practice software does: none of the dental or medical systems we checked matches a bank feed
to patients. They push to Xero, use deposit slips (Open Dental), or use a clearing account per
card channel. A card settlement is matched to the day's card total, not to patients. That is the
batch-deposit design below.

## Design

### Deposits are tracked by state, not since-last-visit
Every Akahu transaction is stored by its Akahu `_id` with a status, and the page shows every
unresolved deposit however old. If the page instead showed only deposits since the last visit,
an unfinished visit would silently lose deposits. Each fetch re-reads from the oldest unresolved
deposit, and at least the last 14 days, and updates rows by `_id`, so re-fetching does no harm.
Only credits are stored.

SQLite tables in `storage.py`:

**`bank_deposits`**
- Columns: `akahu_id` (primary key), `date`, `amount_cents`, `description` (as the bank sent
  it; the payer's name is part of it), `particulars`, `code`, `reference`, `status`,
  `decided_by`, `decided_at`, `note`. Phase 2 adds `kind` (`batch`/`individual`) and `method`.
- `status` is `open`, `matched` or `excluded`; Phase 3 adds `recording` and `check`.
- `method` (Phase 2) is one of `rule`, `sum`, `suggested` or `manual`.

**`bank_matches`**
- Columns: `akahu_id`, `principle_transaction_id`, `patient_id`, `invoice_id`,
  `amount_cents`, `created_here`.
- A batch deposit has one row for each existing payment it covers.
- An individual deposit has one row for each existing payment it matched
  (`created_here` = false) and one for each payment the page created (`created_here` = true).
  A Phase 1 match to an invoice has no `principle_transaction_id`: staff key that payment in
  Principle by hand.

**`payer_links`**
- Columns: `payer_name`, `patient_id`, `created_by`, `created_at`.
- This is the memory: which payer pays for which patients. Akahu gives no payer account
  number (Phase 0), so it keys on the payer name: the deposit's description in capitals with
  its digits removed, which is how Phase 0 grouped repeat payers.
- A row is written when staff confirm a match. It is listed on a **Remembered payers** view
  where any link can be deleted.
- The memory is plain rows that staff can see and edit, as in Actual Budget, not a hidden model.
  One payer can link to several patients (a parent paying for a family).

**`bank_account`** and **`bank_fetch`** hold when Akahu last read the bank, and when Fetch now
last ran and what failed in it, for the page header.

**`principle_cache`** and **`principle_cache_marks`** hold the unpaid invoices, complete payments
and patient names the page shows, and how far each has been read, so showing the page makes no
calls to Principle. Fetch now refreshes them by `updatedFrom`; the header shows when Principle
was last read, in red after two days, as for the bank.

### Fetching from Akahu
- An Akahu "personal app" on the practice's own account. `AKAHU_APP_TOKEN` and
  `AKAHU_USER_TOKEN` are validated in `Settings` at startup (ADR 0002). The account is the one
  active account `GET /v1/accounts` returns, as in akahu_to_budget; more than one is refused.
- `GET /v1/accounts/{id}/transactions?start=…`, paged by `cursor.next`. Deposits carry
  `description` and, on most, `meta.particulars`, `meta.code` and `meta.reference`; never
  `meta.other_account`. `date` is NZ midnight in UTC, so its NZ day is the next UTC date.
- The page header shows **"Bank data as of <time>"** from the account's `refreshed` field. It is
  red when the data is over two days old, so an expired bank connection is noticed the same day.
  Akahu errors are shown on the page.

### Recognising batch deposits: rules
A short list of rules in `Settings` classifies a deposit as a batch and names the Principle
payment method it settles. Each rule is a pattern in the deposit's description (Xero matches
on payee and reference the same way); the channel name is not always in particulars, for example
Smartpay's is in `code`. Phase 0 found `SmartpaySett` → Credit Card, `PAYMARK` → EFTPOS,
`SouthernCros` → Southern Cross and `ACC Claims` → ACC Payment and `acc`. Everything else is
individual. A rule-classified deposit is labelled **Rule**.

### Batch deposits: deposit slip against a clearing queue
Copied from:
- [Open Dental's deposit slip](https://www.opendental.com/manual/depositslip.html), a dental system
  many practices used before Principle;
- the clearing account per card channel that
  [Cliniko](https://help.cliniko.com/en/articles/1023944-reconcile-in-xero-when-using-the-cliniko-integration)
  and Core Practice recommend;
- Xero's Find & Match for the difference.

**The queue.** Every payment recorded in Principle under a batch method waits in that channel's
queue until a deposit claims it. The channels are Smartpay, Paymark, Southern Cross and ACC. A
Smartpay deposit is that terminal's takings only: no cash and nothing from Paymark. Phase 2
checks that Principle can tell Smartpay and Paymark payments apart; if it can't, the two share
one queue. Because a deposit claims items from the queue rather than a fixed day, a settlement
that is days late still matches. The page header shows each queue's total and the date of its
oldest item, the equivalent of an undeposited-funds balance. The oldest date is red when it is
more than a week old, which means a settlement never arrived or a payment was recorded under the
wrong method. The red threshold is ours; the products above show the balance only.

**The deposit slip.** Opening a batch deposit shows that channel's queue as a list with
tick boxes and a running total against the deposit, as on Open Dental's deposit slip.
- Card deposits: the takings day the channel settles is pre-ticked: the day before for
  Smartpay, the same day for Paymark (Phase 0). Pre-ticking the oldest unclaimed day instead
  would pick a day that never settled. If the ticked total equals the
  deposit, the row shows ✓ in the list and one OK confirms it, labelled **Sum**.
- Insurer deposits: Principle stores no batch number (Phase 0). Southern Cross pays the
  previous day's payments, so those are pre-ticked. ACC payments are often recorded after the
  money arrives, so nothing is pre-ticked and the deposit waits until they are.
- Nothing is written to Principle when a batch deposit is confirmed; it only writes the
  `bank_matches` rows.

**A difference.** The slip shows "$185.00 more in the bank than ticked". As in Xero's Find &
Match (**New Transaction**) and QuickBooks' **Resolve difference**, the missing item is added
from inside the match screen:
- **Add missing payment** opens Find & Match restricted to unpaid invoices, filtered by default
  to patients seen on the takings day. Nothing in it is pre-selected; staff tick the invoice
  themselves, as in any Find & Match. The API cannot record a card method (Phase 0), so risk 1's
  fallback applies: staff key the payment in Principle as they do today, and the slip claims it
  on the next Fetch now.
- If Smartpay's transaction list is available (Phase 4), the slip shows terminal payments with
  no Principle payment of the same amount beside it, which names the missing payment directly.
- **Accept difference**, like Xero's Adjustments, needs a reason, and labels the match
  **Accepted difference** in Reconciled so it stays visible.

OK is only enabled when the difference is $0.00 or accepted.

### Individual deposits: candidates and suggestions
Reception already records almost every transfer in Principle (Phase 0). As Xero suggests an
existing transaction of the same amount before offering to create one
([Find & Match](https://central.xero.com/s/article/Reconcile-a-bank-statement-line-using-Find-Match);
its bulk-reconcile guidance warns against reconciling a line whose invoice is already paid), a
transfer is first matched to an unclaimed Principle payment of the same amount within a week,
under a method reception uses for transfers (Direct Deposit, WINZ). With one such payment it is
the suggestion, labelled **Sum**, like a batch of one. With several, such as weekly plan
payments of one amount, nothing is pre-selected (ERPNext's tie rule) and they are listed as
other possible matches. The steps below apply only when there is no such payment.

1. **Narrow the candidates in code.** The page loads patients with an outstanding balance and
   their unpaid invoices (the calls are chosen and timed in Phase 0). It keeps about 10 for each
   deposit, using:
   - patients linked to the payer's name in `payer_links` (Odoo learns the payer's account
     number the same way; Akahu gives no account number);
   - an invoice number or patient name token in particulars, code or reference;
   - a surname matching the payer name;
   - an amount equal to an invoice or patient balance.
2. **A remembered payer is a reason, not a match.** Names are shared, so a `payer_links` row
   is shown to the LLM and to staff as a reason, and never short-circuits as **Remembered**
   (Phase 0, risk 4).
3. **The LLM ranks the rest.** This is the equivalent of Xero's and QuickBooks' learned
   suggestions; their ranking isn't published, so there is no ranking to copy. A fast model gets the deposit and the short list. It returns a
   ranked list, each item with a one-line reason and a tier (`likely`/`possible`). It never
   records anything. The model is a setting separate from `agent_model` and uses the same OpenAI
   client. A suggestion from the LLM is labelled
   **Suggested**. If the model call fails, the deposit's candidates are listed unranked in
   Needs a person under "Suggestions unavailable: <error>", so the failure is visible.

### What staff see for an individual deposit
Illustrative data only:

```
12 Oct  $185.00   J & M SMITH
        Particulars: SMITH   Code: DENTAL   Ref: LILY
──────────────────────────────────────────────────────────────────────
Lily Smith (9)                owes $185.00              [Suggested]
  "Reference says LILY; this payer has paid Lily's invoices before."
  Invoice 28 Sep · Dr A · Exam, 2 fillings · $185.00
  Family: Jane Smith ($0), Tom Smith (12, owes $90)
  This payer has paid for: Lily ×2, Tom ×1
                                                            [OK]
2 other possible matches ▾
                         [Find & Match]  [Exclude…]
```

For each candidate:
- name and age, to tell people with the same name apart;
- each unpaid invoice with its date, practitioner, a short treatment summary and the amount;
- family members and what they owe, if Principle exposes family links (Phase 2);
- who this payer has paid for before;
- the reason and the method label.

The deposit is shown exactly as the bank sent it.

**Find & Match** searches patients by name or invoice number. As Xero's lists transactions
already entered as well as invoices, it lists the patient's unclaimed Principle payments first,
then their unpaid invoices of any age, oldest first, with tick boxes and amounts pre-filled.
Ticking a payment matches it; ticking an invoice creates a payment (Phase 3). Staff can add other
patients, for example siblings. The last invoice can be **Split** to make a part payment, which
is how a weekly $30 plan payment is applied. OK is enabled when the remaining amount is $0.00.

If the deposit is more than all of the patient's unpaid invoices, the extra cannot be recorded
through the API, because the API has no way to create an account credit. The deposit is matched
as far as the invoices go, and the row stays flagged **"Record $X credit manually in
Principle"** until someone ticks it done. This gap is also listed in
`docs/principle/api-gaps.md`.

### Page layout (`/reconcile`, Jinja, minimal JS)
- Header: when the bank and Principle were last checked, in red when out of date, and
  **Check again**.
- Four tabs, as in Xero:
  - **Reconcile** is the todo list: only deposits that still need a person, oldest first,
    in one layout. Each row says what to do in one sentence and has the button that does it:
    **OK** for an exact match held back for a stated reason, **Done** after fixing Principle
    (it checks again), or **Find & Match**. **Not a patient payment** asks why.
  - **Reconciled** holds past work: matches with their method and who made them, and
    exclusions with their reason, each with Unreconcile or Undo.
  - **Bank statements** lists every deposit with its status, linked to where it is.
  - **Account transactions** lists every completed Principle payment with the deposit it
    arrived in, or "Not in a bank deposit" for money Principle expects the bank to show.
- An exact match with nothing holding it back reconciles itself on Check again, so the todo
  list never asks for a bare OK. Held back: a deposit staff unreconciled, a card day with
  another deposit or a $0.00, deleted or already matched payment, and a transfer matched only
  by first name and initial or sharing its date and amount with another.

### Writing to Principle (ADR 0005 write rules)
**Confirming an individual match.** For each ticked invoice the page calls
`createTransaction` on `/v1/patients/{pid}/invoices/{iid}/transactions`. The call carries:
- `provider` `manual`, the only value the API accepts, so no payment method;
- the amount;
- `reference` set to the Akahu id, so every payment can be traced back to its deposit and its
  bank date. Xero dates the payment by the statement line; Principle's API cannot, as it ignores
  `createdAt` and dates the payment when the call is made (Phase 0; requested in
  `docs/principle/api-gaps.md`).

The steps are:
1. Set the deposit to `recording` and write the `bank_matches` rows **before** calling the API.
2. On success, store each returned transaction id. When all of them are stored, the deposit
   becomes `matched` and the `payer_links` row is written.
3. On an uncertain failure (a timeout or a 5xx error), set the deposit to `check`, and **never
   retry automatically**. A **Check** button looks for our reference with `listTransactions` on
   each invoice. It sets the deposit to `matched` or back to `open`.

**Remove & redo** reverses only payments with `created_here` set. It uses `updateTransaction`
to void them; Phase 3 verifies on staging that this is possible and what Principle shows
afterwards. If it cannot, Phase 0's fallback for risk 1 applies. The deposit returns to `open`. If `payer_links` links the payer to that patient, the
confirmation asks "Forget that this payer pays for <patient>?" so a wrong link is dealt with
at the moment it is found.

**Unreconcile** deletes only the page's own `bank_matches` rows, and never touches Principle.

Every write to Principle, and every exclusion, goes into the audit log (`audit.py`) with the
staff member's email.

## Phases

The order follows risk: whatever is most likely to fail, and would change the most if it did,
is tested first.
- **Phase 0** tests the technical unknowns that could break the design, with throwaway scripts
  on staging and on real data.
- **Phase 1** tests the next biggest risk, whether the page shows what reception needs to
  decide, by putting a plain version in front of them.
- **Phase 2** tests whether the suggestions and deposit slips are right often enough to save
  time.
- **Phase 3** turns on production writes, after testing on staging what Phase 0 left open.
- **Phase 4** is optional.

### Phase 0: test the riskiest parts first
About two days. The scripts are committed under `scripts/spikes/` while Phase 0 runs, and
removed in the last commit of the Phase 0 PR, so `main` never carries them and git history keeps
them for re-running a questioned finding. They write their output (real deposits, payer names,
Principle payments) outside the checkout, to the same data directory as the app's SQLite, never
into the repo. Findings go in `docs/principle/`, and gaps in `api-gaps.md`. Ranked by how likely each is to fail and how much of the design it would change:

| # | Risk | Why it may fail | How it is tested | If it fails |
|---|---|---|---|---|
| 1 | Recording and voiding a payment through Principle's API | Never used; the fake doesn't implement invoices; Principle's own handling is unknown | On **staging** (following `skills/principle-staging-browser/SKILL.md`): create a bank-transfer payment on an invoice, a part payment, and a card payment dated in the past; then void each. Record the valid `type`, `provider` and `status` values, whether invoice `status`/`paidAt` and the patient's `accountSummary` update, and what Principle's own screens show | No create: the page stays a matching aid and staff key payments. No void: Remove & redo becomes "fix in Principle", and the page tracks it until done |
| 2 | Card days add up at all | Smartpay and Paymark may share one payment method in Principle; settlements may be net of fees; the takings day may follow entry date or appointment date | On a month of real deposits and Principle payments: sum each card method per day against each settlement, both ways of dating | Shared method: one combined card queue. Net of fees: the fee becomes an expected difference. Neither adds up: the slip is a checklist, not a sum |
| 3 | Listing patients who owe money, with their unpaid invoices, fast enough for a page load | No outstanding-balance query is known; earlier work found unreliable totals on some endpoints | Time the candidate calls (`listInvoicesByDateRange`, per-patient `listInvoices`) against real data and compare a sample of balances with Principle's screens | Cache the unpaid-invoice list for suggestions, refreshed on Fetch now; the chosen invoices are always re-read from Principle before a match is confirmed, so a stale cache can only cost a suggestion |
| 4 | Akahu gives the fields matching depends on | Particulars, code, reference and `other_account` vary by bank and payment type | Create the personal app, connect the account, dump a month | Memory keys on payer name instead of account number. Names are shared, so a name link is only a reason shown to the LLM and staff, and never short-circuits as **Remembered** |
| 5 | Insurer payments are entered per patient before the deposit | Assumed for Southern Cross and ACC | Check a month of each in Principle | Import ACC's ProviderHub remittance CSV instead |

**Milestone 0:** each risk has a recorded answer, and the design is adjusted where one failed.

#### Phase 0 findings (2026-10-10)
Details are in [`api-gaps.md`](../principle/api-gaps.md). Deposits are 1 September to 9 October
2026 from the practice's DAY TO DAY account. The scripts are in this pull request's history under
`scripts/spikes/`, last present in the commit before their removal.

| # | Answer so far |
|---|---|
| 1 | **Partly answered; create works, with limits.** One staging create succeeded. The API cannot set the payment method (only `provider` `manual`) or the date (`createdAt` is ignored), and straight afterwards the invoice was still `issued` with nothing allocated. Voiding was not tested: after that write, staging work stopped at the owner's direction (production reads only). The test payment is still on staging, reference `spike-2aabbd98-…`. |
| 2 | **Card days add up.** Smartpay settles Principle's Credit Card payments the next day; Paymark settles EFTPOS the same day; both gross, with no fees taken. 25 of 30 Smartpay and 22 of 31 Paymark deposits equal one day's total exactly, and every unexplained one is on or before 19 September. One difference is exactly a payment recorded under the other card method. Two queues. |
| 3 | **Fallback applies.** Listing all invoices takes 99 s, while only 32 are unpaid (29 patients). Refreshing by `updatedFrom` takes 1.5 s for a day, 3.7 s for a week, so the unpaid list is cached and refreshed on Fetch now. Reading one patient's unpaid invoices takes about 1.4 s. The client refuses invoices and some patients (see api-gaps), so Phase 1 starts by fixing `principle.py`. |
| 4 | **Failed: no payer account number.** No deposit has `meta.other_account`. `particulars` is on 65 of 72 transfers, `reference` 48, `code` 37. The fallback applies: memory keys on payer name and never short-circuits. 57 of 72 transfers come from 16 payers who paid more than once. The account's `refreshed` field exists, with separate balance, meta and transactions times. |
| 5 | **Southern Cross yes; ACC after.** Southern Cross payments are per patient and recorded before the deposit: all 24 deposits equal the previous day's payments. ACC payments are often recorded after the deposit: 5 of 8 deposits are explained once later payments are counted, 3 are not. Neither carries a batch number. Principle's `acc` provider also has `pending` and `failed` rows; only `complete` ones join a queue. |

Transfers: of 56 old enough to judge, 53 have a Principle payment of the same amount within a
week (46 Direct Deposit, 4 WINZ, 2 account credit, 1 EFTPOS) and 3 have none. Most are recorded
the same day; 17 fall exactly a week away, which is why ties suggest nothing. The design now
matches existing payments first, as Xero does (see "Individual deposits").

### Phase 1: a basic read-only page
Staff see every deposit and can match it by hand. Matches are recorded in the page's own tables
and Principle is not touched; payments are still keyed into Principle as they are today. Principle stays the record of payments; a Phase 1 match only notes that the
deposit has been dealt with and which patient it was for. These records stay as history when
Phase 3 starts. Only matches confirmed from Phase 3 onwards create
payments.

Build:
1. Fix the client refusals in `api-gaps.md` that block these reads: invoices with allocations,
   and patients with a spaced phone number. The third, split payments in transaction lists,
   is fixed in Phase 2, whose queues read them. Cache the unpaid-invoice list, refreshed by
   `updatedFrom` on Fetch now.
2. `Settings` for the Akahu credentials. A small Akahu client using httpx, with a fake
   transport for tests.
3. `bank_deposits` and `bank_matches` in `storage.py`, and fetch-and-update by Akahu id.
4. `/reconcile` with the To reconcile, Reconciled and Excluded tabs, and the "Bank data as of"
   header.
5. Find & Match, read-only: search a patient and see their unpaid invoices from Principle. Tick
   invoices, see the running total, and press OK to record the match locally.
6. Exclude with a reason, and Unreconcile.
7. The fake Principle: add read routes for invoices to `tests/fake/`, shaped from the real
   responses, and update `tests/test_fake_covers_catalogue.py`, which currently expects
   invoices to be unhandled.
8. Tests: re-fetching does not duplicate deposits; a split must reach $0.00; Exclude needs a
   reason; e2e: match a deposit by hand.

Reads from Principle use the existing API client, with the calls Phase 0 timed.

**Milestone 1:** reception uses the page alongside the manual process for a week. We note what
they look for that the page doesn't show.

### Phase 2: batch deposits and suggestions
Before building, from Phase 1's real data, using the method names Phase 0 found:
- Whether the insurer batch number is kept on the payments.
- Whether family or guarantor links can be read.
- Smartpay: whether the merchant portal has an API or a downloadable transaction report (this
  decides Phase 4).

Build:
1. `Settings` for the batch rules and the matching model. The batch rules, the clearing queues and the deposit slip, including the stale-item warning.
2. `payer_links` and the Remembered payers tab.
3. Candidate narrowing and the LLM ranking, with method labels, reasons and the
   "Suggestions unavailable" fallback.
4. Tests:
   - a card day that adds up, and one that is short;
   - a settlement days late still matches its day;
   - a queue item more than a week old is shown in red;
   - a remembered payer reaches the LLM as a reason, and is never matched without it;
   - a failed model call shows the candidates unranked.

**Milestone 2:** for a week, the suggestions and the card slips are compared with what reception
did by hand. We count how often the top suggestion was right, how often card days added up, and what
caused each day that didn't (forgotten payment, wrong method, wrong day, duplicate, other). That
decides whether Phase 3 needs searches for causes other than a forgotten payment.

### Phase 3: recording payments in Principle
Phase 0 showed that create works but cannot set the method or date, and did not test voiding.
This phase starts by testing void on staging, then wiring and safety. The
first production writes are made on a handful of real deposits, with someone checking each one in
Principle.

Build:
1. The write path with its states, and the audit log entries.
2. Remove & redo, and Add missing payment.
3. The fake Principle: add verified routes for invoices and transactions to `tests/fake/`. Update
   `tests/test_fake_covers_catalogue.py`, which currently expects invoices to be unhandled.
4. Tests:
   - an uncertain write goes to `check` and is never retried;
   - Remove & redo only voids payments the page created;
   - adding a missing payment brings the difference to $0.00;
   - e2e: confirming a match creates the transaction on the fake Principle.
5. An integration test on staging: one real create and void round trip.

**Milestone 3:** a week of real deposits is recorded through the page, with no disagreements
against the manual process, before the manual process stops.

### Phase 4: Smartpay's transaction list
Only if Smartpay offers an API or downloadable report, which Phase 2 checks. With the list, the
deposit slip names the missing payment directly.

## Usages left out
- Reconciling outgoing payments.
- A way to edit the batch rules from the page. They live in `Settings` until they change often
  enough to need one.
- The Smartpay transaction list, if Smartpay has no API or report to read it from.
- Correcting a payment's method or date from the page.
- Bulk confirm.

## Application size
There is no line cap. Size is judged by Simplicity First, and `scripts/code_size.py` reports it
in review and CI. This feature is an estimated 450–550 lines; each phase should look for the
smallest version of each part.

## Risks
- **Wrong patient credited.** Mitigations:
  - visible reasons and method labels;
  - per-row OK;
  - a traceable reference on each payment;
  - Remove & redo;
  - the audit log.
- **Bank connection expires unnoticed.** Mitigated by the "Bank data as of" banner.
- **A duplicate payment from a retried write.** Mitigated by never retrying automatically, and
  by the `check` state with lookup by reference.
- **API behaviour isn't verified.** Nothing writes to Principle until Phase 3's staging checks
  record it.
