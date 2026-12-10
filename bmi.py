"""
bmi.py — parse free-text height/weight (as entered on the Dion Davidson
questionnaire) and compute Body Mass Index.

Handles the common ways patients write height and weight:
  height: 5'10", 5 ft 10 in, 5'10, 70 in, 178 cm, 1.78 m
  weight: 165 lbs, 165 pounds, 75 kg, plain numbers (best-effort)
Returns None when it can't read a value, so the UI can fall back gracefully.
"""

import re

LB_PER_KG = 0.453592


def parse_height_cm(s: str):
    if not s:
        return None
    t = s.strip().lower().replace("“", '"').replace("”", '"').replace("’", "'").replace("''", '"')
    # feet & inches  (5'10", 5 ft 10 in, 5'10, 5 feet)
    if "'" in t or re.search(r"\bf(?:ee)?t\b|\bfoot\b", t):
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:'|ft|feet|foot)\s*(\d+(?:\.\d+)?)?", t)
        if m:
            ft = float(m.group(1)); inch = float(m.group(2) or 0)
            return round((ft * 12 + inch) * 2.54, 1)
    m = re.search(r"(\d+(?:\.\d+)?)\s*cm", t)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*m(?:eters?|etres?)?\b", t)
    if m:
        v = float(m.group(1)); return round(v * 100, 1) if v < 3 else v
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:in|inch|inches|\")", t)
    if m:
        return round(float(m.group(1)) * 2.54, 1)
    # plain number — infer the unit from the plausible range
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", t)
    if m:
        v = float(m.group(1))
        if 1.2 <= v <= 2.5:
            return round(v * 100, 1)      # metres
        if 48 <= v <= 84:
            return round(v * 2.54, 1)     # inches
        if 120 <= v <= 230:
            return v                      # centimetres
    return None


def parse_weight_kg(s: str):
    if not s:
        return None
    t = s.strip().lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*kg", t)
    if m:
        return float(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:lbs?|pounds?)", t)
    if m:
        return round(float(m.group(1)) * LB_PER_KG, 1)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*", t)
    if m:
        v = float(m.group(1))
        if v > 140:
            return round(v * LB_PER_KG, 1)    # almost certainly pounds
        if 30 <= v <= 140:
            return v                          # plausible kg
    return None


def category(bmi: float):
    if bmi < 18.5:
        return ("Underweight", "#d1495b")
    if bmi < 25:
        return ("Normal", "#2e7d32")
    if bmi < 30:
        return ("Overweight", "#d9a400")
    return ("Obesity", "#c0392b")


def compute(height_raw: str, weight_raw: str):
    """Return a BMI result dict, or None if height/weight can't be read."""
    hc = parse_height_cm(height_raw)
    wk = parse_weight_kg(weight_raw)
    if not hc or not wk or hc <= 0:
        return None
    m = hc / 100.0
    bmi = wk / (m * m)
    if bmi <= 5 or bmi > 120:          # nonsense guard
        return None
    cat, color = category(bmi)
    lo, hi = 18.5 * m * m, 24.9 * m * m
    return {
        "bmi": round(bmi, 1),
        "category": cat,
        "color": color,
        "height_cm": round(hc, 1),
        "weight_kg": round(wk, 1),
        "healthy_kg": (round(lo, 1), round(hi, 1)),
        "healthy_lbs": (round(lo / LB_PER_KG), round(hi / LB_PER_KG)),
        # marker position on a 15–40 scale, as a percentage
        "marker_pct": round(max(0.0, min(100.0, (bmi - 15) / 25 * 100)), 1),
    }
