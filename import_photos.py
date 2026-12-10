#!/usr/bin/env python3
"""
import_photos.py — review-first bulk importer for the clinic's existing photo
archive (the "CLIENT PHOTOS" folder copied onto this Mac).

It reads the archive's folder/file naming, turns each client folder into a
local patient record, and files every dated photo onto that patient through the
SAME pipeline the dashboard uses (EXIF-rotate → crop to the position's ratio →
thumbnail → framing score). Face shots become the patient's profile headshot.
EVERYTHING stays on this Mac; nothing is uploaded anywhere.

Expected archive layout (depth above the client folder doesn't matter):
    CLIENT PHOTOS / <service> / <letter> / <"Last, First <codes>"> / <files>
    file names:  "YYYY MM DD POSITION.jpg"   e.g.  "2023 03 10 A.jpg"

TWO STEPS — nothing is written until you run --commit:

  1) Scan (default). Discovers every position code with counts, every patient,
     and anything that doesn't parse. Writes an editable map template.
         python3 import_photos.py --scan

  2) Commit. Uses the (reviewed) map to create patients + import photos.
     Re-runnable: already-imported files are skipped (ledger), so you can do it
     in batches or resume after a stop.
         python3 import_photos.py --commit --map data/photo-import-map.json

Handy flags:  --only "Aalders"  (one patient, for a test)   --limit 5
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# Run from this script's own directory so the app's relative paths (DB_PATH,
# .env, data/) resolve to exactly what the live dashboard uses.
os.chdir(Path(__file__).resolve().parent)

import config          # noqa: E402  (after chdir so .env loads from here)
import db              # noqa: E402
import photos as photos_svc  # noqa: E402

IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
OTHER_IMAGE_EXTS = {".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif", ".webp"}

DEFAULT_ROOT = Path.home() / "Documents" / "CLIENT PHOTOS"
SCAN_FILE = Path("data/photo-import-scan.json")
MAP_FILE = Path("data/photo-import-map.json")
LEDGER_FILE = Path("data/photo-import-ledger.txt")

# Best-guess starting map (confirmed legs legend). Everything else → REVIEW.
# Base leg positions (confirmed legend). The normalizer rolls every messy
# filename variant back to one of these base letters; E/F/G/H… stay as-is and
# wait for the clinic's face/hand/neckline legend.
BASE_TO_SLUG = {
    "A": "legs-front",
    "B": "left-leg-side",
    "C": "right-leg-side",
    "D": "legs-back",
}

# Service / vein / housekeeping tokens that get appended to a position letter in
# filenames. Longest-first so "RGSVBAA" is stripped before "RGSV"/"BAA".
_CODE_SUFFIXES = (
    # vein / service codes
    "RGSVBAA", "DRGSVBAA", "BEVLT", "RGSV", "LGSV", "BGSV", "GSV", "EVLT", "UGF", "BAA",
    # treatment / stage / sequence tags on a leg position (A/B/C/D are legs
    # tagged by treatment, confirmed by the clinic): APOST→A, ARF→A, A2ND→A …
    "IMMEDIATELYPOST", "IMMEDIATELYAFTER", "IMMEDAFTER", "IMMEDIATELY",
    "SRRFPRIOR", "SRRFPOST", "POSTRF", "RFPRIOR", "RFPOST", "SRRF",
    "IPLSPOT", "IPL", "SPOT", "RF", "SR",
    "PRIOR", "POST", "BEFORE", "AFTER", "PRE", "FINAL", "2ND", "3RD", "4TH",
    # file artifacts
    "EDITED", "COPY", "JPEG", "JPG", "PNG")

_CODE_RE = re.compile(r"^[A-Z0-9&]{2,6}$")        # trailing name-codes like LGSV, EVLT, UGF
# Date, then an OPTIONAL separator, then the position token. Optional separator
# recovers names like "2023 03 10A.jpg" (position stuck to the day).
_FILE_RE = re.compile(r"^(\d{4})[ ._-]?(\d{1,2})[ ._-]?(\d{1,2})[ ._-]*(.+)$")


def normalize_code(raw: str) -> str | None:
    """Reduce a raw filename position token to its base position letter.

    'A2' -> 'A', 'DRGSV' -> 'D', 'PHOTOD' -> 'D', 'C(2)' -> 'C', 'CEDITED' -> 'C',
    'E3' -> 'E'. Returns None for things that aren't a single position letter
    (e.g. 'JAMIEROGERS', 'B&C', 'DEMOGRAPHICPIC') so they surface for review.
    """
    s = re.sub(r"[^A-Z0-9]", "", (raw or "").upper())
    if s.startswith("PHOTO"):
        s = s[5:]
    changed = True
    while changed:
        changed = False
        for suf in _CODE_SUFFIXES:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[: -len(suf)]
                changed = True
        s2 = re.sub(r"\d+$", "", s)        # trailing sequence index (A2, D5…)
        if s2 != s:
            s, changed = s2, True
    return s if (len(s) == 1 and s.isalpha()) else None


# Anatomy keyword in a code → a named classify-later slot (rename/merge later
# from Photos → Positions). Checked longest/most-specific first.
_ANATOMY_SLOTS = [
    ("SKINTAG", "pose-skin",  "Pose Skin"),
    ("HAND",    "pose-hands", "Pose Hands"),
    ("HALFFACE", "pose-face", "Pose Face"),
    ("FACE",    "pose-face",  "Pose Face"),
    ("CHEEK",   "pose-face",  "Pose Face"),
    ("NOSE",    "pose-face",  "Pose Face"),
    ("NECK",    "pose-neck",  "Pose Neck"),
    ("CHEST",   "pose-chest", "Pose Chest"),
    ("SHOULDER", "pose-chest", "Pose Chest"),
    ("BACK",    "pose-back",  "Pose Back"),
    ("TORSO",   "pose-back",  "Pose Back"),
    ("SKIN",    "pose-skin",  "Pose Skin"),
]


def anatomy_slot(raw: str) -> tuple[str, str] | None:
    """If a code names a body area (ANECK, LHAND, HALFFACE, BACKE…), return its
    (slug, display) classify-later slot; else None."""
    s = re.sub(r"[^A-Z0-9]", "", (raw or "").upper())
    for kw, slug, name in _ANATOMY_SLOTS:
        if kw in s:
            return slug, name
    return None


def proposed_target(raw: str) -> str:
    """What the map template pre-fills for a raw code."""
    base = normalize_code(raw)
    if base in BASE_TO_SLUG:
        return BASE_TO_SLUG[base]
    return "REVIEW"


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #
# Service / treatment / anatomy / stage words that get written into a patient
# folder name (e.g. "Baker, Mary Sclero", "Avery, Lee Anne RF FAce",
# "Babcooke, Kathy LGSV Foan"). They describe the photos, not the person, so we
# strip them (case-insensitive) wherever they appear in the name.
_NAME_NOISE = {
    # treatments / services
    "sclero", "sclerotherapy", "ugf", "evlt", "gsv", "lgsv", "rgsv", "bgsv", "dgsv",
    "ds", "ua", "rf", "refirme", "ipl", "zo", "visia", "lamprobe", "lv",
    "foam", "foan", "laser", "vein", "veins", "vasc", "vascular", "tx", "treatment",
    "treatments", "consult", "consultation",
    # anatomy
    "face", "faces", "neck", "neckline", "hand", "hands", "leg", "legs", "feet",
    "foot", "chest", "back", "shoulder", "shoulders", "torso", "nose", "cheek",
    "arm", "arms", "skin", "skintag", "skintags", "spot", "spots", "swollen",
    # clinical descriptors
    "graft", "biopsy", "lesion", "lesions", "scar", "scars", "wart", "warts",
    "cyst", "cysts", "rash", "burn", "burns", "ulcer", "ulcers", "keloid",
    "excision", "removal", "mole", "moles", "tag", "tags", "bruise", "redness",
    "pigment", "pigmentation", "hyperpigmentation", "hypopigmentation",
    # stages / misc
    "before", "after", "post", "prior", "pre", "immediately", "half",
    "demo", "demographic", "test", "original", "photo", "photos",
}


def _is_noise_token(tok: str) -> bool:
    """True for service/treatment/anatomy/stage words and bare sequence/age
    markers (2, 10, 6m, 2w) that aren't part of a person's name."""
    t = re.sub(r"[^a-z0-9]", "", tok.lower())
    if not t:
        return True
    if t in _NAME_NOISE:
        return True
    if re.fullmatch(r"\d+[mwdy]?", t):      # "2", "10", "6m", "2w", "1y"
        return True
    return False


def parse_patient_folder(name: str) -> tuple[str, str]:
    """'Aalders, Randall LGSV EVLT' -> ('Randall', 'Aalders');
    'Baker, Mary Sclero' -> ('Mary', 'Baker');
    'Avery, Lee Anne RF FAce' -> ('Lee Anne', 'Avery').
    Returns (first_name, last_name); last is '' if there's no comma."""
    name = (name or "").strip()
    if "," in name:
        last, rest = name.split(",", 1)
    else:
        last, rest = name, ""
    last = last.strip()
    tokens = rest.strip().split()
    # Remove service/treatment/anatomy/stage noise wherever it appears, then drop
    # any remaining trailing ALL-CAPS codes (unlisted position/treatment tokens).
    tokens = [t for t in tokens if not _is_noise_token(t)]
    while tokens and _CODE_RE.match(tokens[-1]):
        tokens.pop()
    first = " ".join(tokens).strip()
    return first, last


