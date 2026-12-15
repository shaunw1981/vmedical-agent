#!/usr/bin/env python3
"""Import the EMR "Patients List" export into the dashboard's patient records.

Matches each export row to an existing record (by EMR key, then first+last+DOB),
enriches it with the EMR fields (health card, address, providers, appt dates, …),
and creates records for patients we don't have yet. Contact fields (phone, email,
address) are only filled when blank — staff corrections are never overwritten.
EMR reference fields (sex, health card, providers, appt dates, status) are kept
in sync from the export. The EMR key is stored so re-runs match reliably.

Run it on the Mac that holds data/app.db, with the app's venv. It finds the CSV
automatically (this folder, ~/Downloads, ~/Desktop, home):

    cd ~/vmedical-agent
    .venv/bin/python import_patient_list.py                 # preview
    .venv/bin/python import_patient_list.py --apply         # write
    .venv/bin/python import_patient_list.py --file /path/to/Patients-List.csv

Preview-first and idempotent — safe to re-run.
"""
import argparse
import csv
import glob
import os
import sys
from datetime import datetime

import db

DATA_GLOBS = ["*Patients-List*.csv", "*Patients_List*.csv", "*patients*list*.csv"]

# Contact fields filled only when blank (never clobber staff edits).
FILL_BLANK = ("email", "phone", "address", "city", "province", "country",
              "postal_code", "dob", "notes")
# EMR reference fields kept in sync from the export (no staff-edit UI; EMR owns).
ALWAYS_SET = ("sex", "health_card", "health_card_authority", "referring_provider",
              "referring_provider_phone", "family_provider", "family_provider_phone",
              "first_appt", "last_appt", "emr_status", "deceased", "deceased_date")


def _find_file() -> str:
    home = os.path.expanduser("~")
    here = os.path.dirname(os.path.abspath(__file__))
    hits = []
    for d in [".", here, home, os.path.join(home, "Downloads"), os.path.join(home, "Desktop")]:
        for g in DATA_GLOBS:
            hits += glob.glob(os.path.join(d, g))
    seen, uniq = set(), []
    for h in hits:
        rp = os.path.realpath(h)
        if rp not in seen and os.path.isfile(rp):
            seen.add(rp); uniq.append(rp)
    uniq.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return uniq[0] if uniq else ""


def _rows(path: str):
    """Yield dict rows, skipping the report preamble and using the header row."""
    raw = list(csv.reader(open(path, newline="", encoding="utf-8-sig")))
    hdr_i = next((i for i, r in enumerate(raw) if "First Name" in r and "Last Name" in r), None)
    if hdr_i is None:
        raise SystemExit("Couldn't find the header row (no 'First Name'/'Last Name').")
    hdr = raw[hdr_i]
    for r in raw[hdr_i + 1:]:
        if any(c.strip() for c in r):
            yield {hdr[i]: (r[i].strip() if i < len(r) else "") for i in range(len(hdr))}


def _phone(row: dict) -> str:
    ac, num = row.get("Area Code", ""), row.get("Phone", "")
    if ac and num:
        return f"{ac}-{num}"
    return num or ac


def _map(row: dict) -> dict:
    status = row.get("Status", "")
    return {
        "first_name": row.get("First Name", ""), "last_name": row.get("Last Name", ""),
        "dob": row.get("Birthdate", ""), "email": row.get("Email", ""), "phone": _phone(row),
        "sex": row.get("Sex", ""), "health_card": row.get("Ins #", ""),
        "health_card_authority": row.get("Authority", ""),
        "address": row.get("Address", ""), "city": row.get("City", ""),
        "province": row.get("Province", ""), "country": row.get("Country", ""),
        "postal_code": row.get("Postal Code", ""),
        "referring_provider": row.get("Referring Provider", ""),
        "referring_provider_phone": row.get("Referring Provider Phone", ""),
        "family_provider": row.get("Family Provider", ""),
        "family_provider_phone": row.get("Family Provider Phone", ""),
        "first_appt": row.get("First Appt", ""), "last_appt": row.get("Last Appt", ""),
        "emr_status": status,
        "deceased": 1 if (row.get("Deceased", "").lower() == "true") else 0,
        "deceased_date": row.get("Deceased Date", ""),
        "emr_key": row.get("Pseudonymous Key", ""),
        "notes": row.get("Notes", ""),
        "active": 1 if status.lower() == "active" else 0,
    }


def _match(m: dict):
    """(patient_dict | None, how)."""
    p = db.get_patient_by_emr_key(m["emr_key"])
    if p:
        return p, "emr_key"
    p = db.find_patient_by_name_dob(m["first_name"], m["last_name"], m["dob"])
    if p:
        return p, "name+dob"
    # Last resort: an existing same-name record with no DOB on file to conflict.
    p = db.find_patient_by_name(m["first_name"], m["last_name"])
    if p and not (p.get("dob") or "").strip():
        return p, "name"
    return None, ""


def _apply_to(pid: int, cur: dict, m: dict):
    fields = {"emr_key": m["emr_key"], "active": m["active"],
              "emr_synced_at": datetime.now().isoformat(timespec="seconds")}
    for k in ALWAYS_SET:
        fields[k] = m[k]
    for k in FILL_BLANK:
        if not (str(cur.get(k) or "")).strip() and str(m.get(k) or "").strip():
            fields[k] = m[k]
    db.update_patient(pid, **fields)


def main(argv) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default="")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args(argv)

    path = args.file or _find_file()
    if not path or not os.path.isfile(path):
        print("Couldn't find the Patients-List CSV (looked in this folder, ~/Downloads, "
              "~/Desktop, home). Save it there or pass --file <path>.")
        return 1
    print(f"Using file: {path}")
    db.init_db()

    rows = [_map(r) for r in _rows(path)]
    rows = [m for m in rows if m["first_name"] or m["last_name"]]
    print(f"Export rows: {len(rows)}")

    stats = {"emr_key": 0, "name+dob": 0, "name": 0, "create": 0}
    for m in rows:
        p, how = _match(m)
        if p:
            stats[how] += 1
            if args.apply:
                _apply_to(p["id"], p, m)
        else:
            stats["create"] += 1
            if args.apply:
                pid = db.create_patient(first_name=m["first_name"], last_name=m["last_name"],
                                        email=m["email"], phone=m["phone"], dob=m["dob"],
                                        created_by="emr-import")
                _apply_to(pid, {}, m)

    matched = stats["emr_key"] + stats["name+dob"] + stats["name"]
    print(f"\nMatched existing: {matched}  "
          f"(by EMR key {stats['emr_key']}, name+DOB {stats['name+dob']}, name-only {stats['name']})")
    print(f"New to create:    {stats['create']}")
    if not args.apply:
        print("\nPreview only — no changes written. Re-run with --apply to import.")
        return 0
    print(f"\nDone. Updated {matched}, created {stats['create']}. "
          f"Total patient records now: {db.count_patients(include_inactive=True)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
