#!/usr/bin/env python3
"""One-time import of the Red Book insurance claims into the dashboard.

Reads a JSON file of claims (produced from the clinic's "Red Book 2026"
spreadsheet) and loads them into the Insurance register, matching each claim to
a patient record by name where possible. Claims that don't match a patient are
still imported — they just aren't linked (the Insurance page shows the name).

Run it on the machine that holds data/app.db (the clinic Mac), from the app
directory with the app's virtualenv. You don't need to move the data file —
the importer finds insurance_claims_2026.json automatically if it's anywhere
obvious (this folder, your Downloads, or your Desktop):

    cd ~/vmedical-agent
    .venv/bin/python import_insurance.py                      # preview
    .venv/bin/python import_insurance.py --apply              # import
    .venv/bin/python import_insurance.py --file /path/to.json --apply

Idempotent: a claim already present (same patient, date, amount, provider and
reference) is skipped, so re-running won't duplicate.
"""
import glob
import json
import os
import re
import sys

DATA_NAME = "insurance_claims_2026.json"

import db


def _find_data_file() -> str:
    """Locate the claims JSON without the user having to move it: check this
    folder, then the usual download/desktop spots, newest match first."""
    home = os.path.expanduser("~")
    here = os.path.dirname(os.path.abspath(__file__))
    search = [".", here, os.path.join(here, "macmini", "seed"),  # bundled with the deploy
              home, os.path.join(home, "Downloads"), os.path.join(home, "Desktop")]
    hits = []
    for d in search:
        hits += glob.glob(os.path.join(d, DATA_NAME))
        hits += glob.glob(os.path.join(d, "insurance_claims*.json"))
        hits += glob.glob(os.path.join(d, "*insurance_claims*2026*.json"))
    # de-dupe, keep newest by mtime
    seen, uniq = set(), []
    for h in hits:
        rp = os.path.realpath(h)
        if rp not in seen and os.path.isfile(rp):
            seen.add(rp); uniq.append(rp)
    uniq.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return uniq[0] if uniq else ""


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
    if not path:
        path = _find_data_file()
    if not path:
        print("Couldn't find the claims file (insurance_claims_2026.json).\n"
              "Save it from the Claude app, then re-run — or pass --file <path>.\n"
              "Looked in: this folder, ~/Downloads, ~/Desktop, and your home folder.")
        return 1
    print(f"Using data file: {path}")
    try:
        payload = json.load(open(path))
    except FileNotFoundError:
        print(f"Can't find {path}. Pass --file <path> with the correct location.")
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
    path = ""
    if "--file" in args:
        path = args[args.index("--file") + 1]
    sys.exit(main(path, apply="--apply" in args))
