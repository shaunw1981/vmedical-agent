"""
photos.py — local storage + image processing for patient progress photos.

EVERYTHING stays on the Mac. Nothing is uploaded anywhere. For each patient we
create a folder under PHOTOS_PATH and, per position, store:
  • the original capture (EXIF-rotated so it's upright),
  • a standardized crop to the position's aspect ratio (consistent framing),
  • a small thumbnail.

We also compute a lightweight "framing score" — how closely a new shot lines up
with the previous shot of the same position — as a heuristic nudge for the team.
It is NOT medical analysis and no image ever leaves the machine.
"""

from __future__ import annotations

import io
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageEnhance, ImageFile, ImageOps, ImageStat

# Tolerate images that are slightly truncated (a few bytes missing off the end,
# common in older/partially-copied archives) instead of refusing them outright.
ImageFile.LOAD_TRUNCATED_IMAGES = True

import config

_STD_LONG_EDGE = 1600   # px, long edge of the standardized image
_THUMB_W = 480          # px, thumbnail width


def root() -> Path:
    p = Path(config.photos_path())
    p.mkdir(parents=True, exist_ok=True)
    return p


def _slug(s: str) -> str:
    s = (s or "").strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "x"


def patient_folder_name(patient: dict) -> str:
    last = _slug(patient.get("last_name") or "")
    first = _slug(patient.get("first_name") or "")
    name = "-".join([p for p in (last, first) if p]) or "patient"
    return f"{int(patient['id']):05d}-{name}"


def abs_path(rel: str) -> Path:
    """Resolve a stored relative path against the current photo root (safely)."""
    base = root().resolve()
    target = (base / rel).resolve()
    if base not in target.parents and target != base:
        raise ValueError("path escapes the photo store")
    return target


def _cover_crop(img: Image.Image, aspect_w: int, aspect_h: int) -> Image.Image:
    """Center-crop `img` to the target aspect ratio (no distortion)."""
    target = aspect_w / aspect_h
    w, h = img.size
    cur = w / h
    if cur > target:          # too wide → trim sides
        new_w = int(round(h * target))
        x0 = (w - new_w) // 2
        box = (x0, 0, x0 + new_w, h)
    else:                     # too tall → trim top/bottom
        new_h = int(round(w / target))
        y0 = (h - new_h) // 2
        box = (0, y0, w, y0 + new_h)
    return img.crop(box)


def _framing_score(prev_std_abs: Optional[Path], std_img: Image.Image) -> tuple[Optional[int], str]:
    """Rough 0-100 similarity to the previous same-position standardized photo."""
    if not prev_std_abs or not prev_std_abs.exists():
        return None, "First photo for this position — it becomes the reference."
    try:
        a = ImageOps.grayscale(Image.open(prev_std_abs)).resize((64, 64))
        b = ImageOps.grayscale(std_img).resize((64, 64))
        diff = ImageChops.difference(a, b)
        mean = ImageStat.Stat(diff).mean[0]      # 0 (identical) .. 255 (opposite)
        score = max(0, min(100, round((1 - mean / 255.0) * 100)))
    except Exception:  # noqa: BLE001
        return None, ""
    if score >= 85:
        note = "Framing looks consistent with the last photo."
    elif score >= 70:
        note = "Framing is slightly different from the last photo."
    else:
        note = "Framing differs noticeably — consider lining up with the ghost overlay and retaking."
    return score, note