def parse_photo_file(stem: str) -> tuple[str, str] | None:
    """'2023 03 10 A' -> ('2023-03-10', 'A'). Returns (iso_date, CODE) or None."""
    m = _FILE_RE.match(stem.strip())
    if not m:
        return None
    y, mo, d, rest = m.groups()
    try:
        dt = datetime(int(y), int(mo), int(d))
    except ValueError:
        return None
    code = re.sub(r"\s+", "", rest).upper()
    if not code:
        return None
    return dt.strftime("%Y-%m-%d"), code      # always zero-padded


def is_image(p: Path) -> bool:
    return (p.suffix.lower() in IMAGE_EXTS
            and not p.name.startswith(".")        # skip .DS_Store, ._resource forks
            and p.is_file())


def walk_archive(root: Path):
    """Yield (patient_folder_name, file_path) for every image under root.
    The patient folder is the image's immediate parent."""
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            p = Path(dirpath) / fn
            if is_image(p):
                yield Path(dirpath).name, p


# --------------------------------------------------------------------------- #
# Scan
# --------------------------------------------------------------------------- #
def scan(root: Path) -> dict:
    code_counts: dict[str, int] = defaultdict(int)
    patients: dict[tuple[str, str], dict] = {}
    unparsed_files: list[str] = []
    unsupported: list[str] = []
    bad_folders: list[str] = []

    # Note unsupported image types (e.g. HEIC) so nothing is silently dropped.
    for dirpath, _d, filenames in os.walk(root):
        for fn in filenames:
            if fn.startswith("."):
                continue
            if Path(fn).suffix.lower() in OTHER_IMAGE_EXTS:
                unsupported.append(str(Path(dirpath) / fn))

    for folder, path in walk_archive(root):
        first, last = parse_patient_folder(folder)
        if not last and not first:
            bad_folders.append(folder)
            continue
        key = (last.lower(), first.lower())
        rec = patients.setdefault(key, {
            "first_name": first, "last_name": last,
            "folders": set(), "photo_count": 0, "codes": defaultdict(int),
        })
        rec["folders"].add(folder)
        parsed = parse_photo_file(path.stem)
        if not parsed:
            # An image in a patient folder with no parseable date — almost always
            # a headshot named by the person (e.g. "Douglas.jpg"). We know whose
            # it is from the folder, so it's recoverable, not lost.
            unparsed_files.append(str(path))
            rec["undated"] = rec.get("undated", 0) + 1
            continue
        _date, code = parsed
        rec["photo_count"] += 1
        rec["codes"][code] += 1
        code_counts[code] += 1

    # Which parsed patients already exist locally (match) vs would be created.
    existing = 0
    for (last_l, first_l), rec in patients.items():
        match = db.find_patient_by_name(rec["first_name"], rec["last_name"])
        rec["match_id"] = match["id"] if match else None
        if match:
            existing += 1

    manifest = {
        "scanned_at": datetime.now().isoformat(timespec="seconds"),
        "root": str(root),
        "totals": {
            "patients": len(patients),
            "patients_matching_existing": existing,
            "patients_new": len(patients) - existing,
            "photos_parsed": sum(r["photo_count"] for r in patients.values()),
            "codes": dict(sorted(code_counts.items(), key=lambda kv: -kv[1])),
            "undated_images": len(unparsed_files),
            "patients_with_undated": sum(1 for r in patients.values() if r.get("undated")),
            "unsupported_files": len(unsupported),
            "unreadable_folders": len(bad_folders),
        },
        "patients": [
            {
                "first_name": r["first_name"], "last_name": r["last_name"],
                "photo_count": r["photo_count"],
                "undated": r.get("undated", 0),
                "codes": dict(r["codes"]),
                "folders": sorted(r["folders"]),
                "matches_patient_id": r["match_id"],
            }
            for r in sorted(patients.values(),
                            key=lambda r: (r["last_name"].lower(), r["first_name"].lower()))
        ],
        "unparsed_files_sample": unparsed_files[:40],
        "unsupported_files_sample": unsupported[:40],
        "unreadable_folders_sample": bad_folders[:40],
    }
    return manifest


