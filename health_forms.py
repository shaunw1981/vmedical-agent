"""
health_forms.py — schema definitions for the clinic's hosted health
questionnaires. Each form is sections → fields; the public page renders from
this, and submissions are stored as {field_key: value} on the patient record.

Field types the renderer understands:
  text, textarea, date, number, email, tel   — simple inputs (+ optional placeholder)
  radio        — one choice from options [{value,label}]
  yesno        — Yes/No (value "yes"/"no"); optional free-text comment box
  checkbox     — single boolean
  checklist    — many booleans from options (+ optional per-option "detail" text)
  yn_rows      — a block of question rows, each Yes/No (+ optional comment)
  lr_rows      — rows with Right/Left checkboxes
  grid         — rows × columns of checkboxes (e.g. family history)
  repeater     — repeatable rows with sub-fields (medications, surgeries)
  note         — static instruction text (no input)
"""

from __future__ import annotations


def _yn(key, label, comment=True):
    return {"key": key, "type": "yesno", "label": label, "comment": comment}


FITZPATRICK_OPTIONS = [
    {"value": "I", "label": "I — I would burn, I never tan (Caucasian: Irish, Scottish, British)"},
    {"value": "II", "label": "II — I usually burn, slight tan with difficulty (Caucasian: Central Europe)"},
    {"value": "III", "label": "III — I sometimes burn, generally tan golden brown (Caucasian: Italian, Portuguese)"},
    {"value": "IV", "label": "IV — I rarely burn, tan easily (olive/yellow: Asian, Hispanic)"},
    {"value": "V", "label": "V — Naturally brown skin, tan very easily (East Indian, Middle Eastern)"},
    {"value": "VI", "label": "VI — Naturally black skin (African ancestry)"},
]

