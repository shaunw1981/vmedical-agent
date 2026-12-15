#!/usr/bin/env python3
"""Backfill each imported photo's procedure/service category from the archive.

The bulk importer grouped photos by patient and body angle but didn't keep the
procedure/service folder they sat under (Sclero, EVLT & UGF, IPL, ZO, VISIA, …).
This re-walks the original "CLIENT PHOTOS" archive, works out each file's
patient + capture date + pose exactly the way the importer did, and tags the
matching photo with the service folder it came from.

It reuses the importer's own parsing and your reviewed position map, so matches
line up with how the photos were filed. Matching is by patient + date + pose
(no image re-processing), so it doesn't depend on image libraries.

Run it on the Mac that holds the archive + data/app.db, with the app's venv:

    cd ~/vmedical-agent
    .venv/bin/python backfill_photo_procedures.py                 # preview
    .venv/bin/python backfill_photo_procedures.py --apply         # write
    .venv/bin/python backfill_photo_procedures.py --root "/path/to/CLIENT PHOTOS"
    .venv/bin/python backfill_photo_procedures.py --map data/photo-import-map.json

Only fills blanks, so it's safe to re-run. Preview first and check the list of
service categories it found looks right before applying.
"""
import argparse
import collections
import json
import sys
from pathlib import Path

import db
# Reuse the importer's parsing so derivation matches the original import exactly.
import import_photos as imp


def _service_of(path: Path, root: Path) -> str:
    try:
        parts = path.resolve().relative_to(root.resolve()).parts
    except ValueError:
        return ""
    # Layout: <root>/<service>/<letter>/<patient>/<file>. The service is the top
    # folder under root; the patient folder is the file's parent.
    return parts[0] if len(parts) >= 2 else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(imp.DEFAULT_ROOT),
                    help="The CLIENT PHOTOS archive folder (contains the service folders).")
    ap.add_argument("--map", default=str(imp.MAP_FILE),
                    help="The reviewed position-code map used for the import.")
    ap.add_argument("--apply", action="store_true", help="Write changes (default is preview).")
    args = ap.parse_args()

    root = Path(args.root)
    if not root.exists():
        print(f"Archive not found: {root}\nPoint --root at the CLIENT PHOTOS folder.")
        return 1
    mp = Path(args.map)
    if not mp.exists():
        print(f"Position map not found: {mp}\nThis should be the same map used for the import.")
        return 1
    mapping = (json.loads(mp.read_text())).get("map", json.loads(mp.read_text()))
    resolved = imp.resolve_positions(mapping)

    # Rebuild the importer's per-patient/per-file view, keeping full paths.
    by_patient: dict = {}
    for folder, path in imp.walk_archive(root):
        first, last = imp.parse_patient_folder(folder)
        if not last and not first:
            continue
        rec = by_patient.setdefault((last.lower(), first.lower()),
                                    {"first_name": first, "last_name": last, "files": []})
        parsed = imp.parse_photo_file(path.stem)
        if parsed:
            rec["files"].append((parsed[0], parsed[1], path))   # (iso_date, code, path)

    stats = {"files": 0, "tagged": 0, "no_patient": 0, "skipped_code": 0, "no_match": 0}
    by_service = collections.Counter()
    unmatched_patients = set()

    for (lk, fk), rec in by_patient.items():
        patient = db.find_patient_by_name(rec["first_name"], rec["last_name"])
        for iso_date, code, path in rec["files"]:
            stats["files"] += 1
            decision = resolved.get(code, {"kind": "skip"})
            if decision.get("kind") != "position":
                stats["skipped_code"] += 1
                continue
            if not patient:
                stats["no_patient"] += 1
                unmatched_patients.add(f"{rec['first_name']} {rec['last_name']}".strip())
                continue
            service = _service_of(path, root)
            if not service:
                continue
            posname = decision["position"]["name"]
            if args.apply:
                db.ensure_photo_procedure(service)
                n = db.set_photo_procedure_by_date_pos(patient["id"], iso_date, posname, service)
                if n:
                    stats["tagged"] += n
                else:
                    stats["no_match"] += 1
            else:
                by_service[service] += 1

    print(f"Archive: {root}")
    print(f"Photos still missing a procedure (import): {db.count_photos_without_procedure()}")
    print(f"Archive image files considered: {stats['files']}")
    if not args.apply:
        print("\nService categories found in the archive (file counts):")
        for svc, n in by_service.most_common():
            print(f"  {svc:<22} {n:>6}")
        if unmatched_patients:
            print(f"\n{len(unmatched_patients)} archive patient folder(s) had no matching record "
                  f"(their photos can't be tagged); e.g. "
                  + ", ".join(sorted(unmatched_patients)[:5]) + ("…" if len(unmatched_patients) > 5 else ""))
        print("\nPreview only — no changes written. If the categories look right, re-run with --apply.")
        return 0

    print(f"Tagged: {stats['tagged']}   ·   no matching photo row: {stats['no_match']}   ·   "
          f"skipped (code not a position): {stats['skipped_code']}   ·   "
          f"patient not found: {stats['no_patient']}")
    print(f"Photos still missing a procedure now: {db.count_photos_without_procedure()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
