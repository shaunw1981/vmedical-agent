# EMR "Patients List" import — plan

**Goal:** pull as much of the EMR patient export as possible into the dashboard's
patient records, adding record fields for data we now have but didn't have a
field for. Analyze → agree the plan → build a preview-first importer.

> Status: **plan for review. Nothing built or changed yet.**
> The export is PHI (birthdates, health-card numbers, addresses) — it stays out
> of the git repo and is read from a file placed on the clinic Mac, like the
> insurance import.

## The source
- `Patients-List.csv` — 2,393 patients, 65 columns (a 2-line report preamble, then
  a header row, then data).
- Match key **first + last + birthdate** is 99.8% unique (4 genuine duplicates,
  already "merged" in the EMR). Each row has a unique **Pseudonymous Key** (EMR id).

## New fields to add to the patient record
Existing columns: first_name, last_name, email, phone, dob, notes, active.
Add (migration):

| New column | From CSV | Notes |
|---|---|---|
| `sex` | Sex | Female/Male/Other/Unknown |
| `health_card` | Ins # | health-card number |
| `health_card_authority` | Authority | issuing jurisdiction (CANNS, CANPEI, …) |
| `address` | Address | street |
| `city` | City | |
| `province` | Province | |
| `country` | Country | |
| `postal_code` | Postal Code | |
| `referring_provider` | Referring Provider | clinically useful (26%) |
| `referring_provider_phone` | Referring Provider Phone | |
| `family_provider` | Family Provider | |
| `family_provider_phone` | Family Provider Phone | |
| `first_appt` | First Appt | date |
| `last_appt` | Last Appt | date |
| `emr_status` | Status | Active/Inactive/Deceased/Archived/Deleted |
| `deceased` | Deceased | 0/1 |
| `deceased_date` | Deceased Date | |
| `emr_key` | Pseudonymous Key | stable EMR id, for reliable re-sync |
| `emr_synced_at` | — | when this record was last synced from the EMR |

Skipped (0% filled or noise): prefix, suffix, pronouns, gender identity,
marital status (99% "Unknown"), and the ~30 immigration/newborn/hospital/
trustee/birth-facility columns.

Transforms:
- phone = `Area Code` + `-` + `Phone` (only when ours is blank, per policy below).
- `active` = 1 when Status is Active, else 0; raw status kept in `emr_status`.
- dates normalised to `YYYY-MM-DD`.

## Matching & write policy
1. Match an existing record first by stored `emr_key`, then by
   **first + last + birthdate**, then (last resort) first + last when the record
   has no DOB. Never merge on a weak match.
2. **Fill-blanks policy (default):** set a field only when the record's field is
   empty; never overwrite a value staff may have corrected. The new EMR-only
   fields (health card, address, providers, appt dates, emr_key, status) are set
   regardless, since we had nowhere to hold them before.
   - Alternative on request: "EMR wins" for contact fields (address/phone/email
     refreshed from the EMR every run).
3. **Unmatched CSV patients** (in the export, not yet in our DB): either
   **create them** (the DB becomes the full EMR roster, so future photos/visits/
   claims can attach) or **skip** (update only what we already have). See decision.
4. Always idempotent and preview-first: a dry run reports matched / would-create /
   conflicts before anything is written; `--apply` writes.

## Display
Surface the new fields on the patient record (an "EMR details" panel: health
card + authority, address, sex, providers, first/last appt, status/deceased).

## Process (once the plan is approved)
1. Add the columns (migration) + importer `import_patient_list.py` (reads the CSV
   from the Mac, matches, previews, `--apply`).
2. You run the **preview** on the Mac and paste the match report (how many match,
   how many would be created, any conflicts). We confirm it looks right.
3. `--apply`. Then the record shows the new details.

## Open decisions (see chat)
- Create the unmatched EMR patients, or update existing records only?
- Fill-blanks only, or let the EMR refresh contact fields (address/phone/email)?