# --------------------------------------------------------------------------- #
# Valley Medical — Medical & Health Form
# --------------------------------------------------------------------------- #
VALLEY_MEDICAL = {
    "key": "valley-medical",
    "title": "Medical & Health Form",
    "brand": "Valley Medical",
    "tagline": "Veins · Skin · Move",
    "intro": "Please complete all information. Your answers are kept strictly confidential.",
    "sections": [
        {"title": "Your details", "fields": [
            {"key": "today", "type": "date", "label": "Today's date"},
            {"key": "last_name", "type": "text", "label": "Last name", "required": True},
            {"key": "first_name", "type": "text", "label": "First name", "required": True},
            {"key": "age", "type": "number", "label": "Age"},
            {"key": "sex", "type": "text", "label": "Sex"},
            {"key": "address", "type": "text", "label": "Address"},
            {"key": "town", "type": "text", "label": "Town"},
            {"key": "postal_code", "type": "text", "label": "Postal code"},
            {"key": "dob", "type": "date", "label": "Date of birth"},
            {"key": "marital_status", "type": "radio", "label": "Marital status",
             "options": [{"value": v, "label": v} for v in ["Married", "Single", "Widowed", "Divorced"]]},
            {"key": "email", "type": "email", "label": "E-mail"},
            {"key": "home_phone", "type": "tel", "label": "Home phone"},
            {"key": "cell_phone", "type": "tel", "label": "Cell phone"},
            {"key": "work_phone", "type": "tel", "label": "Work phone"},
            {"key": "occupation", "type": "text", "label": "Occupation"},
            {"key": "emerg_contact", "type": "text", "label": "Emergency contact"},
            {"key": "emerg_relationship", "type": "text", "label": "Relationship"},
            {"key": "emerg_phone", "type": "tel", "label": "Emergency contact phone"},
            {"key": "referred_by", "type": "checklist", "label": "Referred by",
             "options": [{"value": v, "label": v} for v in ["Advertisement", "Internet", "Physician"]]
                        + [{"value": "Friend", "label": "Friend", "detail": "Friend's name (so we can thank them)"},
                           {"value": "Other", "label": "Other", "detail": "Please specify"}]},
        ]},
        {"title": "Your visit", "fields": [
            {"key": "reason_for_visit", "type": "textarea", "label": "What is the reason for your visit today?"},
            {"key": "areas_of_concern", "type": "textarea", "label": "What special areas of concern do you have?"},
            {"key": "under_physician_care", "type": "yesno",
             "label": "Are you presently under a physician's care for any current skin condition or other medical problem?",
             "comment": True, "comment_label": "If yes, please explain"},
        ]},
        {"title": "Have you ever had, or do you have, any of these conditions?", "fields": [
            {"key": "conditions", "type": "checklist", "label": "Tick all that apply",
             "columns": 2,
             "options": [{"value": c, "label": c} for c in [
                 "Abnormal moles", "Arthritis, bone disease", "Bleeding disorders", "Bruise easily",
                 "Cold sores", "Endocrine/Hormonal disease", "Fever blisters", "Headaches, chronic/migraine",
                 "Immune disorders", "Liver or gallbladder disease", "Neurological disorder/stroke",
                 "Psoriasis", "Thrombophlebitis", "Acne", "Asthma", "Blood disorder", "Diabetes",
                 "Epilepsy or seizures", "Fragile skin", "Hepatitis (B or C)", "Keloid or overgrown scarring",
                 "Lung disease (TB, pleurisy)", "Pacemaker", "Psychiatric or emotional problems",
                 "Ulcer or intestinal disease", "Anemia", "Autoimmune disease", "Blood pressure problems",
                 "Eczema", "Gold Therapy", "Eye disease (glaucoma, cataract)", "HIV/AIDS", "Kidney disease",
                 "Metal bones, plates, pins", "Polycystic Ovary Syndrome", "Urinary or bladder problems",
             ]] + [
                 {"value": "Cardiac problems", "label": "Cardiac problems", "detail": "Details"},
                 {"value": "Cancer", "label": "Cancer", "detail": "Details"},
                 {"value": "Skin disease", "label": "Skin disease", "detail": "Details"},
             ]},
        ]},
        {"title": "Medications", "intro": "Prescription, over-the-counter, vitamins, herbs, etc.", "fields": [
            {"key": "medications", "type": "repeater", "label": "Medication list", "add_label": "Add a medication",
             "subfields": [
                 {"key": "name", "type": "text", "label": "Drug name"},
                 {"key": "dose", "type": "text", "label": "Dose"},
                 {"key": "per_day", "type": "text", "label": "Times/day"},
                 {"key": "how_long", "type": "text", "label": "How long taking"},
             ]},
        ]},
        {"title": "Women only", "fields": [
            {"key": "breastfeeding", "type": "yesno", "label": "Are you breastfeeding?", "comment": False},
            {"key": "pregnant", "type": "radio", "label": "Are you pregnant?",
             "options": [{"value": v, "label": v} for v in ["Yes", "No", "Unsure"]]},
            {"key": "birth_control", "type": "yesno", "label": "Are you taking birth control pills?", "comment": False},
            {"key": "hormone_replacement", "type": "yesno",
             "label": "Are you (or previously) on hormone replacement?", "comment": False},
        ]},
        {"title": "Skin type (skin-care patients only)", "fields": [
            {"key": "fitzpatrick", "type": "radio",
             "label": "How would your skin respond after 20 minutes in the sun without protection?",
             "options": FITZPATRICK_OPTIONS},
        ]},
        {"title": "Skin-care history", "fields": [
            {"key": "sun_exposure", "type": "yesno",
             "label": "Do you have a history of frequent sun exposure (tanning beds, unprotected tanning)?", "comment": False},
            {"key": "last_sun", "type": "text", "label": "When was your last exposure to the sun?"},
            {"key": "laser_or_peel_3mo", "type": "yesno",
             "label": "Laser resurfacing or a chemical peel within the past three months?", "comment": False},
            {"key": "cosmetic_surgery", "type": "yesno", "label": "Have you had previous cosmetic surgeries?",
             "comment": True, "comment_label": "If yes, how long ago and please describe"},
            {"key": "botox", "type": "yesno", "label": "Have you had BOTOX?", "comment": True,
             "comment_label": "Where & when?"},
            {"key": "fillers", "type": "yesno", "label": "Have you had Fillers?", "comment": True,
             "comment_label": "Where & when?"},
            {"key": "acne", "type": "yesno", "label": "Do you now, or have you ever, suffered from acne?", "comment": False},
            {"key": "blemishes", "type": "yesno", "label": "Do you experience frequent blemishes?", "comment": False},
            {"key": "products_used", "type": "checklist", "label": "Have you ever used any of these?",
             "options": [{"value": v, "label": v} for v in
                         ["Accutane", "Azalex", "Differin", "Renova", "Retin-A", "Hydroquinone",
                          "Glycolic Acid", "AHA peels"]]},
            {"key": "skincare_products", "type": "checklist", "label": "Do you use any of the following?",
             "options": [{"value": v, "label": v, "detail": "Product or brand name"} for v in
                         ["Facial cleanser", "Toner", "Scrub", "Facial masks", "Moisturizing creams",
                          "Sun screen or sun blocks", "Other"]]},
        ]},
        {"title": "Vein symptoms & history (vein patients only)", "fields": [
            {"key": "vein_types", "type": "lr_rows", "label": "Types of veins (tick Right and/or Left)",
             "rows": [{"key": "varicose", "label": "Varicose veins (large, bulging)"},
                      {"key": "reticular", "label": "Reticular veins (2–6 mm blue veins)"},
                      {"key": "telangiectasias", "label": "Telangiectasias (spider veins)"}]},
            {"key": "vein_symptoms", "type": "yn_rows", "label": "Symptoms", "comment": False,
             "rows": [{"key": "painful", "label": "Are your veins painful?"},
                      {"key": "swell", "label": "Do your legs, ankles or feet swell?"},
                      {"key": "itch", "label": "Do your legs itch?"},
                      {"key": "bleed", "label": "Do your veins bleed?"},
                      {"key": "rash", "label": "Do you have a rash on your legs?"},
                      {"key": "worse_heat", "label": "Do your veins feel worse in the heat?"},
                      {"key": "worse_day", "label": "Do the symptoms increase over the day?"},
                      {"key": "worse_menstruating", "label": "Do your legs feel worse while menstruating?"}]},
            {"key": "vein_history", "type": "yn_rows", "label": "Treatment history", "comment": False,
             "rows": [{"key": "discussed_dr", "label": "Have you discussed this problem with a doctor?"},
                      {"key": "sclero", "label": "Have you ever had sclerotherapy injections?"},
                      {"key": "stripping", "label": "Have you ever had vein stripping?"},
                      {"key": "microphlebectomy", "label": "Have you ever had a microphlebectomy?"},
                      {"key": "laser", "label": "Have you ever had laser treatments?"},
                      {"key": "fracture", "label": "Have you had a fracture or serious injury?"},
                      {"key": "pregnancy_onset", "label": "Did this problem begin during pregnancy?"},
                      {"key": "family_history", "label": "Is there a family history of vein problems?"},
                      {"key": "exercise", "label": "Do you exercise regularly?"},
                      {"key": "compression", "label": "Do you wear compression stockings?"},
                      {"key": "elevate", "label": "Do you elevate your legs when resting?"},
                      {"key": "smoke", "label": "Do you smoke?"}]},
            {"key": "pad_dvt", "type": "yn_rows", "label": "PAD & DVT information", "comment": False,
             "rows": [{"key": "dvt", "label": "Do you know of ever having a clot in the deep veins of your legs (DVT)?"},
                      {"key": "claudication", "label": "Do you usually get leg-muscle pain when walking that disappears when you rest?"},
                      {"key": "toe_pain", "label": "Do you often get pain in your toes at night that improves when you stand up?"},
                      {"key": "foot_ulcers", "label": "Do you have foot ulcers?"}]},
            {"key": "contraindicators", "type": "yn_rows", "label": "Possible contraindicators", "comment": False,
             "rows": [{"key": "heart_defect", "label": "Do you have a heart defect (e.g. PFO or other atrial septal defect)?"},
                      {"key": "migraine_aura", "label": "Do you get migraine headaches with aura (visual disturbances)?"},
                      {"key": "keloid", "label": "Are you prone to keloid scarring?"}]},
        ]},
    ],
}