def write_map_template(code_counts: dict[str, int]) -> None:
    # Auto-fill every raw code via the normalizer; A/B/C/D variants resolve to a
    # slug, everything else is left "REVIEW". Kept keyed by RAW code so the map
    # is fully auditable — you can see exactly what each on-disk token becomes.
    mapping = {}
    for code in sorted(code_counts, key=lambda c: -code_counts[c]):
        mapping[code] = proposed_target(code)
    # Undated images in a patient folder (named by the person) → headshot.
    mapping["__undated__"] = "headshot"
    doc = {
        "_help": {
            "each key": "a position code found in your filenames (raw, as on disk)",
            "set each value to": [
                "a position slug (e.g. legs-front, left-leg-side, right-leg-side, legs-back)",
                "'headshot'  → use the most recent such photo as the patient's profile photo",
                "'skip'      → ignore this code",
            ],
            "already filled": "A/B/C/D and all their variants (A2, DRGSV, PHOTOA…) are set for you.",
            "you decide": "only the ones still marked REVIEW (new position letters + oddities).",
            "__undated__": "special: undated images named by the person (headshots). "
                           "'headshot' sets the best one as the profile photo.",
            "REVIEW means": "no decision yet — commit SKIPS these (loudly) so you can run now "
                            "and re-run later once labelled; nothing is lost.",
            "existing slugs": [p["slug"] for p in db.list_photo_positions(active_only=False)],
            "note": "Any slug you invent (e.g. 'face', 'left-hand') is created automatically on commit.",
        },
        "map": mapping,
        "counts": dict(sorted(code_counts.items(), key=lambda kv: -kv[1])),
    }
    MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
    MAP_FILE.write_text(json.dumps(doc, indent=2))


