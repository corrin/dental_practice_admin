# Writing a patient's contact details

## Updating through the API

**What:** `updatePatient` (`PATCH /v1/patients/{patientId}`) takes the whole `PatientCreate`
body. `practiceId`, `name`, `dateOfBirth`, `gender` and `email` are required even when only a
contact field changes. The fields sent replace the stored ones. Contact numbers, address and
tags that are not sent are kept. Only the field changed and `updatedAt` differ afterwards.
**Gotchas:**
- A patient with no date of birth cannot be updated through the API: the PATCH returns 400
  `must have required property 'dateOfBirth'`. Staff fix those in the website.
- `email` is `format: email`, so this application's client refuses an empty one before sending.
  A patient with no email cannot be updated through the API either.
- `contactNumbers` is replaced as a whole list. Send every number, in order, to change one.
- A patient read back carries `status` (`lead`, `active`, `blocked`, `inactive`, `deceased`),
  which `PatientCreate` does not accept. Build the body from named fields; a patient read and
  sent back whole is refused by this application's client before anything is sent.
**Messages:** no SMS or email appears in the patient's `listSMSMessages` or `listEmails`
after changing their numbers or address.
**Verified:** [`scripts/patient_write_probe.py`](../../scripts/patient_write_probe.py) on staging
dummy patients, 2026-10-10, comparing the whole Firestore document, which holds fields the API
does not return.

## A new patient is found by name search only later

**What:** straight after `createPatient`, `searchPatients` by the patient's name does not return
them; `getPatient` by id does. Measured on staging at 2.8 s and 18.5 s; every staging write run
of `scripts/record_principle_wire.py --create-patient` measures it again and keeps it in
staging's `recordings/measurements.json`.
**Gotchas:**
- The client's practice check is a name search, so it waits up to 60 s for a patient that new
  rather than refusing them (ADR 0009).
- It waits the same after `updatedAt`, so a renamed patient is not refused while search still
  holds the old name. The lag after a rename is unmeasured; the recorder's update keeps the name.
- The fake models it only with `SIMULATE_PRINCIPLE_SPEED=1`; otherwise it indexes at once.

## Showing a reminder on the patient profile

[Patient tags](https://help.principle.dental/en/articles/5213318-using-patient-tags) appear as
chips in the general patient profile header. A single tag was visible on opening the profile
and after a reload, without scrolling or entering an appointment. There was no modal or flash.
Visibility with many tags and visibility under other staff permissions are unverified.

Use `listPatientTags` across all pages and reuse the matching name. A new catalogue entry
requires `createPatientTag`. The `tags` array on `getPatient` contains named references.
`updatePatient` takes the IDs as strings along with the required profile fields above. Preserve
other IDs when changing the list. Read back the references and check the visible profile.
Clearing a test patient's only tag with an empty list restored its original empty list.

Verified 2026-12-13 with a staging dummy round trip and a requested production dummy reminder
on build `main.342dcd87d4dd6b9f.js`. The API read-back differed only in tags and update time.
The browser check matched the dummy identity and the exact label in `pr-patient-profile-header`.

The edit form calls the first phone field **Primary Contact Number**. Its **Label** combobox
offers Mobile, Home and Work. Labels are editable, so other values are possible. On a staging
dummy, typing malformed text into **Email** marked it invalid and disabled **Update Patient**
before submission. Closing without saving left the record unchanged. The form cannot be
relied on to save a tag while the email is invalid. Checked with the authenticated browser
session on 2026-12-13.

## Uploading a file to a patient

**What:** `uploadPatientFile` (`POST /v1/patients/{patientId}/files`) is multipart: `file` and
`filename` are required, and `metadata` is an object of string, number or boolean values. The
specification gives `metadata` the content type `application/json`, but Principle also accepts
it as a plain text part holding JSON, and stores the same object. Without it, `metadata` reads
back as `{}`. Numbers stay numbers. Each upload reads back in `listPatientFiles` with its
filename and metadata.
**Gotchas:** a request over 32 MB in total, file and form fields together, is refused by
Principle's hosting before it reaches the API, so the refusal is not one of the documented
errors and is not Principle's JSON error body (specification, 2026-11-11). This limit is
documented, not measured.
**Verified:** staging, 2026-11-11, build `main.fb682a1255949ba4.js`: three uploads to a
`[TEST] Fake` patient (metadata as JSON, as text, and none), each 201, then read back.

## The address the website saves

**What:** the website's verified-address picker saves NZ Post order with the country:
`street, suburb, city postcode, New Zealand`. Its suggestions come from Google Places
Autocomplete, so an address the contact-details clean-up builds from Google's geocoding has
the same form.
**Verified:** production, read only, 2026-10-10. Addresses of that shape appear at about one a
month until September 2026, then 28 in September and 7 in early October, while new addresses
of the Open Dental migration's shape (`street, suburb, city, postcode`) fall away. Saved
through the picker by [`scripts/address_picker_probe.py`](../../scripts/address_picker_probe.py)
on a staging dummy patient, 2026-10-10.
