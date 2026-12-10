#!/usr/bin/env python3
"""Repair progress-photo records whose image files are missing.

Fixes broken-image placeholders on the record. For every photo row it checks
which of the three files (standardized, original, thumbnail) still exist on
disk and then:

  * thumbnail missing, but the standardized or original image is still there
        -> regenerate the thumbnail (the photo is fully recovered)
  * standardized missing, but the original is still there
        -> regenerate the standardized image AND the thumbnail
  * all three files missing
        -> the photo is unrecoverable; remove the empty row so it stops showing
           as a broken tile

Rows whose files are all present are left untouched.

Run it on the machine that holds data/app.db and the photo store (the clinic
Mac), from the app directory with the app's virtualenv:

    cd ~/vmedical-agent
    .venv/bin/python repair_photos.py                 # preview (no changes)
    .venv/bin/python repair_photos.py --apply         # regenerate / remove

A CSV of everything changed is written next to the database. Safe to re-run.
"""
import csv
import sys
from datetime import datetime

import db
import photos as photos_svc


def _exists(rel: str) -> bool:
    if not rel:
        return False
    try:
        return photos_svc.abs_path(rel).exists()
    except Exception:  # noqa: BLE001
        return False


def _aspect_for(position_name: str):
    for p in db.list_photo_positions(active_only=False):
        if (p.get("name") or "") == (position_name or ""):
            return int(p.get("aspect_w") or 3), int(p.get("aspect_h") or 4)
    return 3, 4


def main(apply: bool) -> int:
    with db._connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM patient_photos ORDER BY patient_id, id")]
    print(f"Checking {len(rows)} photo row(s)…")

    plans = []   # (action, row, detail)
    for r in rows:
        has_std = _exists(r.get("std_path"))
        has_orig = _exists(r.get("orig_path"))
        has_thumb = _exists(r.get("thumb_path"))
        if has_thumb and has_std:
            continue                                   # healthy
        if not (has_std or has_orig or has_thumb):
            plans.append(("remove", r, "all files missing"))
        elif not has_std and has_orig:
            plans.append(("rebuild_std_thumb", r, "std missing, rebuild from original"))
        elif has_std and not has_thumb:
            plans.append(("rebuild_thumb", r, "thumb missing, rebuild from std"))
        elif has_thumb and not has_std and not has_orig:
            # Only the thumbnail survives — can't rebuild the full image, but the
            # tile still shows, so keep it. Nothing to do.
            continue

    rebuilds = [p for p in plans if p[0] != "remove"]
    removes = [p for p in plans if p[0] == "remove"]
    print(f"\nTo regenerate: {len(rebuilds)}   ·   to remove (no files left): {len(removes)}")
    for action, r, detail in plans[:30]:
        p = db.get_patient(r["patient_id"]) or {}
        who = ("%s %s" % (p.get("first_name", ""), p.get("last_name", ""))).strip() or f"#{r['patient_id']}"
        print(f"  photo {r['id']} (patient {r['patient_id']} {who}) [{r.get('position_name') or '—'}]: {action} — {detail}")
    if len(plans) > 30:
        print(f"  … and {len(plans) - 30} more")

    if not plans:
        print("Nothing to repair.")
        return 0
    if not apply:
        print("\nPreview only — no changes written. Re-run with --apply.")
        return 0

    log_path = db.DB_PATH.parent / ("repair-photos-%s.csv" %
                                    datetime.now().strftime("%Y%m%d-%H%M%S"))
    done = {"rebuild_thumb": 0, "rebuild_std_thumb": 0, "remove": 0, "failed": 0}
    with open(log_path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["photo_id", "patient_id", "position", "action", "result"])
        for action, r, _detail in plans:
            aw, ah = _aspect_for(r.get("position_name") or "")
            result = ""
            if action == "rebuild_thumb":
                ok = photos_svc.rebuild_thumb(r["std_path"], r["thumb_path"], aw, ah)
                result = "thumb rebuilt" if ok else "rebuild failed"
                done["rebuild_thumb" if ok else "failed"] += 1
            elif action == "rebuild_std_thumb":
                # Recreate the standardized image from the original, then the thumb.
                try:
                    from PIL import Image, ImageOps
                    src = photos_svc.abs_path(r["orig_path"])
                    img = ImageOps.exif_transpose(Image.open(src))
                    std = photos_svc._cover_crop(img.convert("RGB"), aw, ah)
                    std.thumbnail((photos_svc._STD_LONG_EDGE, photos_svc._STD_LONG_EDGE), Image.LANCZOS)
                    photos_svc.abs_path(r["std_path"]).parent.mkdir(parents=True, exist_ok=True)
                    std.save(photos_svc.abs_path(r["std_path"]), "JPEG", quality=90)
                    photos_svc.rebuild_thumb(r["std_path"], r["thumb_path"], aw, ah)
                    result = "std + thumb rebuilt"
                    done["rebuild_std_thumb"] += 1
                except Exception as e:  # noqa: BLE001
                    result = "rebuild failed: %s" % e
                    done["failed"] += 1
            elif action == "remove":
                db.delete_patient_photo(r["id"])
                result = "row removed"
                done["remove"] += 1
            w.writerow([r["id"], r["patient_id"], r.get("position_name") or "", action, result])

    print(f"\nDone. Thumbs rebuilt: {done['rebuild_thumb']}  ·  std+thumb rebuilt: "
          f"{done['rebuild_std_thumb']}  ·  dead rows removed: {done['remove']}"
          + (f"  ·  failures: {done['failed']}" if done["failed"] else ""))
    print(f"Audit log: {log_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(apply="--apply" in sys.argv[1:]))