# --------------------------------------------------------------------------- #
# Commit
# --------------------------------------------------------------------------- #
def load_ledger() -> set[str]:
    if LEDGER_FILE.exists():
        return {ln.strip() for ln in LEDGER_FILE.read_text().splitlines() if ln.strip()}
    return set()


def append_ledger(fh, rel: str) -> None:
    fh.write(rel + "\n")
    fh.flush()


def slug_to_name(slug: str) -> str:
    return slug.replace("-", " ").title()


def _safe_mtime(p) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _choose_undated(paths: list, first: str, last: str):
    """Pick the best headshot among a patient's undated images: prefer a file
    whose name contains the patient's first or last name; otherwise the most
    recently modified (their most current look)."""
    first_l, last_l = (first or "").lower(), (last or "").lower()

    def score(p) -> tuple:
        stem = p.stem.lower()
        named = (first_l and first_l in stem) or (last_l and last_l in stem)
        try:
            mtime = p.stat().st_mtime
        except OSError:
            mtime = 0.0
        return (1 if named else 0, mtime)

    return max(paths, key=score)


def resolve_positions(mapping: dict[str, str]) -> dict[str, dict]:
    """code -> {'kind':'position','position':<row>} | {'kind':'headshot'} | {'kind':'skip'}."""
    by_slug = {p["slug"]: p for p in db.list_photo_positions(active_only=False)}
    out: dict[str, dict] = {}
    sort_base = max([p.get("sort_order", 0) for p in by_slug.values()] + [0])
    for code, target in mapping.items():
        t = (target or "").strip().lower()
        if t in ("skip", "", "review", "ignore"):
            out[code] = {"kind": "skip"}
        elif t == "headshot":
            out[code] = {"kind": "headshot"}
        else:
            row = by_slug.get(t)
            if not row:
                sort_base += 10
                pid = db.create_photo_position(slug_to_name(t), t, body_area="other",
                                               sort_order=sort_base)
                row = db.get_photo_position(pid)
                by_slug[t] = row
                print(f"  + created photo position '{t}' (id {pid})")
            out[code] = {"kind": "position", "position": row}
    return out