# --------------------------------------------------------------------------- #
# Dion Davidson MD — Vascular Surgery questionnaire
# --------------------------------------------------------------------------- #
DION_DAVIDSON = {
    "key": "dion-davidson",
    "title": "Health Questionnaire",
    "brand": "Dion Davidson MD",
    "tagline": "Vascular Surgery & Critical Care",
    "intro": ("Please take time to fill out this questionnaire to the best of your ability. "
              "This information is kept strictly confidential."),
    "sections": [
        {"title": "Personal information", "fields": [
            {"key": "today", "type": "date", "label": "Today's date"},
            {"key": "name", "type": "text", "label": "Name", "required": True},
            {"key": "health_card", "type": "text", "label": "Health Card #"},
            {"key": "dob", "type": "date", "label": "Date of birth"},
            {"key": "age", "type": "number", "label": "Age"},
            {"key": "height", "type": "text", "label": "Height", "placeholder": "e.g. 5 ft 10 in, or 178 cm"},
            {"key": "weight", "type": "text", "label": "Weight", "placeholder": "e.g. 165 lbs, or 75 kg"},
            {"key": "home_phone", "type": "tel", "label": "Home #"},
            {"key": "work_phone", "type": "tel", "label": "Work #"},
            {"key": "cell_phone", "type": "tel", "label": "Cell #"},
            {"key": "best_number", "type": "text", "label": "Best contact number for you"},
            {"key": "email", "type": "email", "label": "E-mail"},
            {"key": "address", "type": "text", "label": "Address"},
            {"key": "family_doctor", "type": "text", "label": "Family doctor"},
            {"key": "referring_doctor", "type": "text", "label": "Referring doctor (if different)"},
            {"key": "emerg_contact", "type": "text", "label": "Emergency contact name & #"},
            {"key": "reason", "type": "textarea",
             "label": "From your point of view, what is the medical problem you were referred to Dr Davidson for?"},
        ]},
        {"title": "Cardiac medical history", "fields": [
            {"key": "cardiac", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "heart_attack", "label": "Did a doctor ever diagnose a 'heart attack'?"},
                      {"key": "chest_pain_active", "label": "Do you get chest pain when you are active?"},
                      {"key": "chest_pain_rest", "label": "Do you get chest pain at rest?"},
                      {"key": "sob", "label": "Unusual shortness of breath (at rest or minimal activity)?"},
                      {"key": "sob_night", "label": "Do you wake up at night short of breath?"},
                      {"key": "afib", "label": "Ever diagnosed with atrial fibrillation or other arrhythmia?"},
                      {"key": "angiogram", "label": "Have you had a coronary angiogram?"},
                      {"key": "angioplasty", "label": "Have you had a coronary angioplasty (balloon/stent)?"},
                      {"key": "other_heart", "label": "Any other heart investigations (exercise test, echo, nuclear)?"}]},
        ]},
        {"title": "Cerebrovascular history", "fields": [
            {"key": "cerebro", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "stroke", "label": "Did a doctor ever diagnose a stroke or mini-stroke?"},
                      {"key": "lost_sight", "label": "Ever suddenly lost sight in one eye?"},
                      {"key": "paralyzed", "label": "Ever suddenly become paralyzed on one side of your body or face?"},
                      {"key": "lost_speech", "label": "Ever suddenly lost your speech?"}]},
        ]},
        {"title": "Peripheral arterial disease", "fields": [
            {"key": "pad", "type": "yn_rows", "comment": True, "comment_label": "Comments",
             "rows": [{"key": "walking_pain", "label": "Leg-muscle pain when walking that disappears when you rest?"},
                      {"key": "toe_pain", "label": "Pain in your toes when lying flat that improves when upright?"},
                      {"key": "foot_ulcers", "label": "Have you had foot ulcers?"}]},
        ]},
        {"title": "Venous disease", "fields": [
            {"key": "venous", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "dvt_pe", "label": "Ever had a clot in the deep veins (DVT) or lungs (PE)?"},
                      {"key": "varicose", "label": "Do you have varicose veins?"}]},
            {"key": "varicose_legs", "type": "checklist", "label": "If you have varicose veins, please indicate:",
             "options": [{"value": v, "label": v} for v in ["Right leg", "Left leg", "Both legs"]]},
            {"key": "varicose_symptoms", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "painful", "label": "Are they painful?"},
                      {"key": "swell", "label": "Do your legs swell?"},
                      {"key": "ache", "label": "Do your legs ache?"},
                      {"key": "itch", "label": "Do your legs itch?"}]},
        ]},
        {"title": "Pulmonary disease & smoking", "fields": [
            {"key": "pulmonary", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "lung", "label": "Diagnosed with asthma, bronchitis, emphysema or COPD?"}]},
            {"key": "smoke_now", "type": "yesno", "label": "Do you smoke?", "comment": False},
            {"key": "smoke_per_day", "type": "text", "label": "If you smoke: how many cigarettes per day?"},
            {"key": "smoke_years", "type": "text", "label": "How many years have you smoked?"},
            {"key": "quit_years_smoked", "type": "text", "label": "If you quit: how many years did you smoke?"},
            {"key": "quit_per_day", "type": "text", "label": "How many cigarettes per day (when you smoked)?"},
            {"key": "quit_when", "type": "text", "label": "When did you quit?"},
        ]},
        {"title": "Renal", "fields": [
            {"key": "renal", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "kidney_failure", "label": "Did a doctor ever diagnose kidney failure?"}]},
            {"key": "creatinine", "type": "text", "label": "If kidney failure: approximate recent creatinine level"},
        ]},
        {"title": "Diabetes", "fields": [
            {"key": "diabetes", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "has_diabetes", "label": "Do you have diabetes?"},
                      {"key": "eyes", "label": "If diabetic: has it affected your eyes?"},
                      {"key": "kidneys", "label": "Has it affected your kidneys?"},
                      {"key": "nerves", "label": "Has it affected your nerves (neuropathy)?"},
                      {"key": "insulin", "label": "Are you on insulin?"},
                      {"key": "legs_bleed", "label": "Do your legs bleed?"},
                      {"key": "skin_discolour", "label": "Is the skin of your lower leg(s) abnormally red, brown or dry?"},
                      {"key": "ulcer_history", "label": "Has lower-leg skin ever broken down into a hard-to-heal ulcer?"},
                      {"key": "ulcer_now", "label": "Is there an ulcer there at this time?"},
                      {"key": "leg_injury", "label": "Ever had leg fractures or other serious injuries?"},
                      {"key": "rx_compression", "label": "Do you wear prescription compression stockings?"},
                      {"key": "otc_compression", "label": "Do you wear over-the-counter compression stockings?"}]},
        ]},
        {"title": "Miscellaneous medical history", "fields": [
            {"key": "misc", "type": "yn_rows", "comment": True, "comment_label": "Year and/or comments",
             "rows": [{"key": "migraine", "label": "Migraine headaches?"},
                      {"key": "hypertension", "label": "Hypertension (high blood pressure)?"},
                      {"key": "gerd", "label": "GERD (stomach/esophageal reflux)?"},
                      {"key": "hypothyroid", "label": "Low thyroid (hypothyroidism)?"},
                      {"key": "arthritis", "label": "Arthritis?"},
                      {"key": "osteoporosis", "label": "Osteoporosis?"},
                      {"key": "osa", "label": "Obstructive sleep apnea (OSA)?"},
                      {"key": "cpap", "label": "Do you use a CPAP machine for OSA?"}]},
            {"key": "alcohol", "type": "text", "label": "How many ounces of alcohol do you consume per week?"},
        ]},
        {"title": "Past surgical / procedure history",
         "intro": "Including scope tests (e.g. colonoscopy) and varicose vein procedures (stripping, laser, sclerotherapy).",
         "fields": [
            {"key": "surgeries", "type": "repeater", "label": "Surgeries / procedures", "add_label": "Add a procedure",
             "subfields": [{"key": "procedure", "type": "text", "label": "Surgery / procedure"},
                           {"key": "year", "type": "text", "label": "Approx. year"},
                           {"key": "reason", "type": "text", "label": "Reason"}]},
            {"key": "anesthetic_complications", "type": "textarea",
             "label": "Any significant complications with procedures, general anesthetic or intubation?"},
        ]},
        {"title": "Cancer", "fields": [
            {"key": "cancer", "type": "textarea",
             "label": "If you have had cancer(s): what kind, when, and what was the treatment?"},
        ]},
        {"title": "Medications", "intro": "Include any puffers and note any blood thinners.", "fields": [
            {"key": "medications", "type": "repeater", "label": "Medications", "add_label": "Add a medication",
             "subfields": [{"key": "name", "type": "text", "label": "Medication"},
                           {"key": "dose", "type": "text", "label": "Dosage"},
                           {"key": "frequency", "type": "text", "label": "Frequency"},
                           {"key": "blood_thinner", "type": "checkbox", "label": "Blood thinner"}]},
        ]},
        {"title": "Medical allergies", "fields": [
            {"key": "allergies", "type": "repeater", "label": "Allergies", "add_label": "Add an allergy",
             "subfields": [{"key": "medication", "type": "text", "label": "Medication"},
                           {"key": "reaction", "type": "text", "label": "Reaction"}]},
        ]},
        {"title": "Social history", "fields": [
            {"key": "occupation", "type": "text", "label": "What is your occupation?"},
            {"key": "marital_status", "type": "radio", "label": "Are you:",
             "options": [{"value": v, "label": v} for v in
                         ["Married", "Divorced", "Common-Law", "Single", "Widowed"]]},
            {"key": "care_facility", "type": "yesno", "label": "Do you live in a care facility?", "comment": False},
        ]},
        {"title": "Family history",
         "intro": "Have any close relatives been diagnosed with the following?", "fields": [
            {"key": "family", "type": "grid",
             "columns": [{"key": "mother", "label": "Mother"}, {"key": "father", "label": "Father"},
                         {"key": "brother", "label": "Brother"}, {"key": "sister", "label": "Sister"},
                         {"key": "child", "label": "Child"}],
             "rows": [{"key": "clots", "label": "Blood clots in deep veins (DVT), lungs (PE) or clotting disorders"},
                      {"key": "early_cardiovascular", "label": "Stroke, heart attack or leg amputation before age 55"},
                      {"key": "aneurysm", "label": "Abdominal aortic aneurysm (AAA) or other aneurysm"}]},
            {"key": "other_info", "type": "textarea",
             "label": "Anything else important for Dr Davidson to know (medical problem, history, family history or circumstances)?"},
        ]},
    ],
}