def store(patient: dict, position: dict, image_bytes: bytes, taken_by: str = "",
          prev_std_rel: Optional[str] = None, taken_at: Optional[datetime] = None) -> dict:
    """
    Process and save one photo. Returns a metadata dict with RELATIVE paths
    (relative to the photo root) plus dimensions and a framing score.

    taken_at: the real capture date/time. For in-app captures leave it None
    (now() is used). For bulk-imported archive photos pass the date parsed from
    the filename so the on-disk filename reflects when the shot was taken.
    """
    aspect_w = int(position.get("aspect_w") or 3)
    aspect_h = int(position.get("aspect_h") or 4)
    pos_slug = position.get("slug") or _slug(position.get("name") or "position")

    img, std = _standardize(image_bytes, aspect_w, aspect_h)
    w, h = std.size

    thumb = std.copy()
    thumb.thumbnail((_THUMB_W, _THUMB_W * aspect_h // aspect_w), Image.LANCZOS)

    # Folder: <patient>/<position>/<timestamp>
    folder_rel = f"{patient_folder_name(patient)}/{pos_slug}"
    folder_abs = root() / folder_rel
    folder_abs.mkdir(parents=True, exist_ok=True)
    stamp = (taken_at or datetime.now()).strftime("%Y%m%d-%H%M%S")
    # Guard against two photos sharing a stamp (same capture date on import).
    base = stamp
    i = 2
    while (folder_abs / f"{base}.jpg").exists():
        base = f"{stamp}-{i}"
        i += 1
    stamp = base

    orig_rel = f"{folder_rel}/{stamp}-orig.jpg"
    std_rel = f"{folder_rel}/{stamp}.jpg"
    thumb_rel = f"{folder_rel}/{stamp}-thumb.jpg"

    rgb = img.convert("RGB")
    rgb.save(root() / orig_rel, "JPEG", quality=92)
    std.convert("RGB").save(root() / std_rel, "JPEG", quality=90)
    thumb.convert("RGB").save(root() / thumb_rel, "JPEG", quality=82)

    prev_abs = abs_path(prev_std_rel) if prev_std_rel else None
    score, note = _framing_score(prev_abs, std)

    return {
        "orig_path": orig_rel, "std_path": std_rel, "thumb_path": thumb_rel,
        "width": w, "height": h, "framing_score": score, "framing_note": note,
        "content_hash": _std_sha(std),
    }


def _standardize(image_bytes: bytes, aspect_w: int, aspect_h: int):
    """Shared first half of store(): orient, convert, cover-crop to the position
    ratio and downscale to the standard long edge. Returns (orig_img, std_img)."""
    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img)           # honour phone orientation
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    std = _cover_crop(img, aspect_w, aspect_h)
    std.thumbnail((_STD_LONG_EDGE, _STD_LONG_EDGE), Image.LANCZOS)
    return img, std


def _std_sha(std_img) -> str:
    import hashlib
    buf = io.BytesIO()
    std_img.convert("RGB").save(buf, "JPEG", quality=90)
    return hashlib.sha256(buf.getvalue()).hexdigest()


def std_hash(image_bytes: bytes, position: dict) -> str:
    """Content hash of the *standardized* image for a position — the same value
    store() records in its meta, and the same as hashing the saved std file.
    Lets the importer detect a photo it already has, even from another archive
    path or a re-encoded copy that crops to identical pixels."""
    aspect_w = int(position.get("aspect_w") or 3)
    aspect_h = int(position.get("aspect_h") or 4)
    _img, std = _standardize(image_bytes, aspect_w, aspect_h)
    return _std_sha(std)


# --- "Even lighting" normalization (non-destructive; computed on demand) -----
# Makes a series of shots comparable by giving them a consistent white balance
# and exposure, without touching the stored originals. It is deliberately gentle
# and clamped so it cannot swing colour/brightness far enough to invent or hide
# clinical detail — it evens out room-lighting differences, nothing more.

def _even_lighting(img: "Image.Image") -> "Image.Image":
    img = img.convert("RGB")
    # 1) Gray-world white balance: nudge each channel's mean toward the overall
    #    grey, clamped so a strong cast is softened but never over-corrected.
    r_m, g_m, b_m = ImageStat.Stat(img).mean
    grey = (r_m + g_m + b_m) / 3.0 or 1.0

    def _scale(mean: float) -> float:
        if mean <= 1:
            return 1.0
        return max(0.75, min(1.35, grey / mean))

    sr, sg, sb = _scale(r_m), _scale(g_m), _scale(b_m)
    rr, gg, bb = img.split()
    rr = rr.point(lambda v, s=sr: min(255, int(v * s)))
    gg = gg.point(lambda v, s=sg: min(255, int(v * s)))
    bb = bb.point(lambda v, s=sb: min(255, int(v * s)))
    img = Image.merge("RGB", (rr, gg, bb))

    # 2) Exposure: pull the overall brightness toward a common target, clamped.
    #    (We deliberately avoid autocontrast/equalize here — those remap each
    #    image by its own min/max, which makes the result depend on the shot's
    #    content and defeats the goal of a consistent look across visits.)
    lum = ImageStat.Stat(img.convert("L")).mean[0]
    if lum > 1:
        f = max(0.78, min(1.35, 140.0 / lum))
        img = ImageEnhance.Brightness(img).enhance(f)
    return img


def even_lighting_bytes(rel_path: str, quality: int = 90) -> Optional[bytes]:
    """Return JPEG bytes of the stored image at rel_path with lighting evened out,
    or None if the file is missing/unreadable. The stored file is never changed."""
    if not rel_path:
        return None
    try:
        path = abs_path(rel_path)
        if not path.exists():
            return None
        img = Image.open(path)
        img = ImageOps.exif_transpose(img)
        out = _even_lighting(img)
        buf = io.BytesIO()
        out.save(buf, "JPEG", quality=quality)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


def rebuild_thumb(src_rel: str, thumb_rel: str, aspect_w: int = 3, aspect_h: int = 4) -> bool:
    """Regenerate a thumbnail from an existing standardized (or original) image
    file. Used by the photo-repair tool to recover a thumbnail whose file went
    missing while the larger image survives. Returns True on success."""
    try:
        src = abs_path(src_rel)
        if not src.exists():
            return False
        img = Image.open(src)
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        img.thumbnail((_THUMB_W, _THUMB_W * aspect_h // aspect_w), Image.LANCZOS)
        dest = abs_path(thumb_rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        img.convert("RGB").save(dest, "JPEG", quality=82)
        return True
    except Exception:  # noqa: BLE001
        return False


_HEADSHOT_LONG_EDGE = 900   # px
_HEADSHOT_THUMB = 240       # px (square avatar)


def store_headshot(patient: dict, image_bytes: bytes) -> dict:
    """
    Save a profile headshot for the patient: a full portrait (4:5) plus a square
    avatar thumbnail. Overwrites any previous headshot for this patient. Returns
    {headshot_path, thumb_path} as RELATIVE paths. Stays entirely on the Mac.
    """
    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    full = _cover_crop(img, 4, 5)
    full.thumbnail((_HEADSHOT_LONG_EDGE, _HEADSHOT_LONG_EDGE), Image.LANCZOS)

    square = _cover_crop(img, 1, 1)
    square.thumbnail((_HEADSHOT_THUMB, _HEADSHOT_THUMB), Image.LANCZOS)

    folder_rel = patient_folder_name(patient)
    (root() / folder_rel).mkdir(parents=True, exist_ok=True)
    full_rel = f"{folder_rel}/headshot.jpg"
    thumb_rel = f"{folder_rel}/headshot-thumb.jpg"
    full.convert("RGB").save(root() / full_rel, "JPEG", quality=88)
    square.convert("RGB").save(root() / thumb_rel, "JPEG", quality=84)
    return {"headshot_path": full_rel, "thumb_path": thumb_rel}


def store_document(patient: dict, data: bytes, filename: str) -> dict:
    """
    Save an uploaded document to the patient's local _documents folder.
    Returns {rel_path, size}. Nothing leaves the machine.
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", (filename or "file")).strip("._") or "file"
    folder_rel = f"{patient_folder_name(patient)}/_documents"
    (root() / folder_rel).mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    rel = f"{folder_rel}/{stamp}-{safe}"
    dest = root() / rel
    # Avoid clobbering if two files share a second.
    i = 2
    while dest.exists():
        rel = f"{folder_rel}/{stamp}-{i}-{safe}"
        dest = root() / rel
        i += 1
    dest.write_bytes(data)
    return {"rel_path": rel, "size": len(data)}


def delete_files(*rel_paths: Optional[str]) -> None:
    for rel in rel_paths:
        if not rel:
            continue
        try:
            p = abs_path(rel)
            if p.exists():
                p.unlink()
        except Exception:  # noqa: BLE001
            pass