def classify_later_fill(mapping: dict[str, str], code_counts: dict[str, int]) -> dict:
    """Route every still-undecided code to the best home so the photos import now
    and can be relabelled later from Photos → Positions:
      • a body-area code (ANECK, LHAND, HALFFACE…) → a named 'Pose <Area>' slot;
      • a leg code with a treatment/stage tag (APOST, ARF, A2ND…) → its A–D leg;
      • a bare non-leg letter (E, F, …) → a neutral 'Pose <Letter>' slot.
    Truly odd tokens (named people, bare numbers, junk) are left to skip.
    Returns {'legs':set, 'poses':set, 'areas':set} for logging."""
    out = {"legs": set(), "poses": set(), "areas": set()}
    for code in code_counts:
        cur = (mapping.get(code) or "").strip().lower()
        if cur not in ("", "review"):
            continue
        area = anatomy_slot(code)
        if area:
            mapping[code] = area[0]
            out["areas"].add(area[1])
            continue
        base = normalize_code(code)
        if base in BASE_TO_SLUG:
            mapping[code] = BASE_TO_SLUG[base]
            out["legs"].add(base)
        elif base and len(base) == 1 and base.isalpha():
            mapping[code] = f"pose-{base.lower()}"
            out["poses"].add(base)
    return out


