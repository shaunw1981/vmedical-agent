"""
stockings.py — suggest a compression-stocking size from a patient's leg
measurements, for Bauerfeind (VenoTrain) and Sigvaris.

All measurements are in CENTIMETRES (the clinic enters cm; the charts' cm columns
are used). The rule, per the clinic: a person has 3–4 measurements and different
areas can land in different sizes — the RECOMMENDED size is the largest one.

Nothing here is a medical decision; it's a fitting aid. Out-of-range or
on-the-boundary values are flagged so staff confirm the fit.

Chart source: VMA Stocking Sizing Chart (Bauerfeind VenoTrain micro/business/soft
and Sigvaris medical hosiery, the shared S/M/L/XL bands).
"""
from __future__ import annotations

from typing import Optional

_RANK = {"S": 0, "M": 1, "L": 2, "XL": 3}
_SIZE_LABEL = {"S": "Small", "M": "Medium", "L": "Large", "XL": "X-Large"}

# --- Bauerfeind VenoTrain (cm) ----------------------------------------------
# Ankle (cB) sets the base size; calf (cC) / thigh (cG) set Normal vs Plus width,
# and can push the size up a step if they exceed the Plus range (largest wins).
_BF_ANKLE = [("S", 19, 22), ("M", 22, 25), ("L", 25, 28), ("XL", 28, 32)]
# Calf full span per size (Normal low .. Plus high) and the Normal/Plus cutoff.
_BF_CALF = [("S", 28, 38), ("M", 33, 43), ("L", 38, 48), ("XL", 43, 54)]
_BF_CALF_NORMAL_HIGH = {"S": 33, "M": 38, "L": 43, "XL": 48}
_BF_THIGH = [("S", 40, 60), ("M", 50, 68), ("L", 60, 74), ("XL", 68, 82)]
_BF_THIGH_NORMAL_HIGH = {"S": 50, "M": 60, "L": 68, "XL": 74}
_BF_KNEE_LONG_OVER = 41      # calf length > 41 cm → long (else short)
_BF_THIGH_LONG_OVER = 71     # leg length  > 71 cm → long (else short)

# --- Sigvaris medical hosiery (cm), the shared S/M/L/XL bands ----------------
# These ankle/calf/thigh/hip bands are the ones Sigvaris medical lines share.
# The circumference numbers are the measurement bands; which *lines* carry each
# size (and whether a line offers thigh-high) is in SIGVARIS_LINES below.
_SG_ANKLE = [("S", 18, 21.5), ("M", 21.5, 25.5), ("L", 25.5, 29), ("XL", 29, 36)]
_SG_CALF = [("S", 28, 39), ("M", 31.5, 45), ("L", 35.5, 51), ("XL", 40.5, 61)]
_SG_THIGH = [("S", 45.5, 66), ("M", 48, 73), ("L", 52, 84), ("XL", 64, 95)]
_SG_HIP = [("S", 83, 112.5), ("M", 87, 127), ("L", 98, 150.5), ("XL", 98, 150.5)]
_SG_KNEE_LONG_OVER = 41      # calf length > 41 cm → long
_SG_THIGH_LONG_OVER = 72     # leg length  > 72 cm → long

# The specific Sigvaris product lines, what garments they come in, and the
# largest size each line is made in. (Edit this list to match what the clinic
# actually stocks — the circumference bands above are shared across lines.)
SIGVARIS_LINES = [
    {"name": "Opaque 860", "garments": {"Knee-high", "Thigh-high"}, "max": "XL"},
    {"name": "Cotton 220 / Wool 240 / Bamboo 260 / FlowTech 432",
     "garments": {"Knee-high"}, "max": "XL"},
    {"name": "Soft Opaque 840", "garments": {"Knee-high", "Thigh-high"}, "max": "L"},
    {"name": "Linen 250 / Microfiber 830", "garments": {"Knee-high"}, "max": "L"},
    {"name": "Medium Sheer 750 / Sheer 780", "garments": {"Knee-high", "Thigh-high"}, "max": "L"},
    {"name": "High Tech 412C", "garments": {"Knee-high"}, "max": "XL"},
]


def _sigvaris_lines_for(size: str, garment: str) -> tuple[list[str], list[str]]:
    """Return (lines that carry this size+garment, lines that top out below it)."""
    carry, short = [], []
    for ln in SIGVARIS_LINES:
        if garment not in ln["garments"]:
            continue
        if _RANK[size] <= _RANK[ln["max"]]:
            carry.append(ln["name"])
        else:
            short.append(ln["name"])
    return carry, short


def _num(v) -> Optional[float]:
    if v is None:
        return None
    s = str(v).strip().replace(",", ".")
    if not s:
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if f > 0 else None


def _larger(a, b) -> Optional[float]:
    vals = [x for x in (_num(a), _num(b)) if x is not None]
    return max(vals) if vals else None


def _smallest_fit(value: float, bands) -> tuple[str, str]:
    """Smallest size band whose high ≥ value. status: 'ok', 'below' (under the
    smallest band's low) or 'above' (over the largest band's high)."""
    for name, lo, hi in bands:
        if value <= hi:
            return name, ("below" if value < lo else "ok")
    return bands[-1][0], "above"


def _max_size(parts: list[tuple[str, str, str]]):
    """parts = [(area, size, status)]. Return (size, driver_area, statuses)."""
    parts = [p for p in parts if p[1]]
    if not parts:
        return None, None, []
    best = max(parts, key=lambda p: _RANK[p[1]])
    return best[1], best[0], parts


