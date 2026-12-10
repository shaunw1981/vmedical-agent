#!/usr/bin/env python3
"""One-time import of the Red Book insurance claims into the dashboard.

Reads a JSON file of claims (produced from the clinic's "Red Book 2026"
spreadsheet) and loads them into the Insurance register, matching each claim to
a patient record by name where possible. Claims that don't match a patient are
still imported — they just aren't linked (the Insurance page shows the name).

Run it on the machine that holds data/app.db (the clinic Mac), from the app
directory with the app's virtualenv. Put insurance_claims_2026.json in the same
folder first.

    cd ~/vmedical-agent
    .venv/bin/python import_insurance.py                      # preview
    .venv/bin/python import_insurance.py --apply              # import
    .venv/bin/python import_insurance.py --file other.json --apply

Idempotent: a claim already present (same patient, date, amount, provider and
reference) is skipped, so re-running won't duplicate.
"""
import json
import re
import sys

import db

DEFAULT_FILE = "insurance_claims_2026.json"


def _split_name(full: str):
    """Best-effort first/last from a display name, dropping nicknames in quotes
    and common suffixes."""
    s = re.sub(r'["“”\'].*?["“”\']', " ", full or "")  # drop "Berley" etc.
    s = re.sub(r"\s+", " ", s).strip().strip(",")
    parts = [p for p in s.split(" ") if p and p.lower() not in ("jr", "sr", "ii", "iii", "dr", "dr.")]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], parts[-1]


def _already_there(c: dict) -> bool:
    with db._connect() as conn:
        return conn.execute(
            "SELECT 1 FROM insurance_claims WHERE IFNULL(patient_name,'')=? AND "
            "IFNULL(claim_date,'')=? AND IFNULL(claim_ref,'')=? AND "
            "IFNULL(provider,'')=? AND IFNULL(amount,0)=? LIMIT 1",
            (c.get("patient_name") or "", c.get("claim_date") or "",
             c.get("claim_ref") or "", c.get("provider") or "",
             float(c.get("amount")) if c.get("amount") is not None else 0)).fetchone() is not None


def main(path: str, apply: bool) -> int:
    try:
        payload = json.load(open(path))
    except FileNotFoundError:
        print(f"Can't find {path}. Put the JSON file here or pass --file <path>.")
        return 1
    claims = payload.get("claims", payload if isinstance(payload, list) else [])
    print(f"Claims in file: {len(claims)}")

    to_add, skip_dupe, matched, unmatched = [], 0, 0, 0
    for c in claims:
        if _already_there(c):
            skip_dupe += 1
            continue
        first, last = _split_name(c.get("patient_name", ""))
        p = db.find_patient_by_name(first, last) if (first and last) else None
        c = dict(c, _patient_id=(p["id"] if p else None))
        if p:
            matched += 1
        else:
            unmatched += 1
        to_add.append(c)

    print(f"New to import: {len(to_add)}   ·   already present (skipped): {skip_dupe}")
    print(f"  matched to a patient record: {matched}   ·   unmatched (kept by name): {unmatched}")
    for c in to_add[:15]:
        tag = f"-> patient #{c['_patient_id']}" if c["_patient_id"] else "(no match)"
        print(f"  {c.get('claim_date','—')}  {c.get('provider',''):8} {c.get('patient_name',''):26} "
              f"${c.get('amount') or 0:<8} {c.get('status','')}  {tag}")
    if len(to_add) > 15:
        print(f"  … and {len(to_add) - 15} more")

    if not apply:
        print("\nPreview only — no changes written. Re-run with --apply to import.")
        return 0

    for c in to_add:
        db.add_insurance_claim(
            created_by="import", patient_id=c["_patient_id"],
            patient_name=c.get("patient_name"), provider=c.get("provider"),
            amount=c.get("amount"), claim_date=c.get("claim_date"),
            direct_deposit_date=c.get("direct_deposit_date"), cheque_date=c.get("cheque_date"),
            status=c.get("status") or "Unpaid", submitted=c.get("submitted"),
            claim_ref=c.get("claim_ref"), notes=c.get("notes"), source="import")
    print(f"\nDone. Imported {len(to_add)} claim(s).")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    path = DEFAULT_FILE
    if "--file" in args:
        path = args[args.index("--file") + 1]
    sys.exit(main(path, apply="--apply" in args))