FORMS = {f["key"]: f for f in (VALLEY_MEDICAL, DION_DAVIDSON)}


def get_form(key: str):
    return FORMS.get(key)


def form_choices():
    """[(key, brand — title)] for pickers."""
    return [(f["key"], f"{f['brand']} — {f['title']}") for f in FORMS.values()]


def all_field_keys(form: dict) -> list:
    return [fld["key"] for sec in form["sections"] for fld in sec["fields"] if fld["type"] != "note"]


def parse_submission(form: dict, get, getlist) -> dict:
    """Turn a posted form into a structured {field_key: value} dict, using the
    schema. `get(name)` returns a single value (or ''); `getlist(name)` a list."""
    data = {}
    for sec in form["sections"]:
        for f in sec["fields"]:
            k, t = f["key"], f["type"]
            if t in ("text", "textarea", "date", "number", "email", "tel", "radio"):
                data[k] = (get("f_" + k) or "").strip()
            elif t == "yesno":
                ans = get("f_" + k) or ""
                data[k] = {"ans": ans, "comment": (get("c_" + k) or "").strip()} if f.get("comment") else ans
            elif t == "checkbox":
                data[k] = bool(get("f_" + k))
            elif t == "checklist":
                selected = getlist("f_" + k)
                details = {}
                for i, o in enumerate(f["options"]):
                    if o.get("detail") and o["value"] in selected:
                        d = (get("d_%s_%d" % (k, i)) or "").strip()
                        if d:
                            details[o["value"]] = d
                data[k] = {"selected": selected, "details": details}
            elif t == "yn_rows":
                rows = {}
                for r in f["rows"]:
                    entry = {"ans": get("r_%s_%s" % (k, r["key"])) or ""}
                    if f.get("comment"):
                        entry["comment"] = (get("rc_%s_%s" % (k, r["key"])) or "").strip()
                    rows[r["key"]] = entry
                data[k] = rows
            elif t == "lr_rows":
                data[k] = {r["key"]: getlist("lr_%s_%s" % (k, r["key"])) for r in f["rows"]}
            elif t == "grid":
                grid = {}
                for r in f["rows"]:
                    grid[r["key"]] = {c["key"]: bool(get("g_%s_%s_%s" % (k, r["key"], c["key"])))
                                      for c in f["columns"]}
                data[k] = grid
            elif t == "repeater":
                out = []
                for i in range(0, 60):
                    row, has = {}, False
                    for s in f["subfields"]:
                        name = "rep_%s_%d_%s" % (k, i, s["key"])
                        if s["type"] == "checkbox":
                            v = bool(get(name)); row[s["key"]] = v; has = has or v
                        else:
                            v = (get(name) or "").strip(); row[s["key"]] = v; has = has or bool(v)
                    if has:
                        out.append(row)
                data[k] = out
    return data