def commit(root: Path, mapping: dict[str, str], only: str, limit: int, created_by: str,
           classify_later: bool = False) -> None:
    manifest = scan(root)
    code_counts = manifest["totals"]["codes"]

    if classify_later:
        routed = classify_later_fill(mapping, code_counts)
        if any(routed.values()):
            print("CLASSIFY-LATER routing (rename/merge later under Photos → Positions):")
            if routed["legs"]:
                print("       legs (treatment-tagged) folded into A/B/C/D: "
                      + ", ".join(sorted(routed["legs"])))
            if routed["areas"]:
                print("       body-area slots: " + ", ".join(sorted(routed["areas"])))
            if routed["poses"]:
                print("       neutral letter slots: "
                      + ", ".join(f"Pose {l}" for l in sorted(routed["poses"])))
            print()

    # Codes with no decision yet (REVIEW / blank / absent) are SKIPPED — loudly —
    # not fatal. The import is idempotent, so you can label them later and re-run
    # to add just those. Nothing is lost.
    undecided = [c for c in code_counts if c not in mapping or
                 (mapping[c] or "").strip().lower() in ("", "review")]
    if undecided:
        print("NOTE — these codes have no decision yet and will be SKIPPED this run")
        print("       (set them in the map and re-run to add them; nothing is lost):")
        for c in sorted(undecided, key=lambda c: -code_counts[c]):
            print(f"       {c:<8} {code_counts[c]:>5} files")
        print()

    resolved = resolve_positions(mapping)   # includes the "__undated__" decision
    ledger = load_ledger()

    # Re-group archive files by parsed patient, keeping full paths.
    by_patient: dict[tuple[str, str], dict] = {}
    for folder, path in walk_archive(root):
        first, last = parse_patient_folder(folder)
        if not last and not first:
            continue
        key = (last.lower(), first.lower())
        rec = by_patient.setdefault(key, {"first_name": first, "last_name": last,
                                          "files": [], "undated": []})
        parsed = parse_photo_file(path.stem)
        if parsed:
            rec["files"].append((parsed[0], parsed[1], path))   # (iso_date, code, path)
        else:
            rec["undated"].append(path)                         # headshot candidate

    keys = sorted(by_patient, key=lambda k: (k[0], k[1]))
    if only:
        o = only.lower()
        keys = [k for k in keys if o in (by_patient[k]["last_name"] + " "
                                         + by_patient[k]["first_name"]).lower()]
    if limit:
        keys = keys[:limit]

    stats = {"patients_created": 0, "patients_matched": 0, "photos": 0,
             "headshots": 0, "skipped_existing": 0, "skipped_duplicate": 0, "errors": 0}

    LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER_FILE.open("a") as led:
        for key in keys:
            rec = by_patient[key]
            match = db.find_patient_by_name(rec["first_name"], rec["last_name"])
            if match:
                patient = match
                stats["patients_matched"] += 1
            else:
                pid = db.create_patient(first_name=rec["first_name"], last_name=rec["last_name"],
                                        created_by=created_by)
                patient = db.get_patient(pid)
                stats["patients_created"] += 1
            label = f"{rec['first_name']} {rec['last_name']}".strip()
            extra = f" + {len(rec['undated'])} undated" if rec["undated"] else ""
            print(f"• {label}  ({len(rec['files'])} dated{extra})")

            # Group this patient's files by code.
            by_code: dict[str, list] = defaultdict(list)
            for iso_date, code, path in rec["files"]:
                by_code[code].append((iso_date, path))

            for code, items in by_code.items():
                decision = resolved.get(code, {"kind": "skip"})
                items.sort(key=lambda t: t[0])          # chronological (oldest first)

                if decision["kind"] == "skip":
                    continue

                if decision["kind"] == "headshot":
                    iso_date, path = items[-1]           # most recent face shot
                    rel = str(path)
                    if rel in ledger:
                        stats["skipped_existing"] += 1
                        continue
                    try:
                        saved = photos_svc.store_headshot(patient, path.read_bytes())
                        db.set_patient_headshot(patient["id"], saved["headshot_path"],
                                                saved["thumb_path"])
                        append_ledger(led, rel)
                        stats["headshots"] += 1
                    except Exception as exc:  # noqa: BLE001
                        print(f"    ! headshot failed ({path.name}): {exc}")
                        stats["errors"] += 1
                    continue

                # A clinical position: import the whole series chronologically.
                position = decision["position"]
                prev = db.latest_patient_photo(patient["id"], position["id"])
                prev_std = prev["std_path"] if prev else None
                for iso_date, path in items:
                    rel = str(path)
                    if rel in ledger:
                        stats["skipped_existing"] += 1
                        continue
                    try:
                        data = path.read_bytes()
                        chash = photos_svc.std_hash(data, position)
                        # Same image already on this patient (e.g. from the other
                        # archive, under a different path) — skip, don't duplicate.
                        if db.photo_hash_exists(patient["id"], chash):
                            append_ledger(led, rel)
                            stats["skipped_duplicate"] += 1
                            continue
                        taken = datetime.strptime(iso_date, "%Y-%m-%d")
                        meta = photos_svc.store(patient, position, data,
                                                taken_by=created_by, prev_std_rel=prev_std,
                                                taken_at=taken)
                        db.add_patient_photo(
                            patient["id"], position["id"], position["name"],
                            meta["orig_path"], meta["std_path"], meta["thumb_path"],
                            meta["width"], meta["height"], meta["framing_score"],
                            meta["framing_note"], created_by,
                            created_at=f"{iso_date}T00:00:00", source="import",
                            content_hash=chash)
                        prev_std = meta["std_path"]
                        append_ledger(led, rel)
                        stats["photos"] += 1
                    except Exception as exc:  # noqa: BLE001
                        print(f"    ! photo failed ({path.name}): {exc}")
                        stats["errors"] += 1

            # Undated images (named by the person) → profile headshot, or a
            # position if the map says so; '__undated__' decides.
            und = resolved.get("__undated__", {"kind": "skip"})
            if rec["undated"] and und["kind"] == "headshot":
                cand = _choose_undated(rec["undated"], rec["first_name"], rec["last_name"])
                rel = str(cand)
                if rel in ledger:
                    stats["skipped_existing"] += 1
                else:
                    try:
                        saved = photos_svc.store_headshot(patient, cand.read_bytes())
                        db.set_patient_headshot(patient["id"], saved["headshot_path"],
                                                saved["thumb_path"])
                        append_ledger(led, rel)
                        stats["headshots"] += 1
                    except Exception as exc:  # noqa: BLE001
                        print(f"    ! headshot failed ({cand.name}): {exc}")
                        stats["errors"] += 1
            elif rec["undated"] and und["kind"] == "position":
                position = und["position"]
                for p in sorted(rec["undated"], key=lambda x: _safe_mtime(x)):
                    rel = str(p)
                    if rel in ledger:
                        stats["skipped_existing"] += 1
                        continue
                    try:
                        data = p.read_bytes()
                        chash = photos_svc.std_hash(data, position)
                        if db.photo_hash_exists(patient["id"], chash):
                            append_ledger(led, rel)
                            stats["skipped_duplicate"] += 1
                            continue
                        when = datetime.fromtimestamp(_safe_mtime(p))
                        meta = photos_svc.store(patient, position, data,
                                                taken_by=created_by, taken_at=when)
                        db.add_patient_photo(
                            patient["id"], position["id"], position["name"],
                            meta["orig_path"], meta["std_path"], meta["thumb_path"],
                            meta["width"], meta["height"], meta["framing_score"],
                            meta["framing_note"], created_by,
                            created_at=when.isoformat(timespec="seconds"), source="import",
                            content_hash=chash)
                        append_ledger(led, rel)
                        stats["photos"] += 1
                    except Exception as exc:  # noqa: BLE001
                        print(f"    ! photo failed ({p.name}): {exc}")
                        stats["errors"] += 1

    print("\n=== Import complete ===")
    for k, v in stats.items():
        print(f"  {k.replace('_',' ')}: {v}")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def human_scan_summary(m: dict) -> None:
    t = m["totals"]
    print(f"\nArchive: {m['root']}")
    print(f"  Patients found:        {t['patients']}  "
          f"({t['patients_matching_existing']} match existing, {t['patients_new']} new)")
    print(f"  Dated photos parsed:   {t['photos_parsed']}")
    print(f"  Undated images:        {t['undated_images']} "
          f"(in {t['patients_with_undated']} patient folders → headshots)")
    print(f"  Unsupported (e.g HEIC):{t['unsupported_files']} files")
    print(f"  Unreadable folders:    {t['unreadable_folders']}")

    # Roll the raw codes up to base positions so the picture is readable.
    rollup: dict[str, int] = {}
    variants: dict[str, set] = {}
    review: dict[str, int] = {}
    for code, n in t["codes"].items():
        base = normalize_code(code)
        if base in BASE_TO_SLUG:
            rollup[base] = rollup.get(base, 0) + n
            variants.setdefault(base, set()).add(code)
        elif base:                       # a clean single letter, but no label yet
            review[base] = review.get(base, 0) + n
        else:                            # not a position letter at all
            review.setdefault("(odd)", 0)
            review["(odd)"] += n
    print("\n  Rolled up by position (variants merged):")
    for base in sorted(rollup):
        vs = ", ".join(sorted(variants[base]))
        print(f"      {base} → {BASE_TO_SLUG[base]:<16} {rollup[base]:>6}   [{vs}]")
    if review:
        print("\n  NEEDS A DECISION (new position letters + oddities) — set these in the map:")
        for code in sorted(review, key=lambda c: -review[c]):
            print(f"      {code:<8} {review[code]:>6}  (likely face / hand / neckline, or junk → skip)")

    sample = [os.path.basename(p) for p in m.get("unparsed_files_sample", [])][:15]
    if sample:
        print("\n  Sample of UNDATED images (treated as headshots):")
        for s in sample:
            print(f"      {s}")

    print(f"\n  Full manifest : {SCAN_FILE}")
    print(f"  Edit this map : {MAP_FILE}   (REVIEW entries only — A/B/C/D are done)")


