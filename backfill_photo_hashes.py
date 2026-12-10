#!/usr/bin/env python3
"""Backfill the content hash on photos imported before the hash guard existed.

New photos store a SHA-256 of their standardized image, so the importer can
skip a photo it already has (even from another archive). Photos imported
earlier have no hash. This computes the hash from each photo's existing
standardized file (the same value the importer would produce) and stores it, so
the guard also protects those photos from being re-imported.

Run it on the machine that holds data/app.db and the photo store (the clinic
Mac), from the app directory with the app's virtualenv:

    cd ~/vmedical-agent
    .venv/bin/python backfill_photo_hashes.py            # preview
    .venv/bin/python backfill_photo_hashes.py --apply    # write hashes

Safe to re-run: only rows without a hash are touched.
"""
import hashlib
import sys

import db
import photos as photos_svc


def _hash_std_file(rel: str) -> str:
    if not rel:
        return ""
    try:
        p = photos_svc.abs_path(rel)
    except Exception:  # noqa: BLE001
        return ""
    if not p.exists():
        return ""
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(apply: bool) -> int:
    with db._connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, std_path, content_hash FROM patient_photos "
            "WHERE content_hash IS NULL OR content_hash = ''")]
    print(f"Photos without a content hash: {len(rows)}")

    ready, no_file = 0, 0
    pairs = []
    for r in rows:
        h = _hash_std_file(r.get("std_path"))
        if h:
            pairs.append((r["id"], h))
            ready += 1
        else:
            no_file += 1
    print(f"Can hash now: {ready}   ·   standardized file missing (skipped): {no_file}")

    if not apply:
        print("\nPreview only — no changes written. Re-run with --apply.")
        return 0

    for pid, h in pairs:
        db.set_photo_content_hash(pid, h)
    print(f"\nDone. Set content hash on {len(pairs)} photo(s).")
    return 0


if __name__ == "__main__":
    sys.exit(main(apply="--apply" in sys.argv[1:]))