# --- Reading a stored submission back out -----------------------------------

# Which questionnaire answers map onto the patient record's own columns. Listed
# in priority order; the first non-empty answer wins. Height/weight have no
# column (they live in the submission JSON and drive the BMI card).
_PATIENT_SYNC = {
    "valley-medical": {
        "first_name": ["first_name"],
        "last_name": ["last_name"],
        "email": ["email"],
        "phone": ["cell_phone", "home_phone", "work_phone"],
        "dob": ["dob"],
    },
    "dion-davidson": {
        "email": ["email"],
        "phone": ["cell_phone", "home_phone", "work_phone", "best_number"],
        "dob": ["dob"],
    },
}


def patient_sync_fields(form_key: str, data: dict) -> dict:
    """{patient_column: value} the submission can contribute to the record.
    Only non-empty string answers are returned; the caller decides whether to
    overwrite existing values."""
    out = {}
    for col, keys in _PATIENT_SYNC.get(form_key, {}).items():
        for k in keys:
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                out[col] = v.strip()
                break
    return out


def _opt_label(field: dict, value):
    for o in field.get("options", []):
        if o.get("value") == value:
            return o.get("label", value)
    return value


def _yn(v) -> str:
    return {"yes": "Yes", "no": "No"}.get((v or "").lower(), (v or "").strip()) if isinstance(v, str) else ""


