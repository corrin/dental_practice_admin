# Caller ID from Principle

The practice phone shows a calling patient's name. A daily task copies patients' numbers from
Principle into the Google Contacts of the Workspace account the phone is signed into; Android's own
contact sync puts them on the phone.

## What the phone shows

- One contact per number, named after the patient: `Jane Smith`.
- A number on several patients' records is one contact naming all of them, family name first:
  `Smith: Jane, Tom, Amy`.
- Active patients only. Inactive, blocked, deceased and deleted patients are left out.
- Numbers come in the form `clean_contact_details` stores (`+64` and the national number). A number
  that isn't in that form is skipped and counted in the run's result.

## What the task touches

Only contacts in its own contact group, `Principle patients`. Contacts staff save on the phone, or
in other groups, are never read or changed. Each run makes the group match Principle: it adds new
numbers, renames contacts whose patients changed, and deletes contacts whose numbers left Principle.

## Access to Google

A service account with domain-wide delegation acts as the phone's Workspace account with the scope
`https://www.googleapis.com/auth/contacts`. This grant permits acting for any user in the domain.
The task uses only the configured mailbox. Protect the key accordingly.

1. In the practice's Google Cloud project (inside its Workspace organisation), the People API is
   enabled and the service account has a JSON key.
2. In the Workspace admin console, Security > API controls > Domain-wide delegation lists the
   service account's client ID with that scope. Editing an existing entry keeps its other scopes;
   adding a new entry for the same client ID replaces them.
3. Set `ADMIN_GOOGLE_CONTACTS_USER` to the phone's Workspace email. Run
   `scripts/install_server.ps1` with `-ContactsKey` pointing to the downloaded JSON outside
   the checkout. Upgrades reuse `ADMIN_DATA_ROOT\secrets\google-contacts.json`.
4. Compare the phone's existing entries with the eligible numbers. Save the overlaps in
   the private schedule's `preserve` array as international numbers. Use an empty array
   only if there are no overlaps. Preview with that array and `apply` set to false, review
   the counts, then schedule with the same array and `apply` set to true. Include new
   manual overlaps before the next run. Never put real numbers in the task source.
   A group is an organisational label. Other apps allowed to read the account's contacts
   may also see these names and numbers.

## Checking the result

Compare the managed names and numbers with the handset after Android finishes syncing.
Check that a second preview proposes no changes and that Text check still passes.
The first rollout created 2,742 contacts in 14 batches in 123 seconds. All managed
numbers matched on the handset within two minutes of the last batch.