def main() -> None:
    # Stream progress line-by-line even when stdout is redirected to a log file,
    # so `tail -f import.log` shows live progress instead of buffered chunks.
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    ap = argparse.ArgumentParser(description="Review-first import of the CLIENT PHOTOS archive.")
    ap.add_argument("--root", default=str(DEFAULT_ROOT), help="Path to the CLIENT PHOTOS folder.")
    ap.add_argument("--scan", action="store_true", help="Discover structure only (default).")
    ap.add_argument("--commit", action="store_true", help="Create patients + import photos.")
    ap.add_argument("--map", default=str(MAP_FILE), help="Position-code map JSON (for --commit).")
    ap.add_argument("--only", default="", help="Only patients whose name contains this (a test).")
    ap.add_argument("--limit", type=int, default=0, help="Only the first N patients (a test).")
    ap.add_argument("--classify-later", action="store_true",
                    help="Import unlabelled pose letters (E, F, …) into neutral 'Pose X' slots "
                         "to classify later, instead of skipping them.")
    ap.add_argument("--created-by", default="photo-import")
    args = ap.parse_args()

    db.init_db()   # make sure new columns (headshot, source) exist
    root = Path(os.path.expanduser(args.root))
    if not root.exists():
        print(f"ERROR: archive folder not found: {root}")
        sys.exit(1)

    print(f"Database : {db.DB_PATH.resolve()}")
    print(f"Photos   : {Path(config.photos_path()).resolve()}")

    if args.commit:
        mp = Path(args.map)
        if not mp.exists():
            print(f"ERROR: map file not found: {mp}  (run --scan first, then edit it)")
            sys.exit(1)
        doc = json.loads(mp.read_text())
        mapping = doc.get("map", doc)     # accept either the template or a bare {code:target}
        commit(root, mapping, args.only, args.limit, args.created_by,
               classify_later=args.classify_later)
        return

    # Default: scan.
    manifest = scan(root)
    SCAN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SCAN_FILE.write_text(json.dumps(manifest, indent=2))
    write_map_template(manifest["totals"]["codes"])
    human_scan_summary(manifest)


if __name__ == "__main__":
    main()