def render_submission(form: dict, data: dict) -> list:
    """Flatten a stored submission into display sections for the patient record:
        [{"title": str, "rows": [{"label", "value", "answered", "sub"?, "list"?}]}]
    Grouped field types (yn_rows / lr_rows / grid) expand into one row each, so
    every answer shows as a plain label/value pair. `answered` is False for
    blank answers, which the record hides until 'Show hidden fields' is on."""
    data = data or {}
    out = []
    for sec in form["sections"]:
        rows = []
        for f in sec["fields"]:
            t, k = f["type"], f.get("key")
            label = f.get("label") or k
            if t == "note":
                continue
            v = data.get(k)
            if t in ("text", "textarea", "date", "number", "email", "tel"):
                s = v.strip() if isinstance(v, str) else (str(v) if v not in (None, "") else "")
                rows.append({"label": label, "value": s, "answered": bool(s)})
            elif t == "radio":
                rows.append({"label": label, "value": _opt_label(f, v) if v else "",
                             "answered": bool(v)})
            elif t == "yesno":
                if isinstance(v, dict):
                    ans, c = v.get("ans", ""), v.get("comment", "")
                    disp = _yn(ans)
                    disp = (disp + " — " + c) if (disp and c) else (disp or c)
                    rows.append({"label": label, "value": disp, "answered": bool(ans or c)})
                else:
                    rows.append({"label": label, "value": _yn(v), "answered": bool(v)})
            elif t == "checkbox":
                rows.append({"label": label, "value": "Yes" if v else "", "answered": bool(v)})
            elif t == "checklist":
                sel = v.get("selected", []) if isinstance(v, dict) else []
                det = v.get("details", {}) if isinstance(v, dict) else {}
                labels = []
                for val in sel:
                    lbl = _opt_label(f, val)
                    labels.append("%s (%s)" % (lbl, det[val]) if val in det else lbl)
                rows.append({"label": label, "value": ", ".join(labels), "answered": bool(sel)})
            elif t == "yn_rows":
                for r in f["rows"]:
                    e = v.get(r["key"], {}) if isinstance(v, dict) else {}
                    ans, c = e.get("ans", ""), e.get("comment", "")
                    disp = _yn(ans)
                    disp = (disp + " — " + c) if (disp and c) else (disp or c)
                    rows.append({"label": r["label"], "value": disp,
                                 "answered": bool(ans or c), "sub": True})
            elif t == "lr_rows":
                for r in f["rows"]:
                    sides = v.get(r["key"], []) if isinstance(v, dict) else []
                    rows.append({"label": r["label"], "value": ", ".join(s.title() for s in sides),
                                 "answered": bool(sides), "sub": True})
            elif t == "grid":
                for r in f["rows"]:
                    cells = v.get(r["key"], {}) if isinstance(v, dict) else {}
                    chosen = [c["label"] for c in f["columns"] if cells.get(c["key"])]
                    rows.append({"label": r["label"], "value": ", ".join(chosen),
                                 "answered": bool(chosen), "sub": True})
            elif t == "repeater":
                items = v if isinstance(v, list) else []
                lines = []
                for it in items:
                    parts = []
                    for s in f["subfields"]:
                        sv = it.get(s["key"])
                        if s["type"] == "checkbox":
                            if sv:
                                parts.append(s["label"])
                        elif sv:
                            parts.append("%s: %s" % (s["label"], sv))
                    if parts:
                        lines.append(" · ".join(parts))
                rows.append({"label": label, "value": lines, "answered": bool(lines), "list": True})
        if rows:
            out.append({"title": sec["title"], "rows": rows})
    return out
