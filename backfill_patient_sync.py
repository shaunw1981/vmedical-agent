#!/usr/bin/env python3
"""One-time backfill: copy identity/contact answers from already-submitted
health questionnaires onto the patient record columns.

New submissions do this automatically (see the questionnaire submit route).
This walks the questionnaires that were submitted *before* that was added and
fills in any blank record fields (last name, first name, DOB, email, phone)
from the patient's own answers. It never overwrites a value the record
already has.

Run it once, on the machine that holds data/app.db (the clinic Mac), from the
app directory with the app's virtualenv:

    cd ~/vmedical-agent
    .venv/bin/python backfill_patient_sync.py            # preview (no writes)
    .venv/bin/python backfill_patient_sync.py --apply    # actually write

It is safe to run more than once: once a field is filled it is skipped.
"""
import json
import sys

import db
import health_forms


def main(apply: bool) -> int:
    # Newest submission first, so if a patient has more than one the most
    # recent answers win for any field still blank on the record.
    with db._connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, patient_id, form_key, data, submitted_at "
            "FROM patient_questionnaires WHERE status = 'submitted' "
            "ORDER BY id DESC")]

    print(f"Found {len(rows)} submitted questionnaire(s).")
    seen_patient_field = set()     # (patient_id, column) already handled this run
    planned = {}                   # patient_id -> {column: value}
    skipped_present = 0

    for r in rows:
        pid = r["patient_id"]
        try:
            data = json.loads(r["data"] or "{}")
        except (TypeError, ValueError):
            continue
        sync = health_forms.patient_sync_fields(r["form_key"], data)
        if not sync:
            continue
        patient = db.get_patient(pid)
        if not patient:
            continue
        for col, val in sync.items():
            if (pid, col) in seen_patient_field:
                continue                       # a newer submission already set it
            if (patient.get(col) or "").strip():
                skipped_present += 1           # record already has a value
                seen_patient_field.add((pid, col))
                continue
            planned.setdefault(pid, {})[col] = val
            seen_patient_field.add((pid, col))

    total_fields = sum(len(v) for v in planned.values())
    print(f"Patients to update: {len(planned)}  ·  fields to fill: {total_fields}  "
          f"·  fields already on file (left alone): {skipped_present}")
    for pid, fields in list(planned.items())[:40]:
        p = db.get_patient(pid) or {}
        who = ("%s %s" % (p.get("first_name", ""), p.get("last_name", ""))).strip() or f"#{pid}"
        print(f"  patient {pid} ({who}): " +
              ", ".join(f"{c}={v!r}" for c, v in fields.items()))
    if len(planned) > 40:
        print(f"  … and {len(planned) - 40} more")

    if not apply:
        print("\nPreview only — no changes written. Re-run with --apply to write.")
        return 0

    for pid, fields in planned.items():
        db.update_patient(pid, **fields)
    print(f"\nDone. Updated {len(planned)} patient record(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main(apply="--apply" in sys.argv[1:]))
