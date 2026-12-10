#!/usr/bin/env python3
"""Find and remove duplicate progress photos.

Some records show the same photo more than once because the same image was
imported from both photo archives (the original import and the later "Client
Photos" import) under different file paths, so the per-file ledger didn't catch
it.

This finds duplicates by *file content* (SHA-256 of the image bytes), scoped to
the same patient AND the same position, so it can only ever collapse a photo
that is genuinely the same shot in the same slot — it never merges two
different angles. For each group of identical photos it keeps the earliest
(lowest id) row and removes the extras.

Run it on the machine that holds data/app.db and the photo store (the clinic
Mac), from the app directory with the app's virtualenv:

    cd ~/vmedical-agent
    .venv/bin/python dedupe_photos.py                 # preview (no changes)
    .venv/bin/python dedupe_photos.py --apply         # remove duplicate rows
    .venv/bin/python dedupe_photos.py --apply --purge-files
                                                      # also delete the now-
                                                      # orphaned image files

By default the duplicate's image files are left on disk (only the database rows
are removed); --purge-files also deletes a removed row's files when no surviving
row still points at them. A CSV of everything removed is written next to the DB
so the change is auditable. Safe to run repeatedly.
"""
import csv
import hashlib
import sys
from datetime import datetime

import db
import photos as photos_svc


def _file_sig(row: dict):
    """A content signature for a photo row: SHA-256 of the first image file we
    can read (standardized crop, else original, else thumbnail). Falls back to
    the stored path string when no file is readable, so exact re-inserts still
    collapse."""
    for key in ("std_path", "orig_path", "thumb_path"):
        rel = row.get(key)
        if not rel:
            continue
        try:
            p = photos_svc.abs_path(rel)
        except Exception:  # noqa: BLE001
            continue
        if p.exists():
            h = hashlib.sha256()
            with open(p, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            return "sha:" + h.hexdigest()
    # No readable file — group by the standardized path string instead.
    return "path:" + (row.get("std_path") or row.get("orig_path") or f"id{row['id']}")


def _patient_ids_with_photos() -> list:
    with db._connect() as conn:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT patient_id FROM patient_photos ORDER BY patient_id")]


def _path_still_referenced(rel: str, surviving_ids: set, all_rows: list) -> bool:
    for r in all_rows:
        if r["id"] in surviving_ids and rel in (r.get("std_path"), r.get("orig_path"),
                                                r.get("thumb_path")):
            return True
    return False


def main(apply: bool, purge_files: bool) -> int:
    patient_ids = _patient_ids_with_photos()
    print(f"Scanning {len(patient_ids)} patient(s) with photos…")

    removals = []        # rows to delete: (patient_id, dup_id, kept_id, position, sig)
    patients_affected = set()

    for pid in patient_ids:
        rows = db.list_patient_photos(pid)
        groups: dict = {}
        for r in rows:
            pos = (r.get("position_name") or "").strip().lower()
            sig = (pos, _file_sig(r))
            groups.setdefault(sig, []).append(r)
        for (pos, sig), members in groups.items():
            if len(members) < 2:
                continue
            members.sort(key=lambda r: r["id"])     # keep the earliest
            keep = members[0]
            for dup in members[1:]:
                removals.append((pid, dup["id"], keep["id"],
                                 dup.get("position_name") or "", sig))
                patients_affected.add(pid)

    print(f"\nDuplicate photos found: {len(removals)}  "
          f"across {len(patients_affected)} patient(s).")
    for pid, dup_id, keep_id, pos, _sig in removals[:30]:
        p = db.get_patient(pid) or {}
        who = ("%s %s" % (p.get("first_name", ""), p.get("last_name", ""))).strip() or f"#{pid}"
        print(f"  patient {pid} ({who}): remove photo {dup_id} (dup of {keep_id}) [{pos or '—'}]")
    if len(removals) > 30:
        print(f"  … and {len(removals) - 30} more")

    if not removals:
        print("No duplicates. Nothing to do.")
        return 0

    if not apply:
        print("\nPreview only — no changes written. Re-run with --apply to remove.")
        return 0

    # Audit log next to the database.
    log_path = db.DB_PATH.parent / ("dedupe-photos-removed-%s.csv" %
                                    datetime.now().strftime("%Y%m%d-%H%M%S"))
    purged_files = 0
    with db._connect() as conn:
        surviving = {r[0] for r in conn.execute("SELECT id FROM patient_photos")} \
            - {dup_id for _p, dup_id, _k, _pos, _s in removals}

    with open(log_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["patient_id", "removed_photo_id", "kept_photo_id", "position",
                    "std_path", "orig_path", "thumb_path", "files_purged"])
        for pid, dup_id, keep_id, pos, _sig in removals:
            row = db.get_patient_photo(dup_id) or {}
            files_purged = ""
            if purge_files:
                for key in ("std_path", "orig_path", "thumb_path"):
                    rel = row.get(key)
                    if not rel:
                        continue
                    # Only delete a file no surviving row still points at.
                    with db._connect() as conn:
                        others = conn.execute(
                            "SELECT 1 FROM patient_photos WHERE id != ? AND "
                            "(std_path = ? OR orig_path = ? OR thumb_path = ?) LIMIT 1",
                            (dup_id, rel, rel, rel)).fetchone()
                    if not others:
                        try:
                            photos_svc.abs_path(rel).unlink(missing_ok=True)
                            purged_files += 1
                            files_purged += (rel + " ")
                        except Exception:  # noqa: BLE001
                            pass
            db.delete_patient_photo(dup_id)
            w.writerow([pid, dup_id, keep_id, pos, row.get("std_path", ""),
                        row.get("orig_path", ""), row.get("thumb_path", ""),
                        files_purged.strip()])

    print(f"\nDone. Removed {len(removals)} duplicate photo row(s)"
          + (f", purged {purged_files} orphaned file(s)" if purge_files else
             " (image files left on disk)") + ".")
    print(f"Audit log: {log_path}")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(main(apply="--apply" in args, purge_files="--purge-files" in args))