def _flags(parts) -> list[str]:
    out = []
    for area, size, status in parts:
        if status == "above":
            out.append(f"{area} is above the largest size — confirm fit / may need custom")
        elif status == "below":
            out.append(f"{area} is below the smallest size — confirm fit")
    return out


def suggest(meas: dict) -> dict:
    """Given a patient_measurements row (cm), return size suggestions.

    Returns {"inputs": {...the maxed values...}, "recommendations": [ {...} ],
             "note": str}. Each recommendation: brand, product, garment, size
             (letter), size_label, width (Bauerfeind only), length, code, driver,
             flags."""
    ankle = _larger(meas.get("ankle_right"), meas.get("ankle_left"))
    calf = _larger(meas.get("calf_right"), meas.get("calf_left"))
    thigh = _larger(meas.get("thigh_right"), meas.get("thigh_left"))
    calf_len = _num(meas.get("calf_length"))
    thigh_len = _num(meas.get("thigh_length"))
    hip = _num(meas.get("hip"))

    inputs = {"ankle": ankle, "calf": calf, "thigh": thigh,
              "calf_length": calf_len, "thigh_length": thigh_len, "hip": hip}
    recs: list[dict] = []

    def knee_length(over, length_val):
        if length_val is None:
            return None
        return "Long" if length_val > over else "Short"

    # ---- Bauerfeind VenoTrain ----
    if ankle or calf:
        parts = []
        if ankle:
            s, st = _smallest_fit(ankle, _BF_ANKLE); parts.append(("Ankle", s, st))
        if calf:
            s, st = _smallest_fit(calf, _BF_CALF); parts.append(("Calf", s, st))
        size, driver, allp = _max_size(parts)
        if size:
            width = "Plus" if (calf and calf > _BF_CALF_NORMAL_HIGH[size]) else "Normal"
            recs.append({
                "brand": "Bauerfeind", "product": "VenoTrain", "garment": "Knee-high",
                "size": size, "size_label": _SIZE_LABEL[size], "width": width,
                "length": knee_length(_BF_KNEE_LONG_OVER, calf_len),
                "code": f"{size} {width}", "driver": driver, "flags": _flags(allp)})
        # Thigh-high only when a thigh measurement exists.
        if thigh:
            tparts = list(parts)
            s, st = _smallest_fit(thigh, _BF_THIGH); tparts.append(("Thigh", s, st))
            tsize, tdriver, tallp = _max_size(tparts)
            if tsize:
                width = "Plus" if ((calf and calf > _BF_CALF_NORMAL_HIGH[tsize])
                                   or thigh > _BF_THIGH_NORMAL_HIGH[tsize]) else "Normal"
                recs.append({
                    "brand": "Bauerfeind", "product": "VenoTrain", "garment": "Thigh-high",
                    "size": tsize, "size_label": _SIZE_LABEL[tsize], "width": width,
                    "length": knee_length(_BF_THIGH_LONG_OVER, thigh_len),
                    "code": f"{tsize} {width}", "driver": tdriver, "flags": _flags(tallp)})

    # ---- Sigvaris medical ----
    if ankle or calf:
        parts = []
        if ankle:
            s, st = _smallest_fit(ankle, _SG_ANKLE); parts.append(("Ankle", s, st))
        if calf:
            s, st = _smallest_fit(calf, _SG_CALF); parts.append(("Calf", s, st))
        size, driver, allp = _max_size(parts)
        if size:
            length = knee_length(_SG_KNEE_LONG_OVER, calf_len)
            carry, short = _sigvaris_lines_for(size, "Knee-high")
            fl = _flags(allp)
            if short:
                fl.append("Not made in this size by: " + ", ".join(short))
            recs.append({
                "brand": "Sigvaris", "product": ", ".join(carry) if carry else "Medical hosiery",
                "garment": "Knee-high", "size": size, "size_label": _SIZE_LABEL[size],
                "width": None, "length": length, "code": _sg_code(size, length),
                "driver": driver, "lines": carry, "flags": fl})
        if thigh:
            tparts = list(parts)
            s, st = _smallest_fit(thigh, _SG_THIGH); tparts.append(("Thigh", s, st))
            if hip:
                s, st = _smallest_fit(hip, _SG_HIP); tparts.append(("Hip", s, st))
            tsize, tdriver, tallp = _max_size(tparts)
            if tsize:
                length = knee_length(_SG_THIGH_LONG_OVER, thigh_len)
                carry, short = _sigvaris_lines_for(tsize, "Thigh-high")
                fl = _flags(tallp)
                if short:
                    fl.append("Not made in this size by: " + ", ".join(short))
                recs.append({
                    "brand": "Sigvaris", "product": ", ".join(carry) if carry else "Medical hosiery",
                    "garment": "Thigh-high", "size": tsize, "size_label": _SIZE_LABEL[tsize],
                    "width": None, "length": length, "code": _sg_code(tsize, length),
                    "driver": tdriver, "lines": carry, "flags": fl})

    note = ("Measurements read in cm. Suggestion only — the largest size across "
            "the measured areas is recommended; confirm the fit before dispensing.")
    if not recs:
        note = "Enter at least an ankle or calf measurement (cm) to get a size suggestion."
    return {"inputs": inputs, "recommendations": recs, "note": note}


def _sg_code(size: str, length: Optional[str]) -> str:
    """Sigvaris-style code, e.g. 'L Long'. Length may be unknown."""
    return f"{size}" + (f" {length}" if length else "")
