"""
vmedical-agent — the team dashboard (Build #1).

Runs on the Mac Mini. The team signs in with Google, and (based on their role:
Super Admin / Spa Manager / Team Member) sees the after-hours phone-message
inbox. GoHighLevel's AI receptionist posts call transcripts to /webhook/ghl/call;
each one is filed into the Obsidian vault under the caller's number and shown in
the inbox for the team to mark "responded."

See SETUP-MACMINI.md for how to run it and connect Google + GoHighLevel.
"""

import json
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

import auth
import bmi as bmi_calc
import charlie
import charts
import config
import content as content_svc
import db
import email_monitor
import ghl
import granola
import health as health_svc
import health_forms
import inbox as inbox_svc
import mailer
import meetings as meetings_svc
import obsidian
import photos as photos_svc
import stockings
import reminders
import survey as survey_svc
import wordpress

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="vmedical-agent dashboard", version="4.89.0")
# Allow the Chrome extension (chrome-extension://<id>) to call the JSON API.
# Only extension origins get CORS; browser session routes are unaffected.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"chrome-extension://.*",
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=False,
)
app.add_middleware(SessionMiddleware, secret_key=config.SESSION_SECRET)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def _fmt_num(n) -> str:
    """Format a number with thousands separators for display (e.g. 12,340)."""
    try:
        f = float(n)
        return f"{int(f):,}" if f == int(f) else f"{f:,.1f}"
    except (TypeError, ValueError):
        return str(n)


# Make role/permission helpers available inside every template.
templates.env.globals.update(
    can=config.can, ROLE_LABELS=config.ROLE_LABELS, ROLES=config.ROLES, fmt=_fmt_num,
    ASSET_VER=app.version,  # cache-buster for /static/app.css & app.js
)


# --- Static / PWA files ------------------------------------------------------
@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    return FileResponse(STATIC_DIR / "manifest.webmanifest",
                        media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    # Served from root so its scope can control the whole app.
    return FileResponse(STATIC_DIR / "js" / "sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC_DIR / "icons" / "favicon.png", media_type="image/png")


@app.get("/offline", response_class=HTMLResponse, include_in_schema=False)
def offline(request: Request):
    # Neutral, auth-free page the service worker falls back to when offline.
    return templates.TemplateResponse("offline.html", {"request": request})


@app.on_event("startup")
def _startup() -> None:
    db.init_db()
    config.load_overrides(db.get_capability_overrides())   # admin menu permissions
    email_monitor.start_background()
    reminders.start_scheduler()   # delivers due appointment reminders in the background


def _ctx(request: Request, user: dict, **extra) -> dict:
    """Shared template context (adds nav data like the unread count)."""
    base = {
        "request": request,
        "user": user,
        "new_count": db.count_new_messages() + db.count_new_web_messages(),
        "meetings_pending": db.count_pending_meetings(),
        "inbox_count": db.count_inbox_attention(),
        "obsidian_ok": obsidian.is_configured(),
        "announcements": db.list_active_announcements(),
    }
    base.update(extra)
    return base


def _guard(request: Request, capability=None):
    """
    Returns (user, response). If response is not None, the route should return it
    (a redirect to login, or a 403 page). Otherwise user is the logged-in person.
    """
    user = auth.current_user(request)
    if not user:
        return None, RedirectResponse("/login", status_code=303)
    if capability and not config.can(user["role"], capability):
        return user, templates.TemplateResponse(
            "403.html", _ctx(request, user), status_code=403
        )
    return user, None


# --- Health ------------------------------------------------------------------
@app.get("/health")
def health():
    """Public probe for the external uptime monitor. Light checks only; returns
    HTTP 503 when something critical (database unreadable / disk full) is wrong,
    so a plain status-code monitor flags it. Stays 'ok' on minor warnings to
    avoid false alerts — those show on the /status page instead."""
    payload, ok = health_svc.basic_health()
    return JSONResponse(payload, status_code=200 if ok else 503)


@app.get("/status", response_class=HTMLResponse)
def status_page(request: Request):
    user, resp = _guard(request)
    if resp:
        return resp
    return templates.TemplateResponse(
        "status.html", _ctx(request, user, status=health_svc.full_status(),
                            app_version=app.version))


@app.get("/settings", response_class=HTMLResponse)
def settings_hub(request: Request):
    """One place that links to every configuration area. Each card is shown only
    if the signed-in user has the capability for it (checked in the template)."""
    user, resp = _guard(request)
    if resp:
        return resp
    return templates.TemplateResponse(
        "settings.html", _ctx(request, user, app_version=app.version,
                              lightspeed_on=config.lightspeed_enabled()))


@app.get("/admin/permissions", response_class=HTMLResponse)
def permissions_admin(request: Request):
    """Admin-only matrix to set which menu items / features each role can use."""
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    roles = [(r, config.ROLE_LABELS[r]) for r in config.ROLES]
    matrix = []
    for cap, label in config.FEATURE_CAPABILITIES:
        cells = []
        for role, _ in roles:
            cells.append({"role": role, "on": config.can(role, cap),
                          "locked": (role, cap) in config._PROTECTED})
        matrix.append({"cap": cap, "label": label, "cells": cells})
    return templates.TemplateResponse("permissions_admin.html", _ctx(
        request, user, roles=roles, matrix=matrix,
        flash=request.session.pop("perm_flash", None)))


@app.post("/admin/permissions")
async def permissions_save(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    form = await request.form()
    caps = [c for c, _ in config.FEATURE_CAPABILITIES]
    overrides = []
    for role in config.ROLES:
        for cap in caps:
            if (role, cap) in config._PROTECTED:
                continue
            desired = form.get(f"cap_{role}_{cap}") is not None
            if desired != config.default_can(role, cap):
                overrides.append((role, cap, desired))
    db.set_capability_overrides(overrides)
    config.load_overrides(db.get_capability_overrides())
    request.session["perm_flash"] = "Menu permissions saved."
    return RedirectResponse("/admin/permissions", status_code=303)


@app.get("/admin/announcements", response_class=HTMLResponse)
def announcements_admin(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    return templates.TemplateResponse("announcements_admin.html", _ctx(
        request, user, items=db.list_announcements(), today=date.today().isoformat(),
        colors=["blue", "amber", "green", "red", "grey"],
        flash=request.session.pop("announce_flash", None)))


@app.post("/admin/announcements")
def announcements_create(request: Request, message: str = Form(""), color: str = Form("blue"),
                         start_date: str = Form(""), end_date: str = Form("")):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    if not message.strip():
        request.session["announce_flash"] = {"ok": False, "msg": "Enter a message."}
        return RedirectResponse("/admin/announcements", status_code=303)
    db.create_announcement(message, color, start_date, end_date, created_by=user["email"])
    request.session["announce_flash"] = {"ok": True, "msg": "Notice posted."}
    return RedirectResponse("/admin/announcements", status_code=303)


@app.post("/admin/announcements/{aid:int}/toggle")
def announcements_toggle(request: Request, aid: int, active: str = Form("")):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    db.set_announcement_active(aid, bool(active))
    return RedirectResponse("/admin/announcements", status_code=303)


@app.post("/admin/announcements/{aid:int}/delete")
def announcements_delete(request: Request, aid: int):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    db.delete_announcement(aid)
    request.session["announce_flash"] = {"ok": True, "msg": "Notice deleted."}
    return RedirectResponse("/admin/announcements", status_code=303)


@app.get("/admin/order-emails", response_class=HTMLResponse)
def order_emails_admin(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    subj, body = _order_email_tmpl()
    return templates.TemplateResponse("order_emails_admin.html", _ctx(
        request, user, subject=subj, body=body, email_on=mailer.enabled(),
        my_email=user.get("email", ""), clinic=config.CLINIC_NAME,
        logo_url=_brand_logo_url(), has_logo=bool(db.get_setting("brand_logo_file")),
        flash=request.session.pop("order_email_flash", None)))


@app.post("/admin/order-emails")
def order_emails_save(request: Request, subject: str = Form(""), body: str = Form("")):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    db.set_setting("order_pickup_subject", (subject or "").strip() or DEFAULT_PICKUP_SUBJECT)
    db.set_setting("order_pickup_body", body or DEFAULT_PICKUP_BODY)
    request.session["order_email_flash"] = {"ok": True, "msg": "Pickup email template saved."}
    return RedirectResponse("/admin/order-emails", status_code=303)


_LOGO_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml"}


@app.post("/admin/order-emails/logo")
async def order_emails_logo(request: Request, logo: UploadFile = File(None)):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    import os as _os
    if not logo or not logo.filename:
        request.session["order_email_flash"] = {"ok": False, "msg": "Choose an image file."}
        return RedirectResponse("/admin/order-emails", status_code=303)
    ext = _os.path.splitext(logo.filename)[1].lower()
    if ext not in _LOGO_TYPES:
        request.session["order_email_flash"] = {"ok": False, "msg": "Use a PNG, JPG, WEBP, GIF or SVG."}
        return RedirectResponse("/admin/order-emails", status_code=303)
    data = await logo.read()
    if len(data) > 3_000_000:
        request.session["order_email_flash"] = {"ok": False, "msg": "Logo too large (max 3 MB)."}
        return RedirectResponse("/admin/order-emails", status_code=303)
    dest = photos_svc.root() / "brand"
    dest.mkdir(parents=True, exist_ok=True)
    # one canonical file per extension; record which one is current
    for old in dest.glob("logo.*"):
        try:
            old.unlink()
        except Exception:  # noqa: BLE001
            pass
    (dest / f"logo{ext}").write_bytes(data)
    db.set_setting("brand_logo_file", f"brand/logo{ext}")
    request.session["order_email_flash"] = {"ok": True, "msg": "Logo uploaded."}
    return RedirectResponse("/admin/order-emails", status_code=303)


@app.post("/admin/order-emails/logo/delete")
def order_emails_logo_delete(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    rel = db.get_setting("brand_logo_file")
    if rel:
        try:
            photos_svc.abs_path(rel).unlink()
        except Exception:  # noqa: BLE001
            pass
    db.set_setting("brand_logo_file", "")
    request.session["order_email_flash"] = {"ok": True, "msg": "Logo removed."}
    return RedirectResponse("/admin/order-emails", status_code=303)


@app.get("/brand/logo")
def brand_logo(request: Request):
    """Public (unauthenticated) clinic logo, so email clients can load it."""
    rel = db.get_setting("brand_logo_file")
    if not rel:
        return JSONResponse({"error": "no logo"}, status_code=404)
    try:
        path = photos_svc.abs_path(rel)
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "bad path"}, status_code=400)
    if not path.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    media = _LOGO_TYPES.get(path.suffix.lower(), "application/octet-stream")
    return FileResponse(str(path), media_type=media,
                        headers={"Cache-Control": "public, max-age=3600"})


@app.post("/admin/order-emails/test")
def order_emails_test(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    to = (user.get("email") or "").strip()
    if not mailer.enabled() or not to:
        request.session["order_email_flash"] = {"ok": False, "msg": "Email isn't configured, or your account has no email."}
        return RedirectResponse("/admin/order-emails", status_code=303)
    subj, body = _order_email_tmpl()
    sample_p = {"first_name": (user.get("name") or "there").split(" ")[0], "last_name": ""}
    sample_o = {"location": "Kentville"}
    subj = "[Test] " + _fill_order_tokens(subj, sample_p, sample_o)
    text = _fill_order_tokens(body, sample_p, sample_o)
    try:
        mailer.send_email(to, subj, text, from_addr=config.CLINIC_REPLY_FROM,
                          reply_to=config.CLINIC_REPLY_FROM, html=_brand_email_html(text))
        request.session["order_email_flash"] = {"ok": True, "msg": f"Test email sent to {to}."}
    except Exception as exc:  # noqa: BLE001
        request.session["order_email_flash"] = {"ok": False, "msg": f"Test failed: {exc}"}
    return RedirectResponse("/admin/order-emails", status_code=303)


# --- Auth --------------------------------------------------------------------
@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if auth.current_user(request):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "google_ok": auth.google_configured()},
    )


@app.get("/auth/google")
async def auth_google(request: Request):
    if not auth.google_configured():
        return RedirectResponse("/login", status_code=303)
    redirect_uri = f"{config.BASE_URL}/auth/callback"
    return await auth.oauth.google.authorize_redirect(request, redirect_uri)


@app.get("/auth/callback")
async def auth_callback(request: Request):
    try:
        token = await auth.oauth.google.authorize_access_token(request)
        userinfo = token.get("userinfo") or await auth.oauth.google.userinfo(token=token)
        user = auth.process_google_userinfo(dict(userinfo))
    except auth.LoginError as exc:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "google_ok": True, "error": str(exc)},
            status_code=403,
        )
    except Exception:  # noqa: BLE001
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "google_ok": True,
             "error": "Sign-in failed. Please try again."},
            status_code=400,
        )

    request.session["user"] = {"email": user["email"]}
    return RedirectResponse("/", status_code=303)


@app.post("/auth/password")
def auth_password(request: Request, email: str = Form(...), password: str = Form(...)):
    try:
        user = auth.authenticate_password(email, password)
    except auth.LoginError as exc:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "google_ok": auth.google_configured(), "error": str(exc)},
            status_code=401,
        )
    request.session["user"] = {"email": user["email"]}
    return RedirectResponse("/", status_code=303)


@app.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --- Dashboard ---------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    user, resp = _guard(request)
    if resp:
        return resp

    daily = db.messages_by_day(14)
    week_total = sum(d["total"] for d in daily[-7:])
    prev_week = sum(d["total"] for d in daily[-14:-7])
    status = db.status_breakdown()
    rate = round(status["responded"] / status["total"] * 100) if status["total"] else 0

    daily_bars = charts.bar_series([d["total"] for d in daily], [d["label"] for d in daily])
    status_donut = charts.donut_segments([
        ("Responded", status["responded"], "#7c8a73"),
        ("New", status["new"], "#d8ded2"),
    ])

    # Clinic widgets drawn from the newer features (shown to clinical staff).
    from datetime import date, timedelta
    clinic = {}
    if config.can(user["role"], "manage_patients"):
        cutoff = (date.today() - timedelta(weeks=INSURANCE_OVERDUE_WEEKS)).isoformat()
        fu = db.insurance_followup_summary(cutoff)
        overdue = db.list_insurance_claims(overdue_before=cutoff, limit=6)
        for c in overdue:
            try:
                c["weeks_out"] = (date.today() - date.fromisoformat((c["claim_date"] or "")[:10])).days // 7
            except ValueError:
                c["weeks_out"] = None
        clinic = {
            "followup": fu, "overdue": overdue,
            "patients": db.count_patients(),
            "pending_q": db.count_questionnaires_pending(),
            "pending_q_list": db.list_pending_questionnaires(5),
            "overdue_weeks": INSURANCE_OVERDUE_WEEKS,
        }

    return templates.TemplateResponse(
        "dashboard.html",
        _ctx(
            request, user,
            responded_count=status["responded"],
            week_total=week_total,
            rate_str=f"{rate}%",
            msg_trend={"change": week_total - prev_week},
            daily_bars=daily_bars,
            status_donut=status_donut,
            recent=db.list_messages()[:5],
            today=datetime.now().strftime("%A, %B %-d, %Y"),
            upcoming_appts=db.list_upcoming_appointments(5),
            upcoming_appts_count=db.count_upcoming_appointments(),
            fmt_appt=reminders.format_appt,
            clinic=clinic,
        ),
    )


# --- Social media metrics ----------------------------------------------------
def _resolve_social_range(range_key: str, start: str, end: str):
    """Turn the ?range/&start/&end query into (key, start_str, end_str, start_dt, end_dt, label)."""
    today = date.today()
    key = range_key if range_key in ("7", "30", "90", "custom") else "7"
    sd = ed = None
    if key == "custom":
        try:
            sd, ed = date.fromisoformat(start), date.fromisoformat(end)
            if ed < sd:
                sd, ed = ed, sd
        except (ValueError, TypeError):
            key = "7"
    if key != "custom":
        days = int(key)
        ed = today
        sd = today - timedelta(days=days - 1)
    start_dt = reminders.localize(datetime(sd.year, sd.month, sd.day, 0, 0, 0))
    end_dt = reminders.localize(datetime(ed.year, ed.month, ed.day, 23, 59, 59))
    if key == "custom":
        label = f"{sd.strftime('%b %-d, %Y')} – {ed.strftime('%b %-d, %Y')}"
    else:
        label = f"Last {key} days vs previous {key}"
    return key, sd.isoformat(), ed.isoformat(), start_dt, end_dt, label


@app.get("/social", response_class=HTMLResponse)
def social(request: Request, debug: int = 0, range: str = "7", start: str = "", end: str = ""):
    user, resp = _guard(request, "view_social")
    if resp:
        return resp
    range_key, r_start, r_end, start_dt, end_dt, label = _resolve_social_range(range, start, end)

    # Diagnostic dump (super admin only) — confirm GHL's response shapes and
    # whether the statistics endpoint honored the date range.
    if debug and config.can(user["role"], "manage_settings"):
        import json
        from fastapi.responses import PlainTextResponse
        if not config.ghl_social_enabled():
            return PlainTextResponse("GHL not configured (set GHL_API_TOKEN and GHL_LOCATIONS).")
        try:
            return PlainTextResponse(json.dumps(ghl.raw_debug(start=start_dt, end=end_dt), indent=2, default=str))
        except Exception as exc:  # noqa: BLE001
            return PlainTextResponse(f"ERROR: {exc}", status_code=500)

    data = None
    error = None
    if config.ghl_social_enabled():
        try:
            data = ghl.social_overview(start=start_dt, end=end_dt, window_label=label)
        except Exception as exc:  # noqa: BLE001
            error = str(exc)
    return templates.TemplateResponse(
        "social.html",
        _ctx(
            request,
            user,
            social=data,
            social_error=error,
            social_enabled=config.ghl_social_enabled(),
            range_key=range_key,
            range_start=r_start,
            range_end=r_end,
        ),
    )


# --- Appointment reminders ---------------------------------------------------
def _reminders_ctx(request: Request, user: dict, **extra) -> dict:
    return _ctx(
        request, user,
        appt_types=config.APPOINTMENT_TYPES,
        reminders_enabled=config.ghl_contacts_enabled(),
        send_enabled=(mailer.enabled() or config.ghl_contacts_enabled()),
        mapping_complete=reminders.mapping_complete(),
        fmt_appt=reminders.format_appt,
        clinic_tz=config.CLINIC_TIMEZONE,
        flash=request.session.pop("reminder_flash", None),
        **extra,
    )


@app.get("/reminders", response_class=HTMLResponse)
def reminders_page(request: Request):
    user, resp = _guard(request, "view_reminders")
    if resp:
        return resp
    return templates.TemplateResponse(
        "reminders.html",
        _reminders_ctx(request, user, appointments=db.list_appointments()),
    )


@app.post("/reminders")
async def reminders_create(request: Request):
    user, resp = _guard(request, "schedule_reminders")
    if resp:
        return resp
    f = await request.form()
    patient_id = (f.get("patient_id") or "").strip()
    name = (f.get("contact_name") or "").strip()
    email = (f.get("email") or "").strip()
    phone = (f.get("phone") or "").strip()
    # "Add a patient" path: create the record, then use it.
    if not patient_id and (f.get("np_last") or f.get("np_first")):
        pid = db.create_patient(
            first_name=(f.get("np_first") or "").strip(), last_name=(f.get("np_last") or "").strip(),
            email=(f.get("np_email") or "").strip(), phone=(f.get("np_phone") or "").strip(),
            created_by=user["email"])
        patient_id = str(pid)
    if patient_id:
        p = db.get_patient(int(patient_id))
        if p:
            name = name or f"{p.get('first_name','')} {p.get('last_name','')}".strip()
            email = email or (p.get("email") or "")
            phone = phone or (p.get("phone") or "")
    result = reminders.schedule(
        name=name, appt_at=(f.get("appt_at") or ""), type_key=(f.get("type_key") or ""),
        email=email, phone=phone, created_by=user["email"],
        patient_id=int(patient_id) if patient_id else None,
        email_subject=f.get("email_subject"), email_body=f.get("email_body"),
        sms_text=f.get("sms_text"), lead_days=f.get("lead_days"),
        review_days=f.get("review_days"), review_body=f.get("review_body"),
    )
    if result["ok"]:
        ch = result.get("channels", {})
        chans = " + ".join([c for c, on in (("email", ch.get("email")), ("text", ch.get("sms"))) if on]) or "no channel"
        msg = (f"Reminder scheduled for {name} — their “{result['label']}” {chans} reminder "
               f"will send around {reminders.format_appt(result['reminder_due_at'])}.")
        if result.get("warning"):
            msg += f" ⚠️ {result['warning']}"
        request.session["reminder_flash"] = {"ok": True, "msg": msg}
    else:
        request.session["reminder_flash"] = {"ok": False, "msg": result["error"]}
    return RedirectResponse("/reminders", status_code=303)


@app.post("/reminders/{appt_id:int}/cancel")
def reminders_cancel(request: Request, appt_id: int):
    user, resp = _guard(request, "schedule_reminders")
    if resp:
        return resp
    db.cancel_appointment(appt_id)
    request.session["reminder_flash"] = {"ok": True, "msg": "Reminder cancelled — it won't send."}
    return RedirectResponse("/reminders", status_code=303)


@app.get("/reminders/{appt_id:int}/edit", response_class=HTMLResponse)
def reminders_edit_page(request: Request, appt_id: int):
    user, resp = _guard(request, "schedule_reminders")
    if resp:
        return resp
    a = db.get_appointment(appt_id)
    if not a:
        return templates.TemplateResponse("403.html", _ctx(request, user), status_code=404)
    return templates.TemplateResponse("reminder_edit.html", _reminders_ctx(request, user, appt=a))


@app.post("/reminders/{appt_id:int}")
async def reminders_edit_save(request: Request, appt_id: int):
    user, resp = _guard(request, "schedule_reminders")
    if resp:
        return resp
    a = db.get_appointment(appt_id)
    if not a:
        return JSONResponse({"error": "not found"}, status_code=404)
    f = await request.form()
    appt_at = (f.get("appt_at") or a["appt_at"]).strip()
    try:
        local_dt = reminders.parse_appt_at(appt_at)
    except ValueError as exc:
        request.session["reminder_flash"] = {"ok": False, "msg": str(exc)}
        return RedirectResponse(f"/reminders/{appt_id}/edit", status_code=303)
    ld = int(f.get("lead_days") or a["lead_days"] or 3)
    rd = int(f.get("review_days") or 0)
    from datetime import timedelta as _td
    reminder_due = (local_dt - _td(days=ld)).strftime("%Y-%m-%dT%H:%M")
    review_due = (local_dt + _td(days=rd)).strftime("%Y-%m-%dT%H:%M") if rd > 0 else None
    fields = dict(appt_at=local_dt.strftime("%Y-%m-%dT%H:%M"), lead_days=ld,
                  email_subject=f.get("email_subject"), email_body=f.get("email_body"),
                  sms_text=f.get("sms_text"), reminder_due_at=reminder_due,
                  review_days=rd, review_body=f.get("review_body"), review_due_at=review_due)
    db.update_appointment(appt_id, **fields)
    # If it was already sent but we've moved it to the future, let it send again.
    if a.get("reminder_sent_at") and reminder_due > datetime.now().strftime("%Y-%m-%dT%H:%M"):
        db.clear_reminder_sent(appt_id)
    request.session["reminder_flash"] = {"ok": True, "msg": "Reminder updated."}
    return RedirectResponse("/reminders", status_code=303)


@app.get("/reminders/settings", response_class=HTMLResponse)
def reminders_settings(request: Request, debug: int = 0):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    # Diagnostic dump — confirm GHL's contact/workflow response shapes on connect.
    if debug:
        import json
        from fastapi.responses import PlainTextResponse
        if not config.ghl_contacts_enabled():
            return PlainTextResponse("GHL not configured (set GHL_API_TOKEN and a reminder location).")
        try:
            return PlainTextResponse(
                json.dumps(ghl.reminders_debug(config.reminder_location_id()), indent=2, default=str))
        except Exception as exc:  # noqa: BLE001
            return PlainTextResponse(f"ERROR: {exc}", status_code=500)
    workflows, calendars, wf_error = [], [], None
    if config.ghl_contacts_enabled():
        loc = config.reminder_location_id()
        try:
            workflows = ghl.list_workflows(loc)
        except Exception as exc:  # noqa: BLE001
            wf_error = str(exc)
        try:
            calendars = ghl.list_calendars(loc)
        except Exception:  # noqa: BLE001 - calendars are optional; ignore load errors
            calendars = []
    # Per-service message templates (editable wording; independent of GHL).
    saved = db.all_reminder_templates()
    msg_templates = []
    for key, label in config.APPOINTMENT_TYPES:
        t = reminders.template_for(key)          # saved-over-default, raw placeholders
        row = saved.get(key)
        msg_templates.append({
            "key": key, "label": label, "t": t,
            "customized": bool(row),
            "updated_at": (row or {}).get("updated_at", ""),
            "updated_by": (row or {}).get("updated_by", ""),
        })
    return templates.TemplateResponse(
        "reminders_settings.html",
        _reminders_ctx(request, user, workflows=workflows, calendars=calendars,
                       wf_error=wf_error, mapping=reminders.get_workflow_map(),
                       cal_mapping=reminders.get_calendar_map(),
                       msg_templates=msg_templates),
    )


@app.post("/reminders/templates")
async def reminders_template_save(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    form = await request.form()
    key = (form.get("type_key") or "").strip()
    valid = {k for k, _ in config.APPOINTMENT_TYPES}
    if key not in valid:
        request.session["reminder_flash"] = {"ok": False, "msg": "Unknown appointment type."}
        return RedirectResponse("/reminders/settings", status_code=303)
    label = config.APPOINTMENT_TYPE_LABELS.get(key, key)
    if (form.get("action") or "").strip() == "reset":
        db.delete_reminder_template(key)
        request.session["reminder_flash"] = {"ok": True, "msg": f"“{label}” reset to the default wording."}
        return RedirectResponse("/reminders/settings", status_code=303)

    def _int(name: str, default: int) -> int:
        try:
            return max(0, min(60, int((form.get(name) or "").strip() or default)))
        except (TypeError, ValueError):
            return default
    db.save_reminder_template(
        type_key=key,
        lead_days=_int("lead_days", 3),
        email_subject=(form.get("email_subject") or "").strip(),
        email_body=(form.get("email_body") or "").strip(),
        sms_text=(form.get("sms_text") or "").strip(),
        review_days=_int("review_days", 0),
        review_body=(form.get("review_body") or "").strip(),
        updated_by=user["email"],
    )
    request.session["reminder_flash"] = {"ok": True, "msg": f"“{label}” reminder wording saved."}
    return RedirectResponse("/reminders/settings", status_code=303)


@app.post("/reminders/settings")
async def reminders_settings_save(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    form = await request.form()
    # Build name lookups so we can store each workflow/calendar's display name too.
    wf_names: dict[str, str] = {}
    cal_names: dict[str, str] = {}
    if config.ghl_contacts_enabled():
        loc = config.reminder_location_id()
        try:
            wf_names = {w["id"]: w["name"] for w in ghl.list_workflows(loc)}
        except Exception:  # noqa: BLE001
            wf_names = {}
        try:
            cal_names = {c["id"]: c["name"] for c in ghl.list_calendars(loc)}
        except Exception:  # noqa: BLE001
            cal_names = {}
    for key, _label in config.APPOINTMENT_TYPES:
        wid = (form.get(f"wf_{key}") or "").strip()
        reminders.set_workflow_map(key, wid, wf_names.get(wid, ""))
        cid = (form.get(f"cal_{key}") or "").strip()
        reminders.set_calendar_map(key, cid, cal_names.get(cid, ""))
    request.session["reminder_flash"] = {"ok": True, "msg": "Workflow &amp; calendar mapping saved."}
    return RedirectResponse("/reminders/settings", status_code=303)


# --- JSON API (browser session OR X-API-Key) — for the future Chrome extension
def _api_authorized(request: Request) -> Optional[str]:
    """Returns the actor's email if authorized, else None."""
    user = auth.current_user(request)
    if user:
        return user["email"]
    key = request.headers.get("x-api-key", "")
    if config.DASHBOARD_API_KEY and key == config.DASHBOARD_API_KEY:
        return "api-key"
    return None


@app.get("/api/contacts/search")
def api_contacts_search(request: Request, q: str = ""):
    actor = _api_authorized(request)
    if not actor:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if not config.ghl_contacts_enabled():
        return JSONResponse({"error": "GoHighLevel not configured"}, status_code=503)
    if len((q or "").strip()) < 2:
        return {"contacts": []}
    try:
        return {"contacts": ghl.search_contacts(config.reminder_location_id(), q)}
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=502)


@app.post("/api/reminders")
async def api_reminders_create(request: Request):
    actor = _api_authorized(request)
    if not actor:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "expected JSON"}, status_code=400)
    # Attribute to the signed-in staffer when the extension sends it; otherwise
    # fall back to the authorizing actor (session email, or "api-key").
    staff = (body.get("staff") or "").strip()
    result = reminders.schedule(
        name=body.get("contact_name") or body.get("name") or "",
        appt_at=body.get("appt_at") or "",
        type_key=body.get("type_key") or "",
        email=body.get("email") or "",
        phone=body.get("phone") or "",
        created_by=staff or actor,
        patient_id=body.get("patient_id"),
        email_subject=body.get("email_subject"), email_body=body.get("email_body"),
        sms_text=body.get("sms_text"), lead_days=body.get("lead_days"),
        review_days=body.get("review_days"), review_body=body.get("review_body"),
    )
    return JSONResponse(result, status_code=200 if result["ok"] else 400)


@app.get("/api/appointment-types")
def api_appointment_types(request: Request):
    if not _api_authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return {"types": [{"key": k, "label": l} for k, l in config.APPOINTMENT_TYPES]}


@app.get("/api/reminder-content")
def api_reminder_content(request: Request, type_key: str, name: str = "", appt_at: str = ""):
    """The editable reminder content for a type, with placeholders filled in —
    used to pre-fill the schedule form (dashboard + Chrome extension)."""
    if not _api_authorized(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        local_dt = reminders.parse_appt_at(appt_at) if appt_at else datetime.now()
    except Exception:  # noqa: BLE001
        local_dt = datetime.now()
    return reminders.render_content(type_key, name, local_dt)


@app.post("/api/patients")
async def api_patients_create(request: Request):
    """Create a local patient from the extension's 'Add patient' path."""
    actor = _api_authorized(request)
    if not actor:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "expected JSON"}, status_code=400)
    first = (body.get("first_name") or "").strip()
    last = (body.get("last_name") or "").strip()
    if not (first or last):
        return JSONResponse({"error": "A first or last name is required."}, status_code=400)
    pid = db.create_patient(first_name=first, last_name=last,
                            email=(body.get("email") or "").strip(),
                            phone=(body.get("phone") or "").strip(),
                            dob=(body.get("dob") or "").strip(), created_by=actor)
    return {"ok": True, "patient": db.get_patient(pid)}


# --- Client records ----------------------------------------------------------
@app.get("/clients", response_class=HTMLResponse)
def clients_page(request: Request):
    user, resp = _guard(request, "view_clients")
    if resp:
        return resp
    return templates.TemplateResponse(
        "clients.html",
        _ctx(request, user,
             clients=db.list_client_summaries(),
             fmt_appt=reminders.format_appt,
             search_enabled=config.ghl_contacts_enabled(),
             flash=request.session.pop("clients_flash", None)),
    )


@app.post("/clients/new")
def client_create(
    request: Request,
    first_name: str = Form(""),
    last_name: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    address1: str = Form(""),
    city: str = Form(""),
    state: str = Form(""),
    postal_code: str = Form(""),
):
    user, resp = _guard(request, "view_clients")
    if resp:
        return resp
    name = f"{first_name.strip()} {last_name.strip()}".strip()
    if not name:
        request.session["clients_flash"] = {"ok": False, "msg": "Enter a first or last name."}
        return RedirectResponse("/clients", status_code=303)
    if not email.strip() and not phone.strip():
        request.session["clients_flash"] = {"ok": False, "msg": "Enter an email or phone number."}
        return RedirectResponse("/clients", status_code=303)
    if not config.ghl_contacts_enabled():
        request.session["clients_flash"] = {"ok": False, "msg": "GoHighLevel isn't connected yet."}
        return RedirectResponse("/clients", status_code=303)
    try:
        result = ghl.create_contact(config.reminder_location_id(), {
            "firstName": first_name, "lastName": last_name, "email": email, "phone": phone,
            "address1": address1, "city": city, "state": state, "postalCode": postal_code,
        })
        request.session["client_flash"] = {
            "ok": True,
            "msg": f"{name} added." if result.get("new") else f"{name} already existed — opened their record.",
        }
        return RedirectResponse(f"/clients/{result['id']}", status_code=303)
    except Exception as exc:  # noqa: BLE001
        request.session["clients_flash"] = {"ok": False, "msg": f"Couldn't add contact: {exc}"}
        return RedirectResponse("/clients", status_code=303)


@app.get("/clients/{contact_id}", response_class=HTMLResponse)
def client_detail(request: Request, contact_id: str, debug: int = 0):
    user, resp = _guard(request, "view_clients")
    if resp:
        return resp
    if debug and config.can(user["role"], "manage_settings"):
        import json
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(json.dumps(ghl.clients_debug(contact_id), indent=2, default=str))

    contact, notes, ghl_appts, errors = None, [], [], {}
    if config.ghl_contacts_enabled():
        try:
            contact = ghl.get_contact(contact_id)
        except Exception as exc:  # noqa: BLE001
            errors["contact"] = str(exc)
        try:
            notes = ghl.list_contact_notes(contact_id)
        except Exception as exc:  # noqa: BLE001
            errors["notes"] = str(exc)
        try:
            ghl_appts = ghl.get_contact_appointments(contact_id)
        except Exception as exc:  # noqa: BLE001
            errors["appointments"] = str(exc)

    # Local records woven in: our scheduled reminders + after-hours calls.
    phone = (contact or {}).get("phone", "")
    email = (contact or {}).get("email", "")
    local_appts = db.list_appointments_for(ghl_contact_id=contact_id, email=email, phone=phone)
    calls = db.list_messages_for_phone(phone) if phone else []
    linked_patient = db.get_patient_by_ghl(contact_id)

    return templates.TemplateResponse(
        "client_detail.html",
        _ctx(request, user,
             contact_id=contact_id, contact=contact, notes=notes,
             ghl_appts=ghl_appts, local_appts=local_appts, calls=calls,
             linked_patient=linked_patient,
             errors=errors, fmt_appt=reminders.format_appt, fmt_dt=reminders.format_iso,
             ghl_enabled=config.ghl_contacts_enabled(),
             charlie_text_enabled=(config.charlie_conversations_enabled()
                                   and config.can(user["role"], "use_inbox")),
             flash=request.session.pop("client_flash", None)),
    )


# --- Contacts: canonical path aliases (the section is labelled "Contacts") ----
@app.get("/contacts")
def contacts_alias(request: Request):
    return RedirectResponse("/clients", status_code=307)


@app.get("/contacts/{contact_id}")
def contact_alias(request: Request, contact_id: str):
    return RedirectResponse(f"/clients/{contact_id}", status_code=307)


# --- Convert a contact into a local patient record ---------------------------
@app.post("/patients/convert")
def patients_convert(request: Request, contact_id: str = Form(...),
                     first_name: str = Form(""), last_name: str = Form(""),
                     email: str = Form(""), phone: str = Form("")):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    existing = db.get_patient_by_ghl(contact_id)
    if existing:
        request.session["patients_flash"] = {"ok": True, "msg": "This contact is already a patient — opened their record."}
        return RedirectResponse(f"/patients/{existing['id']}", status_code=303)
    pid = db.create_patient(first_name, last_name, email, phone,
                            ghl_contact_id=contact_id, created_by=user["email"])
    request.session["patients_flash"] = {"ok": True,
        "msg": f"Patient record created from contact{(' — ' + (first_name + ' ' + last_name).strip()) if (first_name or last_name) else ''}."}
    return RedirectResponse(f"/patients/{pid}", status_code=303)


@app.post("/clients/{contact_id}/edit")
def client_edit(
    request: Request,
    contact_id: str,
    first_name: str = Form(""),
    last_name: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    address1: str = Form(""),
    city: str = Form(""),
    state: str = Form(""),
    postal_code: str = Form(""),
):
    user, resp = _guard(request, "view_clients")
    if resp:
        return resp
    fields = {
        "firstName": first_name.strip(),
        "lastName": last_name.strip(),
        "email": email.strip(),
        "phone": phone.strip(),
        "address1": address1.strip(),
        "city": city.strip(),
        "state": state.strip(),
        "postalCode": postal_code.strip(),
    }
    try:
        ghl.update_contact(contact_id, fields)
        request.session["client_flash"] = {"ok": True, "msg": "Contact details updated."}
    except Exception as exc:  # noqa: BLE001
        request.session["client_flash"] = {"ok": False, "msg": f"Couldn't update contact: {exc}"}
    return RedirectResponse(f"/clients/{contact_id}", status_code=303)


@app.post("/clients/{contact_id}/charlie-text")
def client_charlie_text(request: Request, contact_id: str, instruction: str = Form(...)):
    user, resp = _guard(request, "use_inbox")
    if resp:
        return resp
    name = phone = email = None
    try:
        c = ghl.get_contact(contact_id)
        name, phone, email = c.get("name"), c.get("phone"), c.get("email")
    except Exception as exc:  # noqa: BLE001
        request.session["client_flash"] = {"ok": False, "msg": f"Couldn't load contact: {exc}"}
        return RedirectResponse(f"/clients/{contact_id}", status_code=303)
    result = inbox_svc.start_draft(instruction, actor=user["email"], contact_id=contact_id,
                                   name=name, phone=phone, email=email)
    if result["ok"]:
        msg = (f"{config.CHARLIE_NAME} drafted a text — review and send it in the Inbox."
               if result["outcome"] == "draft"
               else f"{config.CHARLIE_NAME} needs a hand with this one — see the Inbox.")
        for w in result.get("warnings", []):
            msg += f" ⚠️ {w}"
        request.session["inbox_flash"] = {"ok": True, "msg": msg}
        return RedirectResponse("/inbox", status_code=303)
    request.session["client_flash"] = {"ok": False, "msg": result["error"]}
    return RedirectResponse(f"/clients/{contact_id}", status_code=303)


@app.post("/clients/{contact_id}/note")
def client_add_note(request: Request, contact_id: str, body: str = Form(...)):
    user, resp = _guard(request, "view_clients")
    if resp:
        return resp
    text = (body or "").strip()
    if not text:
        request.session["client_flash"] = {"ok": False, "msg": "Note was empty — nothing added."}
    else:
        try:
            ghl.add_contact_note(contact_id, text)
            request.session["client_flash"] = {"ok": True, "msg": "Note added to GoHighLevel."}
        except Exception as exc:  # noqa: BLE001
            request.session["client_flash"] = {"ok": False, "msg": f"Couldn't add note: {exc}"}
    return RedirectResponse(f"/clients/{contact_id}", status_code=303)


# --- Inbox (Charlie's conversations) -----------------------------------------
@app.get("/inbox", response_class=HTMLResponse)
def inbox_page(request: Request, debug: int = 0):
    user, resp = _guard(request, "use_inbox")
    if resp:
        return resp
    if debug and config.can(user["role"], "manage_settings"):
        import json
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(json.dumps({
            "conversations_enabled": config.charlie_conversations_enabled(),
            "charlie_enabled": charlie.enabled(),
            "ghl_contacts_enabled": config.ghl_contacts_enabled(),
            "email_send_enabled": config.email_send_enabled(),
            "escalation_email": config.INBOX_ESCALATION_EMAIL,
            "webhook_secret_set": bool(config.GHL_WEBHOOK_SECRET),
            "open_needing_attention": db.count_inbox_attention(),
            "last_inbound_webhook": db.get_setting("inbox_last_webhook"),
        }, indent=2, default=str))
    return templates.TemplateResponse(
        "inbox.html",
        _ctx(request, user,
             charlie_name=config.CHARLIE_NAME,
             conversations_enabled=config.charlie_conversations_enabled(),
             open_convos=db.list_inbox(status="open"),
             closed_convos=db.list_inbox(status="closed", limit=25),
             fmt_dt=reminders.format_iso,
             flash=request.session.pop("inbox_flash", None)),
    )


@app.post("/inbox/{convo_id}/send")
def inbox_send(request: Request, convo_id: int, body: str = Form(...)):
    user, resp = _guard(request, "use_inbox")
    if resp:
        return resp
    result = inbox_svc.send_reply(convo_id, body, actor=user["email"])
    request.session["inbox_flash"] = ({"ok": True, "msg": f"Reply sent by {config.CHARLIE_NAME}."}
                                      if result["ok"]
                                      else {"ok": False, "msg": result["error"]})
    return RedirectResponse("/inbox", status_code=303)


@app.post("/inbox/{convo_id}/direct")
def inbox_direct(request: Request, convo_id: int, direction: str = Form(...)):
    user, resp = _guard(request, "use_inbox")
    if resp:
        return resp
    result = inbox_svc.direct(convo_id, direction, actor=user["email"])
    if result["ok"]:
        msg = (f"{config.CHARLIE_NAME} drafted a new reply — review and send it below."
               if result["outcome"] == "draft"
               else f"{config.CHARLIE_NAME} still needs a hand on this one.")
        for w in result.get("warnings", []):
            msg += f" ⚠️ {w}"
        request.session["inbox_flash"] = {"ok": True, "msg": msg}
    else:
        request.session["inbox_flash"] = {"ok": False, "msg": result["error"]}
    return RedirectResponse("/inbox", status_code=303)


@app.post("/inbox/{convo_id}/takeover")
def inbox_takeover(request: Request, convo_id: int):
    user, resp = _guard(request, "use_inbox")
    if resp:
        return resp
    inbox_svc.take_over(convo_id, actor=user["email"])
    request.session["inbox_flash"] = {"ok": True, "msg": "You've taken this over — "
                                      f"{config.CHARLIE_NAME} will step back and it's closed."}
    return RedirectResponse("/inbox", status_code=303)


@app.post("/webhook/ghl/inbound")
async def ghl_inbound_webhook(request: Request):
    """
    GoHighLevel posts an inbound text (a contact's reply) here. Protect with the
    shared secret (?secret=… or X-Webhook-Secret). Field names vary by GHL setup,
    so we match the common ones. Charlie drafts a reply or hands off to the Inbox;
    nothing is sent to the contact without a team member's click.
    """
    if config.GHL_WEBHOOK_SECRET:
        provided = request.query_params.get("secret") or request.headers.get("x-webhook-secret", "")
        if provided != config.GHL_WEBHOOK_SECRET:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "expected JSON"}, status_code=400)

    # Only act on inbound messages (ignore our own outbound echoes if GHL sends them).
    direction = str(_field(payload, "direction", "type", "messageType") or "").lower()
    if direction and ("out" in direction):
        return {"status": "ignored_outbound"}

    phone = _field(payload, "phone", "from", "CallFrom", "contact_phone", "number")
    text = _field(payload, "message", "body", "text", "messageBody", "sms") or ""
    contact_id = _field(payload, "contact_id", "contactId", "contactID")
    name = _field(payload, "full_name", "contact_name", "name")
    if not name:
        name = f"{_field(payload, 'first_name') or ''} {_field(payload, 'last_name') or ''}".strip() or None
    email = _field(payload, "email", "contact_email")

    # Stash the raw payload (redacted) so /inbox?debug=1 can confirm the shape.
    try:
        import json as _json
        db.set_setting("inbox_last_webhook", _json.dumps(granola._redact(payload))[:4000])
    except Exception:  # noqa: BLE001
        pass

    if not (phone or contact_id) or not str(text).strip():
        return JSONResponse({"status": "ignored_incomplete"}, status_code=200)

    out = inbox_svc.handle_inbound(phone=str(phone) if phone else None, text=str(text),
                                   contact_id=str(contact_id) if contact_id else None,
                                   name=name, email=email)
    return {"status": "ok", "convo_id": out.get("convo_id"), "outcome": out.get("outcome")}


@app.post("/webhook/website/contact")
async def website_contact_webhook(request: Request):
    """
    The Valley Medical website POSTs a contact-form submission here. Protect with
    the shared secret (?secret=… or X-Webhook-Secret). Field names are matched
    forgivingly. A honeypot field ('hp'/'website'/'url') that arrives filled is
    treated as spam and silently accepted-but-dropped. Stores the enquiry into the
    Messages inbox and emails a heads-up to the clinic.
    """
    if config.WEBSITE_WEBHOOK_SECRET:
        provided = request.query_params.get("secret") or request.headers.get("x-webhook-secret", "")
        if provided != config.WEBSITE_WEBHOOK_SECRET:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "expected JSON"}, status_code=400)

    # Honeypot: a real person leaves these empty; a bot fills them. Pretend success.
    honeypot = _field(payload, "hp", "website", "url", "_gotcha")
    if honeypot not in (None, ""):
        return {"status": "ok"}  # drop silently

    name = _field(payload, "name", "full_name", "fullName")
    if not name:
        name = f"{_field(payload, 'first_name') or ''} {_field(payload, 'last_name') or ''}".strip() or None
    email = _field(payload, "email", "email_address", "emailAddress")
    phone = _field(payload, "phone", "phone_number", "tel")
    subject = _field(payload, "subject", "topic", "reason")
    message = _field(payload, "message", "comments", "body", "enquiry", "inquiry", "notes")
    page = _field(payload, "page", "source_page", "url_path", "form")

    # Stash the raw payload (redacted) so /messages?debug=1 can confirm the shape.
    try:
        import json as _json
        db.set_setting("web_contact_last_webhook", _json.dumps(granola._redact(payload))[:4000])
    except Exception:  # noqa: BLE001
        pass

    message = (str(message).strip() if message else "")
    if not message and not (name or email or phone):
        return JSONResponse({"status": "ignored_incomplete"}, status_code=200)
    if not message:
        message = "(no message text was provided)"

    # Dedupe a retry/double-submit: an explicit id if the site sends one, else a
    # hash of the meaningful fields.
    import hashlib
    explicit_id = _field(payload, "id", "submission_id", "submissionId")
    basis = str(explicit_id) if explicit_id else "|".join(
        str(x or "") for x in (name, email, phone, subject, message, page))
    dedupe_key = hashlib.sha256(basis.encode("utf-8")).hexdigest()

    new_id = db.add_web_message(
        name=(str(name).strip() if name else None),
        email=(str(email).strip() if email else None),
        phone=(str(phone).strip() if phone else None),
        subject=(str(subject).strip() if subject else None),
        message=message,
        page=(str(page).strip() if page else None),
        dedupe_key=dedupe_key,
    )
    if new_id is None:
        return {"status": "duplicate_ignored"}

    # Heads-up email to the clinic. Never let a mail hiccup fail the webhook.
    notify_to = config.WEBSITE_NOTIFY_EMAIL or config.INBOX_ESCALATION_EMAIL
    if notify_to and mailer.enabled():
        who = (str(name).strip() if name else None) or (str(email).strip() if email else None) or "Website visitor"
        lines = [f"New website enquiry from {who}.", ""]
        if name:    lines.append(f"Name:    {str(name).strip()}")
        if email:   lines.append(f"Email:   {str(email).strip()}")
        if phone:   lines.append(f"Phone:   {str(phone).strip()}")
        if subject: lines.append(f"Subject: {str(subject).strip()}")
        if page:    lines.append(f"Page:    {str(page).strip()}")
        lines += ["", "Message:", message, "",
                  "See it in the dashboard under Messages."]
        try:
            mailer.send_email(notify_to, f"New website enquiry from {who}", "\n".join(lines))
        except Exception:  # noqa: BLE001 - notification is best-effort
            pass

    return {"status": "ok", "id": new_id}


# --- Meetings (Granola notes: client consults + team meetings) ---------------
@app.get("/meetings", response_class=HTMLResponse)
def meetings_page(request: Request, debug: int = 0):
    user, resp = _guard(request, "view_meetings")
    if resp:
        return resp
    if debug and config.can(user["role"], "manage_settings"):
        import json
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(json.dumps(granola.debug(), indent=2, default=str))
    return templates.TemplateResponse(
        "meetings.html",
        _ctx(request, user,
             granola_ok=config.granola_enabled(),
             can_manage=config.can(user["role"], "manage_meetings"),
             search_enabled=config.ghl_contacts_enabled(),
             pending=db.list_meetings(category="client", status="pending"),
             confirmed=db.list_meetings(category="client", status="confirmed", limit=50),
             team=db.list_meetings(category="team", limit=50),
             fmt_dt=reminders.format_iso,
             flash=request.session.pop("meetings_flash", None)),
    )


@app.post("/meetings/sync")
def meetings_sync(request: Request):
    user, resp = _guard(request, "manage_meetings")
    if resp:
        return resp
    result = meetings_svc.sync()
    if result["ok"]:
        msg = (f"Synced Granola — {result['new_client']} new consult(s) in the queue, "
               f"{result['new_team']} new team meeting(s) filed.")
        if not result["new_client"] and not result["new_team"]:
            msg = "Synced Granola — nothing new since last time."
        for w in result.get("warnings", []):
            msg += f" ⚠️ {w}"
        request.session["meetings_flash"] = {"ok": True, "msg": msg}
    else:
        request.session["meetings_flash"] = {"ok": False, "msg": result["error"]}
    return RedirectResponse("/meetings", status_code=303)


@app.post("/meetings/{meeting_id}/confirm")
def meetings_confirm(
    request: Request,
    meeting_id: int,
    contact_id: str = Form(""),
    name: str = Form(""),
    phone: str = Form(""),
    email: str = Form(""),
):
    user, resp = _guard(request, "manage_meetings")
    if resp:
        return resp
    result = meetings_svc.confirm(
        meeting_id, actor=user["email"], contact_id=contact_id,
        name=name, phone=phone, email=email,
    )
    if result["ok"]:
        msg = (f"Consult filed to {result['client_name']}'s record — note added to "
               "GoHighLevel and transcript saved for Charlie.")
        for w in result.get("warnings", []):
            msg += f" ⚠️ {w}"
        request.session["meetings_flash"] = {"ok": True, "msg": msg}
    else:
        request.session["meetings_flash"] = {"ok": False, "msg": result["error"]}
    return RedirectResponse("/meetings", status_code=303)


@app.post("/meetings/{meeting_id}/dismiss")
def meetings_dismiss(request: Request, meeting_id: int):
    user, resp = _guard(request, "manage_meetings")
    if resp:
        return resp
    db.dismiss_meeting(meeting_id, by=user["email"])
    request.session["meetings_flash"] = {"ok": True, "msg": "Consult dismissed from the queue."}
    return RedirectResponse("/meetings", status_code=303)


# --- Ask Charlie (AI assistant) ----------------------------------------------
@app.get("/charlie", response_class=HTMLResponse)
def charlie_page(request: Request, debug: int = 0):
    user, resp = _guard(request, "use_charlie")
    if resp:
        return resp
    if debug and config.can(user["role"], "manage_settings"):
        import json
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(json.dumps(charlie.debug(), indent=2, default=str))
    return templates.TemplateResponse(
        "charlie.html",
        _ctx(request, user,
             charlie_name=config.CHARLIE_NAME,
             charlie_enabled=charlie.enabled(),
             obsidian_ok=obsidian.is_configured(),
             brain_ready=charlie.brain_ready(),
             history=db.list_charlie_messages(user["email"]),
             pending_action=db.latest_pending_action(user["email"]),
             pending_learnings=db.count_pending_learnings(),
             can_review_learnings=config.can(user["role"], "manage_knowledge"),
             error=request.session.pop("charlie_error", None),
             flash=request.session.pop("charlie_flash", None)),
    )


# --- Charlie self-learning: review-then-learn --------------------------------
def _learning_title(body: str) -> str:
    first = (body or "").strip().splitlines()[0] if (body or "").strip() else "Learning"
    first = first.lstrip("# ").strip()
    words = first.split()
    return (" ".join(words[:9]) + ("…" if len(words) > 9 else "")) or "Learning"


@app.post("/charlie/teach")
def charlie_teach(request: Request, body: str = Form(...), scope: str = Form("public"),
                  source: str = Form("manual"), context: str = Form("")):
    user, resp = _guard(request, "use_charlie")
    if resp:
        return resp
    text = (body or "").strip()
    if not text:
        request.session["charlie_flash"] = {"ok": False, "msg": "Write what Charlie should learn first."}
        return RedirectResponse("/charlie", status_code=303)
    want_scope = "public" if scope == "public" else "internal"
    pii = charlie.scan_pii(text + " " + (context or ""))
    pii_note = ""
    if pii and want_scope == "public":
        want_scope = "internal"
        pii_note = "Looks like it contains " + ", ".join(sorted(set(pii))) + " — routed to internal-only."
    db.add_learning(text, scope=want_scope, source=source, title=_learning_title(text),
                    context=context, pii_note=pii_note, created_by=user["email"])
    msg = "Added to Charlie's learning queue for review."
    if pii_note:
        msg += " " + pii_note
    request.session["charlie_flash"] = {"ok": True, "msg": msg}
    return RedirectResponse("/charlie/learnings", status_code=303)


@app.get("/charlie/learnings", response_class=HTMLResponse)
def charlie_learnings(request: Request):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    return templates.TemplateResponse(
        "charlie_learnings.html",
        _ctx(request, user,
             pending=db.list_learnings(status="pending"),
             recent=db.list_learnings(status="approved", limit=20)
                    + db.list_learnings(status="rejected", limit=10),
             public_mem=obsidian.list_memory("public"),
             internal_mem=obsidian.list_memory("internal"),
             vault_ok=obsidian.is_configured(),
             flash=request.session.pop("charlie_flash", None)),
    )


@app.post("/charlie/learnings/{learning_id}/approve")
def charlie_learning_approve(request: Request, learning_id: int, scope: str = Form(""),
                             title: str = Form(""), body: str = Form("")):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    L = db.get_learning(learning_id)
    if not L or L["status"] != "pending":
        request.session["charlie_flash"] = {"ok": False, "msg": "That learning is no longer pending."}
        return RedirectResponse("/charlie/learnings", status_code=303)
    if not obsidian.is_configured():
        request.session["charlie_flash"] = {"ok": False, "msg": "The Obsidian vault isn't set up."}
        return RedirectResponse("/charlie/learnings", status_code=303)
    final_scope = "public" if scope == "public" else ("internal" if scope == "internal" else L["scope"])
    final_body = (body or "").strip() or L["body"]
    final_title = (title or "").strip() or L["title"] or _learning_title(final_body)

    if final_scope == "public":
        pii = charlie.scan_pii(final_body)
        if pii:
            request.session["charlie_flash"] = {"ok": False,
                "msg": ("Can't approve to PUBLIC memory — it contains " + ", ".join(sorted(set(pii)))
                        + ". Approve it as Internal, or edit out the personal details first.")}
            return RedirectResponse("/charlie/learnings", status_code=303)

    stamp = datetime.now().strftime("%Y-%m-%d")
    note = (f"{final_body.strip()}\n\n---\n"
            f"_Charlie memory · {final_scope} · learned from {L.get('source') or 'manual'} · "
            f"proposed by {L.get('created_by') or 'team'} · approved by {user['email']} on {stamp}._\n")
    fname = obsidian.write_memory(final_scope, final_title, note)
    db.decide_learning(learning_id, "approved", user["email"], note_file=fname or "", scope=final_scope)
    request.session["charlie_flash"] = {"ok": True,
        "msg": f"Learned ✓ Added to {final_scope} memory as “{fname}”. Charlie uses it on its next answer."}
    return RedirectResponse("/charlie/learnings", status_code=303)


@app.post("/charlie/learnings/{learning_id}/reject")
def charlie_learning_reject(request: Request, learning_id: int):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    db.decide_learning(learning_id, "rejected", user["email"])
    request.session["charlie_flash"] = {"ok": True, "msg": "Dismissed — Charlie won't learn that."}
    return RedirectResponse("/charlie/learnings", status_code=303)


@app.post("/charlie/learnings/{learning_id}/delete")
def charlie_learning_delete(request: Request, learning_id: int):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    db.delete_learning(learning_id)
    request.session["charlie_flash"] = {"ok": True, "msg": "Removed from the list."}
    return RedirectResponse("/charlie/learnings", status_code=303)


@app.post("/charlie/setup-brain")
def charlie_setup_brain(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    result = charlie.setup_brain()
    if result["ok"]:
        made = result["created"]
        msg = (f"Charlie's brain is ready in Obsidian at {result['brain']}. "
               + (f"Created: {', '.join(made)}." if made else "Everything was already in place."))
        request.session["charlie_flash"] = {"ok": True, "msg": msg}
    else:
        request.session["charlie_flash"] = {"ok": False, "msg": result["error"]}
    return RedirectResponse("/charlie", status_code=303)


@app.post("/charlie/ask")
def charlie_ask(request: Request, question: str = Form(...)):
    user, resp = _guard(request, "use_charlie")
    if resp:
        return resp
    q = (question or "").strip()
    if q:
        history = db.list_charlie_messages(user["email"])
        db.add_charlie_message(user["email"], "user", q)
        result = charlie.ask(q, history)
        if result["ok"]:
            db.add_charlie_message(user["email"], "charlie", result["answer"])
            action = result.get("action")
            if action:
                db.add_charlie_action(
                    user["email"], channel=action["channel"], recipient=action["to"],
                    body=action["body"], subject=action.get("subject"))
        else:
            request.session["charlie_error"] = result["error"]
    return RedirectResponse("/charlie", status_code=303)


@app.post("/charlie/action/{action_id}/send")
def charlie_action_send(
    request: Request,
    action_id: int,
    recipient: str = Form(...),
    subject: str = Form(""),
    body: str = Form(...),
):
    user, resp = _guard(request, "use_charlie")
    if resp:
        return resp
    action = db.get_charlie_action(action_id)
    if not action or action["user_email"] != user["email"].lower() or action["status"] != "pending":
        return RedirectResponse("/charlie", status_code=303)

    recipient, subject, body = recipient.strip(), subject.strip(), body.strip()
    try:
        if not recipient:
            raise ValueError("Add a recipient before sending.")
        if action["channel"] == "email":
            mailer.send_email(recipient, subject, body)
            note = f"✅ Sent the email to {recipient}."
        else:  # sms via GHL — resolve the phone to a contact, then send
            contact_id = action["contact_id"]
            if not contact_id:
                contact = ghl.upsert_contact(config.reminder_location_id(), name=recipient, phone=recipient)
                contact_id = contact["id"]
            ghl.send_sms(contact_id, body)
            note = f"✅ Sent the text to {recipient}."
            # Track the thread so the contact's reply lands in Charlie's Inbox.
            try:
                inbox_svc.start_from_outreach(phone=recipient, body=body,
                                              contact_id=contact_id)
            except Exception:  # noqa: BLE001 - inbox tracking must not fail the send
                pass
        db.set_charlie_action_status(action_id, "sent", note)
        db.add_charlie_message(user["email"], "charlie", note)
    except Exception as exc:  # noqa: BLE001
        db.set_charlie_action_status(action_id, "failed", str(exc))
        request.session["charlie_error"] = f"Couldn't send: {exc}"
    return RedirectResponse("/charlie", status_code=303)


@app.get("/charlie/log", response_class=HTMLResponse)
def charlie_log(request: Request):
    user, resp = _guard(request, "use_charlie")
    if resp:
        return resp
    return templates.TemplateResponse(
        "charlie_log.html",
        _ctx(request, user,
             charlie_name=config.CHARLIE_NAME,
             actions=db.list_charlie_actions(),
             fmt_dt=reminders.format_iso),
    )


@app.post("/charlie/action/{action_id}/cancel")
def charlie_action_cancel(request: Request, action_id: int):
    user, resp = _guard(request, "use_charlie")
    if resp:
        return resp
    action = db.get_charlie_action(action_id)
    if action and action["user_email"] == user["email"].lower() and action["status"] == "pending":
        db.set_charlie_action_status(action_id, "cancelled", "Cancelled by team member.")
        db.add_charlie_message(user["email"], "charlie", "Okay — I won't send that.")
    return RedirectResponse("/charlie", status_code=303)


@app.post("/charlie/clear")
def charlie_clear(request: Request):
    user, resp = _guard(request, "use_charlie")
    if resp:
        return resp
    db.clear_charlie_messages(user["email"])
    return RedirectResponse("/charlie", status_code=303)


# --- Message inbox -----------------------------------------------------------
# A transcript line looks like "Speaker label: what they said". We split on the
# FIRST colon so labels that contain their own dash/hyphen survive intact
# (e.g. "Virtual Receptionist - PEI:"). The label is then classified below.
_SPEAKER_RE = re.compile(r"^\s*(?P<label>[^:\n]{1,50}):\s*(?P<said>.*)$")
# Which side of the conversation a speaker label belongs to.
_AGENT_RE = re.compile(r"receptionist|assistant|\bagent\b|\bai\b|\bbot\b|virtual", re.I)
_CALLER_RE = re.compile(r"\byou\b|caller|customer|\bclient\b|contact|guest|\buser\b", re.I)


def _parse_transcript(text: str, caller_name: Optional[str] = None) -> list[dict]:
    """
    Turn a call transcript into a list of conversation turns:
    [{role: 'agent'|'caller'|'other', label: str, text: str}, ...]
    so the page can show who said what.

    The agent side keeps its real label from the transcript (e.g.
    "Virtual Receptionist - PEI"); the caller side is shown as the caller's
    name when we know it, instead of a generic "You"/"Caller".
    """
    if not text:
        return []
    caller_label = (caller_name or "").strip() or "Caller"
    turns: list[dict] = []
    current = None
    for line in text.splitlines():
        m = _SPEAKER_RE.match(line)
        speaker = m.group("label").strip() if m else ""
        if m and (_AGENT_RE.search(speaker) or _CALLER_RE.search(speaker)):
            said = m.group("said").strip()
            if _AGENT_RE.search(speaker):
                role, label = "agent", speaker
            else:
                role, label = "caller", caller_label
            current = {"role": role, "label": label, "text": said}
            turns.append(current)
        elif line.strip():
            if current is not None:
                current["text"] += "\n" + line.strip()
            else:
                turns.append({"role": "other", "label": "", "text": line.strip()})
    return turns


@app.get("/messages", response_class=HTMLResponse)
def messages_inbox(request: Request, status: str = "new", debug: int = 0):
    user, resp = _guard(request, "view_messages")
    if resp:
        return resp
    if debug and config.can(user["role"], "manage_settings"):
        import json as _json
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(_json.dumps({
            "website_webhook_secret_set": bool(config.WEBSITE_WEBHOOK_SECRET),
            "website_notify_email": config.WEBSITE_NOTIFY_EMAIL or config.INBOX_ESCALATION_EMAIL,
            "notify_email_enabled": mailer.enabled(),
            "web_new": db.count_new_web_messages(),
            "web_total": len(db.list_web_messages()),
            "ghl_webhook_secret_set": bool(config.GHL_WEBHOOK_SECRET),
            "reply_from": config.CLINIC_REPLY_FROM,
            "last_web_contact_payload": db.get_setting("web_contact_last_webhook"),
            "last_inbound_email_payload": db.get_setting("inbound_email_last_webhook"),
        }, indent=2, default=str))
    status_filter = None if status == "all" else status

    items: list[dict] = []
    for m in db.list_messages(status_filter):
        turns = _parse_transcript(m.get("transcript") or "", m.get("client_name"))
        m["turns"] = turns
        m["is_conversation"] = any(t["role"] in ("agent", "caller") for t in turns)
        m["source"] = "phone"
        items.append(m)
    for w in db.list_web_messages(status_filter):
        w["source"] = w.get("source") or "website"
        entries = db.list_web_message_entries(w["id"])
        w["entries"] = entries
        w["has_reply"] = any(e["direction"] == "out" for e in entries)
        # status is the source of truth: a reply marks it 'responded'; a logged
        # inbound reply flips it back to 'new'. So 'new' == still needs attention.
        w["awaiting"] = w["status"] != "responded"
        items.append(w)
    # One inbox, newest first across both sources.
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)

    return templates.TemplateResponse(
        "messages.html",
        _ctx(request, user, messages=items, active_filter=status,
             status_counts=db.status_breakdown(),
             web_new=db.count_new_web_messages(),
             reply_from=config.CLINIC_REPLY_FROM,
             flash=request.session.pop("messages_flash", None)),
    )


@app.post("/messages/{message_id}/respond")
def respond_message(request: Request, message_id: int):
    user, resp = _guard(request, "respond_messages")
    if resp:
        return resp
    db.mark_message_responded(message_id, user["email"])
    return RedirectResponse("/messages", status_code=303)


@app.post("/messages/web/{web_message_id}/respond")
def respond_web_message(request: Request, web_message_id: int):
    user, resp = _guard(request, "respond_messages")
    if resp:
        return resp
    db.mark_web_message_responded(web_message_id, user["email"])
    return RedirectResponse("/messages", status_code=303)


@app.post("/messages/web/{web_message_id}/reply")
def reply_web_message(request: Request, web_message_id: int, reply: str = Form(...)):
    """Email a reply to a website/enquiry contact FROM hello@vmedical.ca, then
    mark it responded and (best-effort) log the reply back on the GHL contact."""
    user, resp = _guard(request, "respond_messages")
    if resp:
        return resp
    w = db.get_web_message(web_message_id)
    if not w:
        request.session["messages_flash"] = {"ok": False, "msg": "That enquiry wasn't found."}
        return RedirectResponse("/messages", status_code=303)
    body = (reply or "").strip()
    to = (w.get("email") or "").strip()
    if not to:
        request.session["messages_flash"] = {"ok": False, "msg": "This enquiry has no email address to reply to."}
        return RedirectResponse("/messages", status_code=303)
    if not body:
        request.session["messages_flash"] = {"ok": False, "msg": "Write a reply before sending."}
        return RedirectResponse("/messages", status_code=303)
    if not mailer.enabled():
        request.session["messages_flash"] = {"ok": False, "msg": "Email sending isn't set up (IMAP_USER / IMAP_PASSWORD)."}
        return RedirectResponse("/messages", status_code=303)

    subject = "Re: " + (w.get("subject") or "your enquiry to Valley Medical")
    try:
        mailer.send_email(to, subject, body,
                          from_addr=config.CLINIC_REPLY_FROM, reply_to=config.CLINIC_REPLY_FROM)
    except Exception as exc:  # noqa: BLE001
        request.session["messages_flash"] = {"ok": False, "msg": f"Couldn't send the reply: {exc}"}
        return RedirectResponse("/messages", status_code=303)

    db.add_web_message_entry(web_message_id, "out", body, author=user["email"], via="email")
    # Keep GoHighLevel in sync: log the reply as a note on the contact.
    if w.get("ghl_contact_id") and config.ghl_contacts_enabled():
        try:
            ghl.add_contact_note(w["ghl_contact_id"],
                                 f"Email reply sent via the dashboard by {user['email']}:\n\n{body}")
        except Exception:  # noqa: BLE001 - best effort
            pass
    request.session["messages_flash"] = {"ok": True, "msg": f"Reply sent to {to} from {config.CLINIC_REPLY_FROM}."}
    return RedirectResponse("/messages", status_code=303)


@app.post("/messages/web/{web_message_id}/log-inbound")
def log_inbound_web_message(request: Request, web_message_id: int, inbound: str = Form(...)):
    """Add a reply the contact sent back (by email or phone) to the thread, so the
    whole conversation stays in one place. Reopens the enquiry as needing a reply."""
    user, resp = _guard(request, "respond_messages")
    if resp:
        return resp
    w = db.get_web_message(web_message_id)
    body = (inbound or "").strip()
    if not w:
        request.session["messages_flash"] = {"ok": False, "msg": "That enquiry wasn't found."}
    elif not body:
        request.session["messages_flash"] = {"ok": False, "msg": "Nothing to log."}
    else:
        who = (w.get("name") or w.get("email") or "Contact")
        db.add_web_message_entry(web_message_id, "in", body, author=who, via="email")
        request.session["messages_flash"] = {"ok": True, "msg": "Their reply was added to the thread."}
    return RedirectResponse("/messages", status_code=303)


@app.post("/webhook/ghl/inbound-email")
async def ghl_inbound_email_webhook(request: Request):
    """
    A GoHighLevel workflow (trigger: contact tagged 'inbound-email') POSTs the
    contact + enquiry here. Protect with GHL_WEBHOOK_SECRET (?secret=… or the
    X-Webhook-Secret header). Field names are matched forgivingly. Lands in the
    Messages inbox so the team can reply by email.
    """
    if config.GHL_WEBHOOK_SECRET:
        provided = request.query_params.get("secret") or request.headers.get("x-webhook-secret", "")
        if provided != config.GHL_WEBHOOK_SECRET:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "expected JSON"}, status_code=400)

    contact_id = _field(payload, "contact_id", "contactId", "contactID", "id")
    name = _field(payload, "full_name", "fullName", "name", "contactName", "contact_name")
    if not name:
        name = f"{_field(payload, 'first_name', 'firstName') or ''} {_field(payload, 'last_name', 'lastName') or ''}".strip() or None
    email = _field(payload, "email", "email_address", "emailAddress")
    phone = _field(payload, "phone", "phone_number", "tel")
    subject = _field(payload, "subject", "topic", "reason")
    message = _field(payload, "message", "body", "notes", "inquiry", "inquiry_message",
                     "comments", "question", "details", "enquiry")

    try:
        import json as _json
        db.set_setting("inbound_email_last_webhook", _json.dumps(granola._redact(payload))[:4000])
    except Exception:  # noqa: BLE001
        pass

    message = (str(message).strip() if message else "")
    if not message and not (name or email or phone or contact_id):
        return JSONResponse({"status": "ignored_incomplete"}, status_code=200)
    if not message:
        message = "(No message text was included — follow up with the contact.)"

    import hashlib
    basis = "|".join(str(x or "") for x in (contact_id, email, subject, message))
    dedupe_key = "ie:" + hashlib.sha256(basis.encode("utf-8")).hexdigest()

    new_id = db.add_web_message(
        name=(str(name).strip() if name else None),
        email=(str(email).strip() if email else None),
        phone=(str(phone).strip() if phone else None),
        subject=(str(subject).strip() if subject else None),
        message=message, page="inbound-email", dedupe_key=dedupe_key,
        source="inbound-email", ghl_contact_id=(str(contact_id).strip() if contact_id else None),
    )
    if new_id is None:
        return {"status": "duplicate_ignored"}

    notify_to = config.WEBSITE_NOTIFY_EMAIL or config.INBOX_ESCALATION_EMAIL
    if notify_to and mailer.enabled():
        who = (str(name).strip() if name else None) or (str(email).strip() if email else None) or "Website enquiry"
        lines = [f"New email enquiry from {who}.", ""]
        if name:    lines.append(f"Name:    {str(name).strip()}")
        if email:   lines.append(f"Email:   {str(email).strip()}")
        if phone:   lines.append(f"Phone:   {str(phone).strip()}")
        if subject: lines.append(f"Subject: {str(subject).strip()}")
        lines += ["", "Message:", message, "", "Reply to it in the dashboard under Messages."]
        try:
            mailer.send_email(notify_to, f"New email enquiry from {who}", "\n".join(lines))
        except Exception:  # noqa: BLE001 - best effort
            pass

    return {"status": "saved", "id": new_id}


# --- Content (blog posts → WordPress) ----------------------------------------
_CONTENT_STATUSES = ["idea", "drafting", "draft", "ready", "published"]


@app.get("/content", response_class=HTMLResponse)
def content_list(request: Request, status: str = "all"):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    status_filter = None if status == "all" else status
    return templates.TemplateResponse(
        "content_list.html",
        _ctx(request, user, posts=db.list_blog_posts(status_filter),
             active_filter=status, wp_ok=wordpress.enabled(),
             flash=request.session.pop("content_flash", None)),
    )


@app.post("/content/new")
def content_new(request: Request):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    pid = db.create_blog_post(user["email"])
    return RedirectResponse(f"/content/{pid}", status_code=303)


@app.get("/content/{post_id}", response_class=HTMLResponse)
def content_edit(request: Request, post_id: int):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    post = db.get_blog_post(post_id)
    if not post:
        return RedirectResponse("/content", status_code=303)
    categories = wordpress.list_categories() if wordpress.enabled() else []
    return templates.TemplateResponse(
        "content_edit.html",
        _ctx(request, user, post=post, statuses=_CONTENT_STATUSES,
             wp_ok=wordpress.enabled(), charlie_ok=config.charlie_enabled(),
             categories=categories, warnings=content_svc.review(post.get("body") or ""),
             learned=len([p for p in db.list_published_posts(20) if p["id"] != post_id]),
             content_engine=config.content_engine_label(),
             suggestions=content_svc.image_suggestions(post.get("body") or ""),
             flash=request.session.pop("content_flash", None)),
    )


@app.post("/content/{post_id}/save")
def content_save(request: Request, post_id: int,
                 title: str = Form(""), slug: str = Form(""), brief: str = Form(""),
                 body: str = Form(""), excerpt: str = Form(""), tags: str = Form(""),
                 category_id: str = Form(""), status: str = Form("draft")):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    if not db.get_blog_post(post_id):
        return RedirectResponse("/content", status_code=303)
    if status not in _CONTENT_STATUSES:
        status = "draft"
    db.update_blog_post(post_id, title=title.strip(),
                        slug=(slug.strip() or content_svc.slugify(title)),
                        brief=brief.strip(), body=body, excerpt=excerpt.strip(),
                        tags=tags.strip(), category_id=category_id.strip(), status=status)
    request.session["content_flash"] = {"ok": True, "msg": "Saved."}
    return RedirectResponse(f"/content/{post_id}", status_code=303)


@app.post("/content/{post_id}/generate")
def content_generate(request: Request, post_id: int,
                     title: str = Form(""), brief: str = Form(""),
                     body: str = Form(""), refine: str = Form("")):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    post = db.get_blog_post(post_id)
    if not post:
        return RedirectResponse("/content", status_code=303)
    # Save the latest title/brief/body first so nothing is lost by the round-trip.
    db.update_blog_post(post_id, title=title.strip(), brief=brief.strip(), body=body)
    existing = body if refine == "1" and body.strip() else None
    out = content_svc.generate(brief=brief, title=title, existing=existing, exclude_id=post_id)
    if out["ok"]:
        fields = {"body": out["body"], "brief": brief.strip(), "status": "draft"}
        # Fill title/slug/excerpt from the draft when the user hasn't set them.
        if not (title.strip() or post.get("title")) and out.get("title"):
            fields["title"] = out["title"]
            fields["slug"] = content_svc.slugify(out["title"])
        if not post.get("excerpt") and out.get("excerpt"):
            fields["excerpt"] = out["excerpt"]
        db.update_blog_post(post_id, **fields)
        srcs = (" · grounded in: " + ", ".join(out["sources"])) if out.get("sources") else ""
        learned = out.get("learned_from") or 0
        learn = f" · learned from {learned} published post(s)" if learned else ""
        request.session["content_flash"] = {"ok": True,
            "msg": ("Charlie revised the draft." if existing else "Charlie drafted the post.")
                   + srcs + learn}
    else:
        request.session["content_flash"] = {"ok": False, "msg": out["error"]}
    return RedirectResponse(f"/content/{post_id}", status_code=303)


@app.post("/content/{post_id}/upload-image")
async def content_upload_image(request: Request, post_id: int,
                               image: UploadFile = File(...), alt: str = Form(""),
                               note: str = Form(""), slot: str = Form(""),
                               body: str = Form(None)):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    post = db.get_blog_post(post_id)
    if not post:
        return RedirectResponse("/content", status_code=303)

    def flash(ok, msg):
        request.session["content_flash"] = {"ok": ok, "msg": msg}
        return RedirectResponse(f"/content/{post_id}", status_code=303)

    if not wordpress.enabled():
        return flash(False, "Connect WordPress first — images upload to its media library.")
    # Persist current edits so placement runs against what's on screen.
    if body is not None:
        db.update_blog_post(post_id, body=body)
        post = db.get_blog_post(post_id)

    data = await image.read()
    if not data:
        return flash(False, "That image was empty.")
    if len(data) > 15 * 1024 * 1024:
        return flash(False, "That image is over 15 MB — please use a smaller file.")
    fname = (image.filename or "image.jpg").replace('"', "")
    mime = image.content_type or "image/jpeg"
    if not mime.startswith("image/"):
        return flash(False, "Please upload an image file.")

    try:
        up = wordpress.upload_media(data, fname, mime, alt=alt.strip() or None)
    except Exception as exc:  # noqa: BLE001
        return flash(False, f"Upload failed: {exc}")

    cur_body = post.get("body") or ""
    # A specific spot was chosen — fill that placeholder exactly (no AI, no guessing).
    slot_idx = None
    if slot.strip().isdigit():
        slot_idx = int(slot.strip())
    if slot_idx is not None:
        res = content_svc.fill_suggestion(cur_body, slot_idx, up["source_url"], alt.strip())
        if res:
            db.update_blog_post(post_id, body=res["body"])
            if res["is_hero"]:
                db.set_blog_featured(post_id, up["id"])
                return flash(True, "Image added to the hero spot (also set as the featured image).")
            return flash(True, "Image added to that spot. Save-refresh the preview to see it.")
        # Placeholder no longer there — fall through to AI placement.

    if cur_body.strip():
        res = content_svc.place_image(cur_body, up["source_url"], alt.strip(),
                                      note=(note.strip() or None))
        if res["ok"]:
            db.update_blog_post(post_id, body=res["body"])
            if content_svc.image_in_hero(res["body"], up["source_url"]):
                db.set_blog_featured(post_id, up["id"])
                return flash(True, "Image uploaded and placed by Charlie as the hero (set as the featured image).")
            return flash(True, "Image uploaded and placed by Charlie in the best-fitting spot. Save-refresh the preview to see it.")
        return flash(True, f"Image uploaded ({up['source_url']}). {res['error']}")

    db.set_blog_featured(post_id, up["id"])
    return flash(True, "Image uploaded and saved as the featured image. Draft the article, then add it to a spot.")


@app.get("/content/{post_id}/preview", response_class=HTMLResponse)
def content_preview(request: Request, post_id: int):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    post = db.get_blog_post(post_id)
    if not post:
        return HTMLResponse("<p>Not found</p>", status_code=404)
    return HTMLResponse(content_svc.render_preview(post.get("title") or "",
                                                   post.get("body") or ""))


@app.post("/content/{post_id}/push")
def content_push(request: Request, post_id: int, wp_status: str = Form("draft"),
                 title: str = Form(None), body: str = Form(None), slug: str = Form(None),
                 excerpt: str = Form(None), brief: str = Form(None),
                 tags: str = Form(None), category_id: str = Form(None),
                 status: str = Form(None)):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    post = db.get_blog_post(post_id)
    if not post:
        return RedirectResponse("/content", status_code=303)

    def flash(ok, msg):
        request.session["content_flash"] = {"ok": ok, "msg": msg}
        return RedirectResponse(f"/content/{post_id}", status_code=303)

    # Save current edits first so what you previewed is exactly what's pushed.
    edits = {}
    if title is not None:       edits["title"] = title.strip()
    if body is not None:        edits["body"] = body
    if excerpt is not None:     edits["excerpt"] = excerpt.strip()
    if brief is not None:       edits["brief"] = brief.strip()
    if tags is not None:        edits["tags"] = tags.strip()
    if category_id is not None: edits["category_id"] = category_id.strip()
    if slug is not None:        edits["slug"] = slug.strip()
    if title is not None and not (slug or "").strip():
        edits["slug"] = content_svc.slugify(title)
    if edits:
        db.update_blog_post(post_id, **edits)
        post = db.get_blog_post(post_id)

    if not wordpress.enabled():
        return flash(False, "WordPress isn't connected yet (set WORDPRESS_URL / "
                            "WORDPRESS_USER / WORDPRESS_APP_PASSWORD).")
    if wp_status not in ("draft", "publish"):
        wp_status = "draft"
    if not (post.get("body") or "").strip():
        return flash(False, "There's no draft to push yet.")

    wp_html = content_svc.render_for_wordpress(post["body"])
    try:
        res = wordpress.create_or_update_post(
            title=post.get("title") or "(untitled)", content_html=wp_html,
            status=wp_status, excerpt=(post.get("excerpt") or None),
            slug=(post.get("slug") or None), category_id=(post.get("category_id") or None),
            featured_media=(post.get("featured_media_id") or None),
            post_id=(post.get("wp_post_id") or None))
    except Exception as exc:  # noqa: BLE001
        return flash(False, f"WordPress push failed: {exc}")

    blog_status = "published" if wp_status == "publish" else "ready"
    db.set_blog_wp(post_id, wp_post_id=res["id"], wp_link=res.get("link") or res.get("edit_link", ""),
                   wp_status=wp_status, pushed_by=user["email"], status=blog_status)
    warns = content_svc.review(post["body"])
    tail = (" Heads-up: " + " ".join(warns)) if warns else ""
    if wp_status == "publish":
        return flash(True, "Post published live. The website updates on its next rebuild "
                           "(build/fetch_posts.py && deploy)." + tail)
    return flash(True, "Post sent to WordPress as a draft." + tail)


@app.post("/content/{post_id}/delete")
def content_delete(request: Request, post_id: int):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    post = db.get_blog_post(post_id)
    if not post:
        return RedirectResponse("/content", status_code=303)
    # If it was pushed to WordPress, remove it there too (Trash — recoverable).
    if post.get("wp_post_id") and wordpress.enabled():
        try:
            wordpress.delete_post(post["wp_post_id"])
        except Exception as exc:  # noqa: BLE001
            request.session["content_flash"] = {"ok": False,
                "msg": f"Couldn't remove it from WordPress ({exc}). Nothing was deleted — try again."}
            return RedirectResponse(f"/content/{post_id}", status_code=303)
    db.delete_blog_post(post_id)
    tail = " It was also moved to the WordPress Trash." if post.get("wp_post_id") else ""
    request.session["content_flash"] = {"ok": True, "msg": "Post deleted." + tail}
    return RedirectResponse("/content", status_code=303)


@app.get("/content-wp-test")
def content_wp_test(request: Request):
    user, resp = _guard(request, "use_content")
    if resp:
        return resp
    return JSONResponse(wordpress.test_connection())


# --- Knowledge base (managed here, stored in Obsidian) -----------------------
@app.get("/knowledge", response_class=HTMLResponse)
def knowledge_list(request: Request):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    persona = obsidian.read_persona()
    return templates.TemplateResponse(
        "knowledge_list.html",
        _ctx(request, user, notes=obsidian.list_knowledge(),
             vault_ok=obsidian.is_configured(), brain_ready=charlie.brain_ready(),
             persona_source=persona["source"],
             flash=request.session.pop("kb_flash", None)),
    )


@app.post("/knowledge/setup")
def knowledge_setup(request: Request):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    out = charlie.setup_brain()
    if out.get("ok"):
        made = ", ".join(out.get("created") or []) or "nothing new"
        request.session["kb_flash"] = {"ok": True, "msg": f"Knowledge base ready. Created: {made}."}
    else:
        request.session["kb_flash"] = {"ok": False, "msg": out.get("error", "Couldn't set up the knowledge base.")}
    return RedirectResponse("/knowledge", status_code=303)


@app.get("/knowledge/edit", response_class=HTMLResponse)
def knowledge_edit(request: Request, name: str = ""):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    content_text = obsidian.read_knowledge(name) if name else ""
    if name and content_text is None:
        request.session["kb_flash"] = {"ok": False, "msg": "That note wasn't found."}
        return RedirectResponse("/knowledge", status_code=303)
    return templates.TemplateResponse(
        "knowledge_edit.html",
        _ctx(request, user, mode="note", name=name, title=(name[:-3] if name.endswith(".md") else name),
             content=content_text or "", vault_ok=obsidian.is_configured(),
             flash=request.session.pop("kb_flash", None)),
    )


@app.post("/knowledge/save")
def knowledge_save(request: Request, name: str = Form(...), content: str = Form("")):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    if not obsidian.is_configured():
        request.session["kb_flash"] = {"ok": False, "msg": "The Obsidian vault isn't set up (set OBSIDIAN_VAULT_PATH)."}
        return RedirectResponse("/knowledge", status_code=303)
    if not name.strip():
        request.session["kb_flash"] = {"ok": False, "msg": "Give the note a name."}
        return RedirectResponse("/knowledge/edit", status_code=303)
    fname = obsidian.write_knowledge(name, content)
    request.session["kb_flash"] = {"ok": True, "msg": f"Saved “{fname}”. Charlie will use it on its next answer."}
    return RedirectResponse(f"/knowledge/edit?name={quote(fname)}", status_code=303)


@app.post("/knowledge/import")
async def knowledge_import(request: Request, prefix: str = Form(""),
                           file: UploadFile = File(...)):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    if not obsidian.is_configured():
        request.session["kb_flash"] = {"ok": False, "msg": "The Obsidian vault isn't set up (set OBSIDIAN_VAULT_PATH)."}
        return RedirectResponse("/knowledge", status_code=303)
    data = await file.read()
    if not data:
        request.session["kb_flash"] = {"ok": False, "msg": "No file received."}
        return RedirectResponse("/knowledge", status_code=303)
    text = data.decode("utf-8", errors="replace")
    res = obsidian.import_markdown(text, prefix=prefix)
    if res.get("ok"):
        request.session["kb_flash"] = {"ok": True,
            "msg": f"Imported {res['count']} note{'s' if res['count'] != 1 else ''} from {file.filename}. "
                   "Charlie will use them on its next answer."}
    else:
        request.session["kb_flash"] = {"ok": False, "msg": res.get("error", "Couldn't import the file.")}
    return RedirectResponse("/knowledge", status_code=303)


@app.post("/knowledge/delete")
def knowledge_delete(request: Request, name: str = Form(...)):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    ok = obsidian.delete_knowledge(name)
    request.session["kb_flash"] = {"ok": ok, "msg": (f"Deleted “{name}”." if ok else "That note wasn't found.")}
    return RedirectResponse("/knowledge", status_code=303)


@app.get("/knowledge/persona", response_class=HTMLResponse)
def knowledge_persona(request: Request):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    persona = obsidian.read_persona()
    return templates.TemplateResponse(
        "knowledge_edit.html",
        _ctx(request, user, mode="persona", name="Persona.md", title="Charlie's personality",
             content=persona["text"], persona_source=persona["source"],
             vault_ok=obsidian.is_configured(),
             flash=request.session.pop("kb_flash", None)),
    )


@app.post("/knowledge/persona/save")
def knowledge_persona_save(request: Request, content: str = Form("")):
    user, resp = _guard(request, "manage_knowledge")
    if resp:
        return resp
    if not obsidian.is_configured():
        request.session["kb_flash"] = {"ok": False, "msg": "The Obsidian vault isn't set up (set OBSIDIAN_VAULT_PATH)."}
        return RedirectResponse("/knowledge", status_code=303)
    obsidian.write_persona(content)
    request.session["kb_flash"] = {"ok": True, "msg": "Charlie's personality saved. It applies on the next answer."}
    return RedirectResponse("/knowledge/persona", status_code=303)


# --- Team management (Super Admin / Spa Manager) -----------------------------
def _may_manage(actor: dict, target: dict) -> bool:
    """A Spa Manager can manage Team Members only; Super Admin can manage anyone."""
    if actor["role"] == "super_admin":
        return True
    if actor["role"] == "spa_manager":
        return target["role"] == "team_member"
    return False


@app.get("/admin/users", response_class=HTMLResponse)
def users_page(request: Request):
    user, resp = _guard(request, "manage_users")
    if resp:
        return resp
    return templates.TemplateResponse(
        "admin_users.html", _ctx(request, user, users=db.list_users(),
                                 flash=request.session.pop("users_flash", None)),
    )


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@app.post("/admin/users/new")
def add_user(
    request: Request,
    email: str = Form(...),
    name: str = Form(""),
    role: str = Form("team_member"),
    password: str = Form(""),
):
    actor, resp = _guard(request, "manage_users")
    if resp:
        return resp
    email = (email or "").strip().lower()
    name = (name or "").strip()
    password = (password or "").strip()

    # A Spa Manager may only add Team Members; a Super Admin may set any role.
    if actor["role"] != "super_admin":
        role = "team_member"
    if role not in config.ROLES:
        role = "team_member"

    def fail(msg):
        request.session["users_flash"] = {"ok": False, "msg": msg}
        return RedirectResponse("/admin/users", status_code=303)

    if not _EMAIL_RE.match(email):
        return fail("Enter a valid email address.")
    if password and len(password) < 8:
        return fail("Password must be at least 8 characters (or leave it blank for Google-only).")

    pw_hash = auth.hash_password(password) if password else None
    existing = db.get_user_by_email(email)
    if existing:
        # Already on the team — set/refresh a password if one was provided.
        if pw_hash:
            db.set_user_password(email, pw_hash)
            request.session["users_flash"] = {"ok": True,
                "msg": f"{email} is already on the team — password updated."}
        else:
            request.session["users_flash"] = {"ok": False, "msg": f"{email} is already on the team."}
        return RedirectResponse("/admin/users", status_code=303)

    try:
        db.create_user(email, name or email, role, password_hash=pw_hash)
    except Exception as exc:  # noqa: BLE001
        return fail(f"Couldn't add member: {exc}")
    how = "Google or their password" if pw_hash else "Google"
    request.session["users_flash"] = {"ok": True,
        "msg": f"Added {name or email} as {config.ROLE_LABELS[role]}. They can sign in with {how}."}
    return RedirectResponse("/admin/users", status_code=303)


@app.post("/admin/users/role")
def change_role(request: Request, email: str = Form(...), role: str = Form(...)):
    actor, resp = _guard(request, "manage_users")
    if resp:
        return resp
    target = db.get_user_by_email(email)
    if target and role in config.ROLES and _may_manage(actor, target):
        # A Spa Manager may never promote someone to Super Admin.
        if actor["role"] == "super_admin" or role == "team_member":
            db.set_user_role(email, role)
    return RedirectResponse("/admin/users", status_code=303)


@app.post("/admin/users/active")
def toggle_active(request: Request, email: str = Form(...), active: str = Form(...)):
    actor, resp = _guard(request, "manage_users")
    if resp:
        return resp
    target = db.get_user_by_email(email)
    # No one can disable their own account (avoid locking yourself out).
    if target and _may_manage(actor, target) and target["email"] != actor["email"]:
        db.set_user_active(email, active == "true")
    return RedirectResponse("/admin/users", status_code=303)


@app.post("/admin/users/password")
def set_password(request: Request, email: str = Form(...), password: str = Form("")):
    actor, resp = _guard(request, "manage_users")
    if resp:
        return resp
    target = db.get_user_by_email(email)

    def flash(ok, msg):
        request.session["users_flash"] = {"ok": ok, "msg": msg}
        return RedirectResponse("/admin/users", status_code=303)

    # You may set your own password, or that of anyone you're allowed to manage.
    if not target or not (target["email"] == actor["email"] or _may_manage(actor, target)):
        return flash(False, "You can't change that person's password.")
    password = (password or "").strip()
    if not password:
        # Empty = remove the password (Google-only sign-in).
        db.set_user_password(email, None)
        return flash(True, f"Password removed for {email}. They can still sign in with Google.")
    if len(password) < 8:
        return flash(False, "Password must be at least 8 characters.")
    db.set_user_password(email, auth.hash_password(password))
    return flash(True, f"Password updated for {email}.")


@app.post("/admin/users/delete")
def delete_user(request: Request, email: str = Form(...)):
    actor, resp = _guard(request, "manage_users")
    if resp:
        return resp
    target = db.get_user_by_email(email)

    def flash(ok, msg):
        request.session["users_flash"] = {"ok": ok, "msg": msg}
        return RedirectResponse("/admin/users", status_code=303)

    if not target:
        return flash(False, "That person isn't on the team.")
    if target["email"] == actor["email"]:
        return flash(False, "You can't remove your own account.")
    if not _may_manage(actor, target):
        return flash(False, "You can't remove that person.")
    db.delete_user(email)
    return flash(True, f"Removed {target['name'] or email} from the team.")


# --- GoHighLevel webhook: after-hours call transcripts -----------------------
def _norm(key: str) -> str:
    """Reduce a field name to just its letters/numbers, lowercased, so that
    'Full Name', 'full_name' and 'fullName' all match."""
    return "".join(ch for ch in str(key).lower() if ch.isalnum())


def _field(payload: dict, *names):
    """Return the first non-empty value whose key matches any of `names`,
    ignoring capitalization, spaces, and underscores."""
    normalized = {_norm(k): v for k, v in payload.items()}
    for n in names:
        value = normalized.get(_norm(n))
        if value not in (None, ""):
            return value
    return None


@app.post("/webhook/ghl/call")
async def ghl_call_webhook(request: Request):
    """
    GoHighLevel's AI receptionist posts a completed call here. Protected by a
    shared secret (set GHL_WEBHOOK_SECRET and include it as ?secret=... or the
    X-Webhook-Secret header). Field names vary by GHL setup, so we look for the
    common ones and keep the whole payload as the transcript if unsure.
    """
    if config.GHL_WEBHOOK_SECRET:
        provided = request.query_params.get("secret") or request.headers.get(
            "x-webhook-secret", ""
        )
        if provided != config.GHL_WEBHOOK_SECRET:
            return JSONResponse({"error": "unauthorized"}, status_code=401)

    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "expected JSON"}, status_code=400)

    phone = _field(payload, "CallFrom", "phone", "caller_number", "from") or "unknown"
    name = _field(payload, "Full Name", "contact_name", "full_name", "name")
    if not name:
        first = _field(payload, "first_name") or ""
        last = _field(payload, "last_name") or ""
        name = f"{first} {last}".strip() or None
    transcript = _field(
        payload, "Transcript", "call_transcript", "message", "body"
    ) or str(payload)
    summary = _field(payload, "summary", "call_summary")
    duration = _field(payload, "Duration", "call_duration")
    ghl_call_id = _field(payload, "call_id", "id", "messageId", "message_id")

    client = db.get_or_create_client(phone, name)
    vault_file = None
    try:
        vault_file = obsidian.write_call_transcript(
            phone=phone, transcript=transcript, caller_name=name,
            summary=summary, duration=duration,
        )
    except Exception:  # noqa: BLE001 - vault issue must not drop the message
        pass
    try:
        message_id = db.add_message(
            client_id=client["id"],
            transcript=transcript,
            summary=summary,
            duration=str(duration) if duration is not None else None,
            obsidian_file=vault_file,
            ghl_call_id=str(ghl_call_id) if ghl_call_id else None,
        )
    except sqlite3.IntegrityError:
        # We've already recorded this exact call (duplicate ghl_call_id).
        return {"status": "duplicate_ignored"}

    return {"status": "saved", "message_id": message_id, "obsidian_file": vault_file}


# =============================================================================
# Patient Satisfaction Survey
#
# PUBLIC (no login): the anonymous survey form the patient fills in, reached by
# a QR code in the office or an emailed link. Nothing identifying is stored.
# PROTECTED (view_surveys): the results dashboard, the printable QR poster, the
# "email the link" action, and a CSV export.
# =============================================================================

def _survey_public_url(src: str = "") -> str:
    base = f"{config.BASE_URL}/survey"
    return f"{base}?src={src}" if src else base


def _qr_svg(url: str) -> Optional[str]:
    """Return an inline SVG QR code for `url`, or None if the QR lib is missing."""
    try:
        import io
        import segno  # pure-python, no system deps
        qr = segno.make(url, error="m")
        buff = io.BytesIO()
        qr.save(buff, kind="svg", scale=6, border=2, dark="#5E6B51")
        return buff.getvalue().decode("utf-8")
    except Exception:  # noqa: BLE001 - never 500 just because QR isn't available
        return None


def _survey_ctx(request: Request, **extra) -> dict:
    """Context for the standalone public survey page (no sidebar / no login)."""
    base = {
        "request": request,
        "survey": survey_svc,
        "sections": survey_svc.SECTIONS,
        "treatments": survey_svc.TREATMENTS,
        "scale": list(range(survey_svc.SCALE_MIN, survey_svc.SCALE_MAX + 1)),
        "scale_min_label": survey_svc.SCALE_MIN_LABEL,
        "scale_max_label": survey_svc.SCALE_MAX_LABEL,
        "title": survey_svc.TITLE,
        "intro": survey_svc.INTRO,
        "submitted": False,
        "error": None,
        "src": "link",
    }
    base.update(extra)
    return base


@app.get("/survey", response_class=HTMLResponse)
def survey_public(request: Request):
    """The anonymous patient survey. Public on purpose."""
    src = (request.query_params.get("src") or "link").strip().lower()
    if src not in ("qr", "email", "link"):
        src = "link"
    return templates.TemplateResponse("survey_public.html", _survey_ctx(request, src=src))


@app.post("/survey/submit", response_class=HTMLResponse)
async def survey_submit(request: Request):
    form = await request.form()
    # Honeypot: real people leave it empty; bots fill it. Pretend success.
    if (form.get("website") or "").strip():
        return RedirectResponse("/survey/thanks", status_code=303)

    data = {k: form.get(k) for k in form.keys()}
    data["treatment"] = form.getlist("treatment")
    src = (form.get("src") or "link").strip().lower()
    if src not in ("qr", "email", "link"):
        src = "link"

    try:
        cleaned = survey_svc.clean_submission(data)
    except ValueError:
        return templates.TemplateResponse(
            "survey_public.html",
            _survey_ctx(request, src=src,
                        error="Please answer at least one question before submitting."),
            status_code=400,
        )

    db.add_survey_response(cleaned["answers"], cleaned["treatment"], source=src)
    return RedirectResponse("/survey/thanks", status_code=303)


@app.get("/survey/thanks", response_class=HTMLResponse)
def survey_thanks(request: Request):
    return templates.TemplateResponse("survey_public.html", _survey_ctx(request, submitted=True))


# --- Hosted health questionnaires (public token links) -----------------------
@app.get("/q/{token}", response_class=HTMLResponse)
def questionnaire_public(request: Request, token: str):
    q = db.get_questionnaire_by_token(token)
    if not q or q["status"] == "cancelled":
        return templates.TemplateResponse("health_form_done.html",
                                          {"request": request, "state": "invalid"}, status_code=404)
    if q["status"] == "submitted":
        return templates.TemplateResponse("health_form_done.html", {"request": request, "state": "already"})
    form = health_forms.get_form(q["form_key"])
    if not form:
        return templates.TemplateResponse("health_form_done.html",
                                          {"request": request, "state": "invalid"}, status_code=404)
    patient = db.get_patient(q["patient_id"]) or {}
    name = f"{patient.get('first_name','') or ''} {patient.get('last_name','') or ''}".strip()
    return templates.TemplateResponse(
        "health_form_public.html",
        {"request": request, "form": form, "token": token, "patient_name": name})


@app.post("/q/{token}", response_class=HTMLResponse)
async def questionnaire_submit(request: Request, token: str):
    q = db.get_questionnaire_by_token(token)
    if not q or q["status"] != "sent":
        state = "already" if (q and q["status"] == "submitted") else "invalid"
        return templates.TemplateResponse("health_form_done.html",
                                          {"request": request, "state": state}, status_code=400)
    form = health_forms.get_form(q["form_key"])
    fd = await request.form()
    data = health_forms.parse_submission(form, fd.get, fd.getlist)
    signed_name = (fd.get("signed_name") or "").strip()
    sig_rel = ""
    sig = fd.get("signature") or ""
    if isinstance(sig, str) and sig.startswith("data:image/png;base64,"):
        import base64
        try:
            raw = base64.b64decode(sig.split(",", 1)[1])
            if len(raw) < 3_000_000:   # sanity cap
                dest = photos_svc.root() / "questionnaires" / f"{token}.png"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)
                sig_rel = f"questionnaires/{token}.png"
        except Exception:  # noqa: BLE001
            sig_rel = ""
    db.submit_questionnaire(token, data, signed_name=signed_name, signature_path=sig_rel)

    # Carry the patient's own identity/contact answers onto the record so the
    # header stays current. Fill only blanks — never clobber what the clinic
    # already has on file. The full set of answers lives on the record via the
    # "Patient information" card either way.
    try:
        sync = health_forms.patient_sync_fields(q["form_key"], data)
        if sync:
            cur = db.get_patient(q["patient_id"]) or {}
            fill = {c: v for c, v in sync.items() if not (cur.get(c) or "").strip()}
            if fill:
                db.update_patient(q["patient_id"], **fill)
    except Exception:  # noqa: BLE001 — a sync hiccup must not fail the submission
        pass

    return templates.TemplateResponse(
        "health_form_done.html", {"request": request, "state": "thanks", "brand": form["brand"]})


@app.get("/surveys", response_class=HTMLResponse)
def surveys_dashboard(request: Request):
    user, resp = _guard(request, "view_surveys")
    if resp:
        return resp
    responses = db.list_survey_responses()
    summary = survey_svc.summarize(responses)
    return templates.TemplateResponse(
        "surveys.html",
        _ctx(request, user,
             summary=summary,
             public_url=_survey_public_url(),
             qr_svg=_qr_svg(_survey_public_url("qr")),
             email_enabled=mailer.enabled(),
             flash=request.session.pop("surveys_flash", None)),
    )


@app.post("/surveys/email")
def surveys_email(request: Request, to: str = Form("")):
    """Email the anonymous survey link to one or more recipients."""
    user, resp = _guard(request, "view_surveys")
    if resp:
        return resp
    # Split on comma / semicolon / whitespace; keep anything that looks like an email.
    recipients = [e.strip() for e in re.split(r"[,;\s]+", to or "") if e.strip() and "@" in e]
    if not recipients:
        request.session["surveys_flash"] = {"ok": False, "msg": "Enter at least one valid email address."}
        return RedirectResponse("/surveys", status_code=303)
    if not mailer.enabled():
        request.session["surveys_flash"] = {"ok": False,
            "msg": "Email sending isn't set up yet (IMAP_USER / IMAP_PASSWORD in .env)."}
        return RedirectResponse("/surveys", status_code=303)

    link = _survey_public_url("email")
    subject = "We'd love your feedback — Valley Medical Aesthetics"
    body = (
        "Hello,\n\n"
        "Thank you for choosing Valley Medical Aesthetics. We'd really appreciate a "
        "few minutes of your time to tell us about your experience.\n\n"
        "The survey is completely anonymous:\n"
        f"{link}\n\n"
        "With thanks,\nThe team at Valley Medical Aesthetics"
    )
    sent, failed = 0, []
    for addr in recipients:
        try:
            mailer.send_email(addr, subject, body)
            sent += 1
        except Exception as exc:  # noqa: BLE001
            failed.append(f"{addr} ({exc})")

    if sent and not failed:
        msg = f"Survey link sent to {sent} recipient{'s' if sent != 1 else ''}."
        request.session["surveys_flash"] = {"ok": True, "msg": msg}
    elif sent and failed:
        request.session["surveys_flash"] = {"ok": False,
            "msg": f"Sent {sent}; couldn't send to: {', '.join(failed)}."}
    else:
        request.session["surveys_flash"] = {"ok": False,
            "msg": f"Couldn't send: {', '.join(failed)}."}
    return RedirectResponse("/surveys", status_code=303)


@app.get("/surveys/qr", response_class=HTMLResponse)
def surveys_qr_poster(request: Request):
    """A clean, printable poster with the QR code for the office."""
    user, resp = _guard(request, "view_surveys")
    if resp:
        return resp
    url = _survey_public_url("qr")
    svg = _qr_svg(url) or ""
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Survey QR — Valley Medical Aesthetics</title>
<style>
  :root {{ --olive:#7D8B6E; --olive-deep:#5E6B51; --ink:#2A2B27; --cream:#F3EEE7; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
    background:var(--cream); color:var(--ink); }}
  .poster {{ max-width:620px; margin:0 auto; padding:56px 40px; text-align:center;
    min-height:100vh; display:flex; flex-direction:column; justify-content:center; }}
  .kicker {{ letter-spacing:.14em; text-transform:uppercase; font-size:.8rem;
    color:var(--olive-deep); font-weight:700; }}
  h1 {{ font-family:Georgia,'Times New Roman',serif; font-size:2.3rem; margin:.4rem 0 .2rem; }}
  p.sub {{ font-size:1.15rem; color:#555; margin:.2rem 0 1.6rem; }}
  .qr {{ background:#fff; border:1px solid #E2DED6; border-radius:18px; padding:26px;
    display:inline-block; box-shadow:0 10px 30px rgba(0,0,0,.06); }}
  .qr svg {{ width:280px; height:280px; display:block; }}
  .url {{ margin-top:1.3rem; font-size:1rem; color:var(--olive-deep); word-break:break-all; }}
  .foot {{ margin-top:2rem; font-size:.95rem; color:#777; }}
  .noprint {{ margin-top:2.2rem; }}
  .btn {{ background:var(--olive-deep); color:#fff; border:0; border-radius:10px;
    padding:.7rem 1.4rem; font-size:1rem; cursor:pointer; text-decoration:none; }}
  @media print {{ .noprint {{ display:none; }} body {{ background:#fff; }} .qr {{ box-shadow:none; }} }}
</style></head><body>
  <div class="poster">
    <div class="kicker">Valley Medical Aesthetics</div>
    <h1>How did we do?</h1>
    <p class="sub">Scan the code to share your experience.<br>It's quick and completely anonymous.</p>
    <div class="qr">{svg if svg else '<p>QR unavailable — update the app to enable it.</p>'}</div>
    <div class="url">{url}</div>
    <div class="foot">Your feedback helps us care for you better.</div>
    <div class="noprint"><button class="btn" onclick="window.print()">Print this poster</button>
      &nbsp;<a class="btn" href="/surveys" style="background:#8a8f85">Back to results</a></div>
  </div>
</body></html>"""
    return HTMLResponse(html)


@app.get("/surveys/export.csv")
def surveys_export_csv(request: Request):
    user, resp = _guard(request, "view_surveys")
    if resp:
        return resp
    import csv
    import io
    responses = db.list_survey_responses()

    likert = survey_svc.likert_questions()
    yesno = survey_svc.yesno_questions()
    textq = survey_svc.text_questions()

    headers = ["response_id", "submitted_at", "source", "treatment"]
    headers += [q["key"] for q in likert]
    for q in yesno:
        headers.append(q["key"])
        if q.get("explain"):
            headers.append(q["key"] + "_explain")
    headers += [q["key"] for q in textq]

    buff = io.StringIO()
    writer = csv.writer(buff)
    writer.writerow(headers)
    for r in responses:
        a = r["answers"]
        row = [r["id"], r.get("created_at"), r.get("source") or "",
               "; ".join(r.get("treatment") or [])]
        row += [a.get(q["key"], "") for q in likert]
        for q in yesno:
            row.append(a.get(q["key"], ""))
            if q.get("explain"):
                row.append(a.get(q["key"] + "_explain", ""))
        row += [a.get(q["key"], "") for q in textq]
        writer.writerow(row)

    return HTMLResponse(
        content=buff.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="patient-surveys.csv"'},
    )


# =============================================================================
# Local patient directory + patient progress photos
#
# Everything here stays ON THE MAC. Patient records live in the local database;
# photo files live under PHOTOS_PATH. Nothing is uploaded to any outside service.
# =============================================================================

def _photo_file_response(rel_path: str, download_name: Optional[str] = None):
    """Serve a stored image file from the local photo store (private)."""
    try:
        path = photos_svc.abs_path(rel_path)
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "bad path"}, status_code=400)
    if not path.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    headers = {"Cache-Control": "private, max-age=3600"}
    if download_name:
        headers["Content-Disposition"] = f'attachment; filename="{download_name}"'
    media = {"png": "image/png", "webp": "image/webp", "gif": "image/gif"}.get(
        path.suffix.lower().lstrip("."), "image/jpeg")
    return FileResponse(str(path), media_type=media, headers=headers)


def _patient_label(p: dict) -> str:
    name = f"{p.get('first_name','') or ''} {p.get('last_name','') or ''}".strip()
    return name or (p.get("email") or p.get("phone") or f"Patient #{p['id']}")


# --- Patient directory -------------------------------------------------------
_PATIENT_UPDATED_WINDOWS = {"7": 7, "30": 30, "90": 90, "365": 365}


@app.get("/patients", response_class=HTMLResponse)
def patients_list(request: Request, q: str = "", last: str = "", first: str = "",
                  updated: str = "", sort: str = ""):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    days = _PATIENT_UPDATED_WINDOWS.get(updated)
    cutoff = None
    if days:
        cutoff = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    # Sort newest-first when asked, or whenever a "last updated" window is active;
    # otherwise keep A–Z by (last, first) name.
    order = "recent" if (sort == "recent" or cutoff) else "name"
    searching = bool(last.strip() or first.strip() or q.strip() or updated)
    if searching:
        # Separate last/first boxes take priority; q stays as a fallback.
        if last.strip() or first.strip():
            results = db.search_patients_split(last, first, limit=500)
        elif q.strip():
            results = db.search_patients(q, limit=500)
        else:   # a "last updated" window on its own
            results = db.list_patients(limit=500, updated_since=cutoff, order="recent")
        if cutoff:
            results = [r for r in results if (r.get("updated_at") or "") >= cutoff]
        if order == "recent":
            results.sort(key=lambda r: r.get("updated_at") or "", reverse=True)
    else:
        # No search: show the A–Z index + a short recently-updated list instead
        # of the whole roster.
        results = []
    recent = db.list_patients(limit=5, order="recent")
    return templates.TemplateResponse(
        "patients_list.html",
        _ctx(request, user, patients=results, recent=recent, q=q, last=last, first=first,
             updated=updated, sort=order, shown=len(results), searching=searching,
             alphabet=list("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
             total=db.count_patients(), ghl_enabled=config.ghl_contacts_enabled(),
             flash=request.session.pop("patients_flash", None)),
    )


@app.get("/api/patients/search")
def api_patients_search(request: Request, q: str = ""):
    if not _api_authorized(request):   # session OR X-API-Key (for the Chrome extension)
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    if len((q or "").strip()) < 2:
        return {"patients": []}
    rows = db.search_patients(q, limit=15)
    return {"patients": [{"id": r["id"], "label": _patient_label(r),
                          "first_name": r.get("first_name") or "", "last_name": r.get("last_name") or "",
                          "email": r.get("email") or "", "phone": r.get("phone") or ""}
                         for r in rows]}


@app.post("/patients/new")
def patients_new(request: Request, first_name: str = Form(""), last_name: str = Form(""),
                 email: str = Form(""), phone: str = Form(""), dob: str = Form(""),
                 notes: str = Form(""), middle_name: str = Form("")):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if not (first_name.strip() or last_name.strip()):
        request.session["patients_flash"] = {"ok": False, "msg": "Enter at least a first or last name."}
        return RedirectResponse("/patients", status_code=303)
    pid = db.create_patient(first_name, last_name, email, phone, dob, notes,
                            created_by=user["email"], middle_name=middle_name)
    return RedirectResponse(f"/patients/{pid}", status_code=303)


# --- Duplicate finder (registered before /patients/{patient_id}) -------------
@app.get("/patients/duplicates", response_class=HTMLResponse)
def patients_duplicates(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    groups = db.find_duplicate_candidates()
    return templates.TemplateResponse(
        "patients_duplicates.html",
        _ctx(request, user, groups=groups,
             flash=request.session.pop("patients_flash", None)),
    )


@app.post("/patients/merge")
def patients_merge(request: Request, keep_id: int = Form(...),
                   dup_ids: list[str] = Form(default=[])):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    ids = [int(x) for x in dup_ids if str(x).strip().isdigit() and int(x) != keep_id]
    if not ids:
        request.session["patients_flash"] = {"ok": False, "msg": "Nothing to merge."}
        return RedirectResponse("/patients/duplicates", status_code=303)
    keep = db.get_patient(keep_id)
    moved_total = 0
    for dup_id in ids:
        try:
            moved = db.merge_patients(keep_id, dup_id, by=user["email"])
            moved_total += sum(v for v in moved.values() if isinstance(v, int))
        except Exception as exc:  # noqa: BLE001
            request.session["patients_flash"] = {"ok": False, "msg": f"Merge failed: {exc}"}
            return RedirectResponse("/patients/duplicates", status_code=303)
    name = _patient_label(keep) if keep else f"#{keep_id}"
    request.session["patients_flash"] = {
        "ok": True,
        "msg": f"Merged {len(ids)} record(s) into {name} ({moved_total} linked items moved)."}
    return RedirectResponse("/patients/duplicates", status_code=303)


# Registered before /patients/{patient_id} so "recall" isn't read as an id.
@app.get("/patients/recall", response_class=HTMLResponse)
def patients_recall(request: Request, months: int = 6):
    """Patients whose last compression-stocking purchase was N+ months ago —
    a replacement / recall worklist."""
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    months = max(1, min(60, months))
    cutoff = (date.today() - timedelta(days=round(months * 30.44))).isoformat()
    rows = []
    for r in db.compression_last_purchase_by_patient():
        last = (r.get("last_date") or "")[:10]
        if not last or last >= cutoff:
            continue
        p = db.get_patient(r["patient_id"])
        if not p or not p.get("active"):
            continue
        try:
            days = (date.today() - date.fromisoformat(last)).days
        except ValueError:
            days = None
        rows.append({"patient": p, "last_date": last, "orders": r.get("orders"),
                     "months_since": round(days / 30.44) if days is not None else None})
    rows.sort(key=lambda x: x["last_date"])   # oldest (most overdue) first
    return templates.TemplateResponse("patients_recall.html", _ctx(
        request, user, rows=rows, months=months, lightspeed_on=config.lightspeed_enabled()))


# Registered before /patients/{patient_id} so "cleanup" isn't read as an id.
@app.get("/patients/cleanup", response_class=HTMLResponse)
def patients_cleanup(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    rows = db.find_suspicious_patients()
    return templates.TemplateResponse("patients_cleanup.html", _ctx(
        request, user, rows=rows, empties=sum(1 for r in rows if not r["has_data"]),
        flash=request.session.pop("patients_flash", None)))


@app.post("/patients/cleanup/delete")
async def patients_cleanup_delete(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    form = await request.form()
    ids = [int(x) for x in form.getlist("ids") if str(x).strip().isdigit()]
    deleted = 0
    for pid in ids:
        # Remove the patient's photo files from disk, then the records.
        for ph in db.list_patient_photos(pid):
            photos_svc.delete_files(ph.get("std_path"), ph.get("thumb_path"), ph.get("orig_path"))
        db.delete_patient(pid)
        deleted += 1
    request.session["patients_flash"] = {"ok": True, "msg": f"Deleted {deleted} record(s)."}
    return RedirectResponse("/patients/cleanup", status_code=303)


@app.post("/patients/{pid:int}/rename")
def patient_rename(request: Request, pid: int, first_name: str = Form(""),
                   last_name: str = Form("")):
    """Safe name-only edit (used by the cleanup tool) — doesn't touch other fields."""
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    db.update_patient(pid, first_name=first_name.strip(), last_name=last_name.strip())
    request.session["patients_flash"] = {"ok": True, "msg": "Name updated."}
    return RedirectResponse(request.headers.get("referer") or "/patients/cleanup", status_code=303)


@app.get("/patients/{patient_id}", response_class=HTMLResponse)
def patient_detail(request: Request, patient_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    if not patient:
        return templates.TemplateResponse("403.html", _ctx(request, user), status_code=404)
    photos_rows = db.list_patient_photos(patient_id)
    # Pivot into a visit grid: one row per date, each angle shown across that row.
    _pos_order = {p["name"]: p.get("sort_order", 999)
                  for p in db.list_photo_positions(active_only=False)}
    pos_positions = sorted({ph.get("position_name") or "Other" for ph in photos_rows},
                           key=lambda n: (_pos_order.get(n, 999), n))
    def _photo_day(ph: dict) -> str:
        return (ph.get("taken_on") or (ph.get("created_at") or "")[:10] or "")[:10]
    _grid: dict = {}
    for ph in photos_rows:
        day = _photo_day(ph)
        _grid.setdefault(day, {}).setdefault(ph.get("position_name") or "Other", []).append(ph)
    # Newest visit at the top; within a cell, oldest → newest.
    photo_rows = []
    for day in sorted(_grid, reverse=True):
        cells = []
        for pos in pos_positions:
            shots = sorted(_grid[day].get(pos, []),
                           key=lambda p: (_photo_day(p), p.get("id") or 0))
            cells.append(shots)
        photo_rows.append({"date": day, "cells": cells})

    notes = db.list_patient_notes(patient_id)
    treatments = db.list_patient_treatments(patient_id)
    documents = db.list_patient_documents(patient_id)

    # Unified history timeline: notes + treatments (newest first).
    timeline = []
    for n in notes:
        timeline.append({"kind": "note", "at": n["created_at"], "id": n["id"],
                         "author": n.get("author"), "body": n["body"]})
    for t in treatments:
        timeline.append({"kind": "treatment", "at": t.get("treatment_date") or t["created_at"],
                         "id": t["id"], "procedure": t["procedure"], "provider": t.get("provider"),
                         "notes": t.get("notes"), "created_by": t.get("created_by")})
    timeline.sort(key=lambda e: e["at"] or "", reverse=True)

    # BMI from the latest submitted Dion Davidson questionnaire (it captures
    # height + weight). Shown on the record when the data is there.
    patient_bmi = None
    for x in db.list_patient_questionnaires(patient_id):
        if x["form_key"] == "dion-davidson" and x["status"] == "submitted":
            full = db.get_questionnaire(x["id"])
            try:
                d = json.loads(full.get("data") or "{}")
            except (TypeError, ValueError):
                d = {}
            res = bmi_calc.compute(d.get("height", ""), d.get("weight", ""))
            patient_bmi = {"result": res, "height_raw": d.get("height", ""),
                           "weight_raw": d.get("weight", ""), "qid": x["id"],
                           "submitted_at": x["submitted_at"]}
            break   # newest first

    # The patient's answers, rendered section-by-section onto the record. We
    # show the most recent submitted questionnaire; empty fields are hidden
    # until the user ticks "Show hidden fields".
    patient_info = None
    for x in db.list_patient_questionnaires(patient_id):
        if x["status"] == "submitted":
            form = health_forms.get_form(x["form_key"])
            if not form:
                continue
            full = db.get_questionnaire(x["id"])
            try:
                d = json.loads(full.get("data") or "{}")
            except (TypeError, ValueError):
                d = {}
            sections = health_forms.render_submission(form, d)
            answered = sum(1 for s in sections for r in s["rows"] if r["answered"])
            total = sum(len(s["rows"]) for s in sections)
            patient_info = {"sections": sections, "brand": form["brand"],
                            "title": form["title"], "qid": x["id"],
                            "submitted_at": x["submitted_at"],
                            "answered": answered, "hidden": total - answered}
            break   # newest first

    _measurements = db.list_patient_measurements(patient_id)
    return templates.TemplateResponse(
        "patient_detail.html",
        _ctx(request, user, patient=patient, label=_patient_label(patient),
             patient_bmi=patient_bmi,
             patient_info=patient_info,
             photo_positions=pos_positions, photo_rows=photo_rows,
             photo_count=len(photos_rows),
             photo_procedures_used=db.photo_procedures_in_use(patient_id),
             timeline=timeline, documents=documents,
             measurements=_measurements,
             stocking_suggestion=(stockings.suggest(_measurements[-1]) if _measurements else None),
             patient_purchases=db.list_patient_purchases(patient_id, limit=50),
             purchase_summary=db.patient_purchase_summary(patient_id),
             garment_profile=_garment_profile(patient),
             insurance_providers=db.list_insurance_providers(),
             patient_claims=db.list_insurance_claims(patient_id=patient_id),
             can_photos=config.can(user["role"], "manage_photos"),
             questionnaires=db.list_patient_questionnaires(patient_id),
             questionnaire_forms=health_forms.form_choices(),
             questionnaire_base=config.BASE_URL,
             flash=request.session.pop("patients_flash", None)),
    )


@app.post("/patients/{patient_id}/questionnaires")
def patient_questionnaire_create(request: Request, patient_id: int, form_key: str = Form(...)):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if not health_forms.get_form(form_key):
        request.session["patients_flash"] = {"ok": False, "msg": "Unknown questionnaire."}
        return RedirectResponse(f"/patients/{patient_id}", status_code=303)
    q = db.create_questionnaire(patient_id, form_key, created_by=user["email"])
    link = f"{config.BASE_URL}/q/{q['token']}"
    request.session["patients_flash"] = {
        "ok": True, "msg": "Questionnaire link created — copy it to the patient.", "link": link}
    return RedirectResponse(f"/patients/{patient_id}#questionnaires", status_code=303)


@app.post("/patients/{patient_id}/questionnaires/{qid}/cancel")
def patient_questionnaire_cancel(request: Request, patient_id: int, qid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    db.cancel_questionnaire(qid)
    request.session["patients_flash"] = {"ok": True, "msg": "Questionnaire link cancelled."}
    return RedirectResponse(f"/patients/{patient_id}#questionnaires", status_code=303)


@app.get("/patients/{patient_id}/questionnaires/{qid}", response_class=HTMLResponse)
def patient_questionnaire_view(request: Request, patient_id: int, qid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    q = db.get_questionnaire(qid)
    if not q or q["patient_id"] != patient_id:
        return templates.TemplateResponse("403.html", _ctx(request, user), status_code=404)
    form = health_forms.get_form(q["form_key"])
    data = json.loads(q["data"]) if q.get("data") else {}
    patient = db.get_patient(patient_id)
    sig_url = f"/patients/{patient_id}/questionnaires/{qid}/signature" if q.get("signature_path") else ""
    return templates.TemplateResponse(
        "health_form_view.html",
        _ctx(request, user, patient=patient, label=_patient_label(patient),
             q=q, form=form, data=data, sig_url=sig_url))


@app.get("/patients/{patient_id}/questionnaires/{qid}/signature")
def patient_questionnaire_signature(request: Request, patient_id: int, qid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    q = db.get_questionnaire(qid)
    if not q or q["patient_id"] != patient_id or not q.get("signature_path"):
        return JSONResponse({"error": "not found"}, status_code=404)
    return _photo_file_response(q["signature_path"])


@app.post("/patients/{patient_id}/notes")
def patient_add_note(request: Request, patient_id: int, body: str = Form(...)):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if (body or "").strip():
        db.add_patient_note(patient_id, body, author=user["email"])
        request.session["patients_flash"] = {"ok": True, "msg": "Note added."}
    else:
        request.session["patients_flash"] = {"ok": False, "msg": "Note was empty."}
    return RedirectResponse(f"/patients/{patient_id}#history", status_code=303)


@app.post("/patients/{patient_id}/notes/{note_id}/delete")
def patient_delete_note(request: Request, patient_id: int, note_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    db.delete_patient_note(note_id)
    request.session["patients_flash"] = {"ok": True, "msg": "Note deleted."}
    return RedirectResponse(f"/patients/{patient_id}#history", status_code=303)


@app.post("/patients/{patient_id}/treatments")
def patient_add_treatment(request: Request, patient_id: int, procedure: str = Form(...),
                          treatment_date: str = Form(""), provider: str = Form(""),
                          notes: str = Form("")):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if (procedure or "").strip():
        db.add_patient_treatment(patient_id, procedure, treatment_date, provider, notes,
                                 created_by=user["email"])
        request.session["patients_flash"] = {"ok": True, "msg": "Treatment logged."}
    else:
        request.session["patients_flash"] = {"ok": False, "msg": "Enter a procedure/treatment name."}
    return RedirectResponse(f"/patients/{patient_id}#history", status_code=303)


@app.post("/patients/{patient_id}/treatments/{treatment_id}/delete")
def patient_delete_treatment(request: Request, patient_id: int, treatment_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    db.delete_patient_treatment(treatment_id)
    request.session["patients_flash"] = {"ok": True, "msg": "Treatment removed."}
    return RedirectResponse(f"/patients/{patient_id}#history", status_code=303)


@app.post("/patients/{patient_id}/documents")
async def patient_add_document(request: Request, patient_id: int,
                               label: str = Form(""), document: UploadFile = File(...)):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    if not patient:
        return JSONResponse({"error": "unknown patient"}, status_code=404)
    data = await document.read()
    if not data:
        request.session["patients_flash"] = {"ok": False, "msg": "No file received."}
        return RedirectResponse(f"/patients/{patient_id}#documents", status_code=303)
    try:
        saved = photos_svc.store_document(patient, data, document.filename or "file")
        db.add_patient_document(patient_id, label, document.filename or "file", saved["rel_path"],
                                document.content_type or "application/octet-stream",
                                saved["size"], uploaded_by=user["email"])
        request.session["patients_flash"] = {"ok": True, "msg": "Document uploaded."}
    except Exception as exc:  # noqa: BLE001
        request.session["patients_flash"] = {"ok": False, "msg": f"Couldn't save document: {exc}"}
    return RedirectResponse(f"/patients/{patient_id}#documents", status_code=303)


@app.get("/patients/{patient_id}/documents/{doc_id}")
def patient_get_document(request: Request, patient_id: int, doc_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    doc = db.get_patient_document(doc_id)
    if not doc or doc["patient_id"] != patient_id:
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        path = photos_svc.abs_path(doc["stored_path"])
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "bad path"}, status_code=400)
    if not path.exists():
        return JSONResponse({"error": "file missing"}, status_code=404)
    return FileResponse(str(path), media_type=doc.get("mime") or "application/octet-stream",
                        filename=doc.get("filename") or f"document-{doc_id}",
                        headers={"Cache-Control": "private, max-age=600"})


@app.post("/patients/{patient_id}/documents/{doc_id}/delete")
def patient_delete_document(request: Request, patient_id: int, doc_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    doc = db.get_patient_document(doc_id)
    if doc and doc["patient_id"] == patient_id:
        photos_svc.delete_files(doc.get("stored_path"))
        db.delete_patient_document(doc_id)
        request.session["patients_flash"] = {"ok": True, "msg": "Document deleted."}
    return RedirectResponse(f"/patients/{patient_id}#documents", status_code=303)


@app.get("/patients/{patient_id}/headshot")
def patient_headshot(request: Request, patient_id: int):
    """Serve the patient's profile headshot (square avatar by default, ?full=1
    for the larger portrait)."""
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    if not patient:
        return JSONResponse({"error": "not found"}, status_code=404)
    full = (request.query_params.get("full") or "") in ("1", "true", "yes")
    rel = (patient.get("headshot_path") if full else patient.get("headshot_thumb")) \
        or patient.get("headshot_path")
    if not rel:
        return JSONResponse({"error": "no headshot"}, status_code=404)
    return _photo_file_response(rel)


@app.post("/patients/{patient_id}/headshot")
async def patient_set_headshot(request: Request, patient_id: int,
                               headshot: UploadFile = File(...)):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    if not patient:
        return JSONResponse({"error": "unknown patient"}, status_code=404)
    data = await headshot.read()
    if not data:
        request.session["patients_flash"] = {"ok": False, "msg": "No image received."}
        return RedirectResponse(f"/patients/{patient_id}", status_code=303)
    try:
        saved = photos_svc.store_headshot(patient, data)
        db.set_patient_headshot(patient_id, saved["headshot_path"], saved["thumb_path"])
        request.session["patients_flash"] = {"ok": True, "msg": "Headshot updated."}
    except Exception as exc:  # noqa: BLE001
        request.session["patients_flash"] = {"ok": False, "msg": f"Couldn't save headshot: {exc}"}
    return RedirectResponse(f"/patients/{patient_id}", status_code=303)


@app.post("/patients/{patient_id}/headshot/delete")
def patient_delete_headshot(request: Request, patient_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    if patient:
        photos_svc.delete_files(patient.get("headshot_path"), patient.get("headshot_thumb"))
        db.set_patient_headshot(patient_id, "", "")
        request.session["patients_flash"] = {"ok": True, "msg": "Headshot removed."}
    return RedirectResponse(f"/patients/{patient_id}", status_code=303)


# --- Compression-garment measurements (the SMF form) ------------------------
_GARMENT_BASE = ["insurance_co", "policy_no", "group_no", "pairs_covered",
                 "deductible", "consecutive_year", "calendar_year", "direct_billing",
                 "dnd", "rcmp", "va", "sales_rep"]
# Same fields again for an optional second insurer (prefixed s2_), plus a notes box.
GARMENT_FIELDS = _GARMENT_BASE + ["s2_" + f for f in _GARMENT_BASE] + ["insurance_notes"]


def _garment_profile(patient: dict) -> dict:
    import json
    try:
        return json.loads(patient.get("garment_profile") or "{}")
    except Exception:  # noqa: BLE001
        return {}


@app.get("/patients/{patient_id}/measurements/new", response_class=HTMLResponse)
def patient_measurement_new(request: Request, patient_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    if not patient:
        return templates.TemplateResponse("403.html", _ctx(request, user), status_code=404)
    from datetime import date
    return templates.TemplateResponse("measurement_form.html", _ctx(
        request, user, patient=patient, label=_patient_label(patient),
        m=None, today=date.today().isoformat(),
        providers=db.list_insurance_providers(),
        order_locations=ORDER_LOCATIONS, order_suppliers=ORDER_SUPPLIERS))


@app.get("/patients/{patient_id}/measurements/print", response_class=HTMLResponse)
def patient_measurements_print(request: Request, patient_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    if not patient:
        return templates.TemplateResponse("403.html", _ctx(request, user), status_code=404)
    return templates.TemplateResponse("measurements_print.html", {
        "request": request, "patient": patient, "label": _patient_label(patient),
        "measurements": db.list_patient_measurements(patient_id),
        "profile": _garment_profile(patient)})


@app.post("/api/stocking-suggest")
async def api_stocking_suggest(request: Request):
    """Live compression-size suggestion from the measurement form's current
    values (cm). Returns the stockings.suggest() result as JSON."""
    user = auth.current_user(request)
    if not user or not config.can(user["role"], "manage_patients"):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    form = await request.form()
    fields = ("ankle_right", "ankle_left", "calf_right", "calf_left", "calf_length",
              "thigh_right", "thigh_left", "thigh_length", "hip")
    meas = {k: form.get(k) for k in fields}
    return JSONResponse(stockings.suggest(meas))


@app.get("/patients/{patient_id}/measurements/{mid}/edit", response_class=HTMLResponse)
def patient_measurement_edit(request: Request, patient_id: int, mid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    patient = db.get_patient(patient_id)
    m = db.get_patient_measurement(mid)
    if not patient or not m or m["patient_id"] != patient_id:
        return templates.TemplateResponse("403.html", _ctx(request, user), status_code=404)
    return templates.TemplateResponse("measurement_form.html", _ctx(
        request, user, patient=patient, label=_patient_label(patient),
        m=m, today=m.get("measure_date") or "",
        providers=db.list_insurance_providers()))


@app.post("/patients/{patient_id}/measurements")
async def patient_measurement_create(request: Request, patient_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if not db.get_patient(patient_id):
        return JSONResponse({"error": "unknown patient"}, status_code=404)
    form = await request.form()
    data = {k: form.get(k) for k in db._MEASUREMENT_FIELDS}
    mid = db.add_patient_measurement(patient_id, created_by=user["email"], **data)
    msg = _maybe_log_fitting_claim(request, patient_id, mid, form, user)
    msg += _maybe_create_order(request, patient_id, mid, form, user)
    request.session["patients_flash"] = {"ok": True, "msg": "Measurements added." + msg}
    return RedirectResponse(f"/patients/{patient_id}#measurements", status_code=303)


def _maybe_create_order(request, patient_id, measurement_id, form, user) -> str:
    """If the fitting asked to create a compression order, add a Pending order
    linked to this fitting. Returns a short suffix for the flash message."""
    if not form.get("order_make"):
        return ""
    patient = db.get_patient(patient_id) or {}
    name = f"{patient.get('first_name','')} {patient.get('last_name','')}".strip()
    db.add_order(
        created_by=user["email"], patient_id=patient_id, patient_name=name,
        location=form.get("order_location") or "Kentville",
        supplier=form.get("order_supplier") or "",
        order_ref=form.get("order_ref_no") or "",
        stocking_code=form.get("order_code") or form.get("model_fitted") or "",
        quantity=form.get("order_qty") or "1",
        order_date=form.get("measure_date") or "",
        status="Pending", measurement_id=measurement_id)
    return " Order created (Pending)."


def _maybe_log_fitting_claim(request, patient_id, measurement_id, form, user) -> str:
    """If the fitting form asked to log an insurance claim, create one linked to
    this measurement. Returns a short suffix for the flash message."""
    if not form.get("claim_make"):
        return ""
    patient = db.get_patient(patient_id) or {}
    name = f"{patient.get('first_name','')} {patient.get('last_name','')}".strip()

    def _money(x):
        try:
            return float(str(x or "").replace("$", "").replace(",", "").strip())
        except (TypeError, ValueError):
            return 0.0
    # The insurance amount is the remainder: Total − Co-Pay − PC. An explicit
    # claim amount (if the user typed one) wins.
    remainder = max(0.0, _money(form.get("total")) - _money(form.get("copay")) - _money(form.get("pc")))
    amount = form.get("claim_amount") or (f"{remainder:.2f}" if remainder else "") or form.get("billed") or ""
    provider = form.get("claim_provider")
    if provider == "__other__":
        provider = (form.get("claim_provider_other") or "").strip()
    db.add_insurance_claim(
        created_by=user["email"], patient_id=patient_id, patient_name=name,
        primary_member=form.get("claim_primary_member"),
        provider=provider, amount=amount,
        claim_date=form.get("claim_date") or form.get("measure_date"),
        status="Unpaid", submitted=form.get("claim_submitted"),
        claim_ref=form.get("claim_ref"), measurement_id=measurement_id, source="fitting")
    return " Insurance claim logged."


@app.post("/patients/{patient_id}/measurements/{mid}")
async def patient_measurement_update(request: Request, patient_id: int, mid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    m = db.get_patient_measurement(mid)
    if not m or m["patient_id"] != patient_id:
        return JSONResponse({"error": "not found"}, status_code=404)
    form = await request.form()
    data = {k: form.get(k) for k in db._MEASUREMENT_FIELDS}
    db.update_patient_measurement(mid, **data)
    request.session["patients_flash"] = {"ok": True, "msg": "Measurements updated."}
    return RedirectResponse(f"/patients/{patient_id}#measurements", status_code=303)


@app.post("/patients/{patient_id}/measurements/{mid}/delete")
def patient_measurement_delete(request: Request, patient_id: int, mid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    m = db.get_patient_measurement(mid)
    if m and m["patient_id"] == patient_id:
        db.delete_patient_measurement(mid)
        request.session["patients_flash"] = {"ok": True, "msg": "Measurement line deleted."}
    return RedirectResponse(f"/patients/{patient_id}#measurements", status_code=303)


@app.post("/patients/{patient_id}/garment-profile")
async def patient_garment_profile_save(request: Request, patient_id: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if not db.get_patient(patient_id):
        return JSONResponse({"error": "unknown patient"}, status_code=404)
    import json
    form = await request.form()
    data = {k: (form.get(k) or "").strip() for k in GARMENT_FIELDS}
    for pfx in ("", "s2_"):
        if data.get(pfx + "insurance_co") == "__other__":
            data[pfx + "insurance_co"] = (form.get(pfx + "insurance_co_other") or "").strip()
    db.set_garment_profile(patient_id, json.dumps(data))
    request.session["patients_flash"] = {"ok": True, "msg": "Insurance & billing details saved."}
    return RedirectResponse(f"/patients/{patient_id}#measurements", status_code=303)


# --- Compression-garment orders ---------------------------------------------
ORDER_STATUSES = ["Pending", "Ordered", "Awaiting pickup", "Completed"]
ORDER_LOCATIONS = ["Kentville", "Summerside"]
ORDER_SUPPLIERS = ["Bauerfeind", "Sigvaris", "Other"]
_ORDER_EDITABLE = ("location", "supplier", "order_ref", "patient_name", "stocking_code",
                   "quantity", "order_date", "status", "notes")
ORDER_PICKUP_STATUS = "Awaiting pickup"
DEFAULT_PICKUP_SUBJECT = "Your order is ready for pickup"
DEFAULT_PICKUP_BODY = (
    "Hi {{first_name}},\n\n"
    "Good news — your compression garments are now in and ready for pickup at our "
    "{{location}} clinic.\n\n"
    "Please stop by during our regular business hours. If you have any questions, "
    "just reply to this email.\n\n"
    "Thank you,\n{{clinic}}")


def _order_email_tmpl():
    return (db.get_setting("order_pickup_subject") or DEFAULT_PICKUP_SUBJECT,
            db.get_setting("order_pickup_body") or DEFAULT_PICKUP_BODY)


def _fill_order_tokens(text: str, patient: dict, order: dict) -> str:
    first = (patient.get("first_name") or "").strip() or (patient.get("last_name") or "").strip() or "there"
    full = f"{patient.get('first_name','')} {patient.get('last_name','')}".strip() or "there"
    for k, v in {"{{first_name}}": first, "{{patient_name}}": full,
                 "{{location}}": order.get("location") or "", "{{clinic}}": config.CLINIC_NAME}.items():
        text = text.replace(k, v)
    return text


def _brand_logo_url() -> str:
    """Public URL of the clinic logo for emails: an uploaded one (served at
    /brand/logo) if present, else the configured BRAND_LOGO_URL."""
    if db.get_setting("brand_logo_file") and config.BASE_URL:
        return config.BASE_URL.rstrip("/") + "/brand/logo"
    return config.BRAND_LOGO_URL


def _brand_email_html(body_text: str) -> str:
    import html as _h
    inner = _h.escape(body_text).replace("\n", "<br>")
    logo = _brand_logo_url()
    if logo:
        head = f'<img src="{logo}" alt="{_h.escape(config.CLINIC_NAME)}" style="max-height:60px">'
    else:
        head = f'<div style="font-size:20px;font-weight:700;color:#5E6B51">{_h.escape(config.CLINIC_NAME)}</div>'
    return (
        '<div style="font-family:Arial,Helvetica,sans-serif;max-width:560px;margin:0 auto;color:#333">'
        f'<div style="border-bottom:3px solid #7c8a73;padding:16px 0;text-align:center">{head}</div>'
        f'<div style="padding:22px 10px;font-size:15px;line-height:1.55">{inner}</div>'
        f'<div style="border-top:1px solid #eee;padding:14px 10px;font-size:12px;color:#999;text-align:center">'
        f'{_h.escape(config.CLINIC_NAME)}</div></div>')


def _send_pickup_email(order_id: int) -> str:
    """Email the patient that their order is ready. Returns a flash suffix.
    Sends at most once per order (guarded by pickup_emailed_at)."""
    o = db.get_order(order_id)
    if not o or o.get("pickup_emailed_at"):
        return ""
    patient = db.get_patient(o["patient_id"]) if o.get("patient_id") else None
    email = ((patient or {}).get("email") or "").strip()
    if not email:
        return " (no email on file — patient not notified)"
    if not mailer.enabled():
        return " (email isn't configured — patient not notified)"
    subj, body = _order_email_tmpl()
    subj = _fill_order_tokens(subj, patient, o)
    text = _fill_order_tokens(body, patient, o)
    try:
        mailer.send_email(email, subj, text, from_addr=config.CLINIC_REPLY_FROM,
                          reply_to=config.CLINIC_REPLY_FROM, html=_brand_email_html(text))
        db.mark_order_pickup_emailed(order_id)
        return f" Pickup email sent to {email}."
    except Exception as exc:  # noqa: BLE001
        return f" (pickup email failed: {exc})"


@app.get("/orders", response_class=HTMLResponse)
def orders_list(request: Request, location: str = "", status: str = "", q: str = ""):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    orders = db.list_orders(location=location, status=status, q=q)
    return templates.TemplateResponse("orders.html", _ctx(
        request, user, orders=orders, counts=db.order_status_counts(location),
        f_location=location, f_status=status, f_q=q,
        statuses=ORDER_STATUSES, locations=ORDER_LOCATIONS, suppliers=ORDER_SUPPLIERS,
        today=date.today().isoformat(), flash=request.session.pop("orders_flash", None)))


@app.post("/orders/new")
async def orders_new(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    form = await request.form()
    name = (form.get("patient_name") or "").strip()
    if not name and not (form.get("patient_id") or "").strip():
        request.session["orders_flash"] = {"ok": False, "msg": "Enter a patient name."}
        return RedirectResponse("/orders", status_code=303)
    fields = {k: form.get(k) for k in _ORDER_EDITABLE}
    fields["patient_id"] = form.get("patient_id")
    fields["status"] = form.get("status") or "Pending"
    fields["location"] = form.get("location") or "Kentville"
    db.add_order(created_by=user["email"], **fields)
    request.session["orders_flash"] = {"ok": True, "msg": "Order added."}
    return RedirectResponse(_orders_back(form), status_code=303)


@app.post("/orders/{oid:int}")
async def orders_update(request: Request, oid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    prev = db.get_order(oid)
    if not prev:
        return JSONResponse({"error": "unknown order"}, status_code=404)
    form = await request.form()
    fields = {k: form.get(k) for k in _ORDER_EDITABLE if k in form}
    db.update_order(oid, **fields)
    suffix = ""
    # Moving an order TO "Awaiting pickup" notifies the patient (once).
    if fields.get("status") == ORDER_PICKUP_STATUS and prev.get("status") != ORDER_PICKUP_STATUS:
        suffix = _send_pickup_email(oid)
    request.session["orders_flash"] = {"ok": True, "msg": "Order updated." + suffix}
    return RedirectResponse(_orders_back(form), status_code=303)


@app.post("/orders/{oid:int}/delete")
async def orders_delete(request: Request, oid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    form = await request.form()
    db.delete_order(oid)
    request.session["orders_flash"] = {"ok": True, "msg": "Order removed."}
    return RedirectResponse(_orders_back(form), status_code=303)


def _orders_back(form) -> str:
    back = form.get("back") or "/orders"
    return back if back.startswith("/orders") else "/orders"


# --- Big Ass Calendar (full-year wall planner) ------------------------------
CALENDAR_COLORS = [
    ("Red", "#e5484d"), ("Orange", "#f76808"), ("Yellow", "#ffc53d"),
    ("Green", "#46a758"), ("Blue", "#3b82f6"), ("Purple", "#8b5cf6"),
    ("Pink", "#e93d82"), ("Teal", "#12a594"), ("Grey", "#8b8d98"),
]


def _build_calendar_grid(year: int, blocks: list[dict]) -> list[dict]:
    """12 month rows × 31 day cells. Each cell knows the block (if any) covering
    that day, whether it's where the block's label prints, and (for a start cell)
    how many day-columns the block spans within this month row."""
    import calendar as _cal
    months = []
    dow_letter = ["M", "T", "W", "T", "F", "S", "S"]
    for m in range(1, 13):
        ndays = _cal.monthrange(year, m)[1]
        cells = []
        for d in range(1, 32):
            if d <= ndays:
                date = f"{year}-{m:02d}-{d:02d}"
                wd = _cal.weekday(year, m, d)       # 0=Mon .. 6=Sun
                cover = None
                for b in blocks:
                    if b["start_date"] <= date <= b["end_date"]:
                        cover = b
                        break
                is_start = bool(cover and (cover["start_date"] == date or d == 1))
                span = 1
                if is_start:
                    # last day of this block within this month row
                    if cover["end_date"][:7] == f"{year}-{m:02d}":
                        end_day = int(cover["end_date"][8:10])
                    else:
                        end_day = ndays
                    span = max(1, end_day - d + 1)
                cells.append({"day": d, "date": date, "block": cover, "is_start": is_start,
                              "span": span, "dow": dow_letter[wd], "weekend": wd >= 5})
            else:
                cells.append({"day": d, "date": None, "block": None, "is_start": False,
                              "span": 1, "dow": "", "weekend": False})
        months.append({"num": m, "name": _cal.month_abbr[m].upper(), "cells": cells})
    return months


@app.get("/calendar", response_class=HTMLResponse)
def calendar_view(request: Request, id: int = 0):
    user, resp = _guard(request, "use_calendar")
    if resp:
        return resp
    cals = db.list_calendars()
    selected = db.get_calendar(id) if id else (cals[0] if cals else None)
    grid, blocks = None, []
    if selected:
        blocks = db.list_calendar_blocks(selected["id"])
        grid = _build_calendar_grid(int(selected["year"]), blocks)
    return templates.TemplateResponse(
        "calendar.html",
        _ctx(request, user, calendars=cals, selected=selected, grid=grid, blocks=blocks,
             colors=CALENDAR_COLORS, now_year=datetime.now().year,
             flash=request.session.pop("calendar_flash", None)),
    )


@app.post("/calendar/new")
def calendar_new(request: Request, title: str = Form(""), year: str = Form("")):
    user, resp = _guard(request, "use_calendar")
    if resp:
        return resp
    try:
        yr = int((year or "").strip())
    except ValueError:
        yr = datetime.now().year
    if yr < 2000 or yr > 2100:
        yr = datetime.now().year
    cid = db.create_calendar(title, yr, created_by=user["email"])
    request.session["calendar_flash"] = {"ok": True, "msg": "Calendar created."}
    return RedirectResponse(f"/calendar?id={cid}", status_code=303)


@app.post("/calendar/{cid:int}/delete")
def calendar_delete(request: Request, cid: int):
    user, resp = _guard(request, "use_calendar")
    if resp:
        return resp
    db.delete_calendar(cid)
    request.session["calendar_flash"] = {"ok": True, "msg": "Calendar deleted."}
    return RedirectResponse("/calendar", status_code=303)


@app.post("/calendar/{cid:int}/blocks")
def calendar_block_add(request: Request, cid: int, start_date: str = Form(""),
                       end_date: str = Form(""), label: str = Form(""),
                       color: str = Form("#3b82f6")):
    user, resp = _guard(request, "use_calendar")
    if resp:
        return resp
    if not db.get_calendar(cid):
        return JSONResponse({"error": "unknown calendar"}, status_code=404)
    if not start_date.strip():
        request.session["calendar_flash"] = {"ok": False, "msg": "Pick a start date for the block."}
        return RedirectResponse(f"/calendar?id={cid}", status_code=303)
    db.add_calendar_block(cid, start_date, end_date, label, color, created_by=user["email"])
    request.session["calendar_flash"] = {"ok": True, "msg": "Block added."}
    return RedirectResponse(f"/calendar?id={cid}", status_code=303)


@app.post("/calendar/blocks/{bid:int}")
def calendar_block_update(request: Request, bid: int, start_date: str = Form(""),
                          end_date: str = Form(""), label: str = Form(""),
                          color: str = Form("#3b82f6")):
    user, resp = _guard(request, "use_calendar")
    if resp:
        return resp
    blk = db.get_calendar_block(bid)
    if not blk:
        return JSONResponse({"error": "unknown block"}, status_code=404)
    db.update_calendar_block(bid, start_date, end_date, label, color)
    request.session["calendar_flash"] = {"ok": True, "msg": "Block updated."}
    return RedirectResponse(f"/calendar?id={blk['calendar_id']}", status_code=303)


@app.post("/calendar/blocks/{bid:int}/delete")
def calendar_block_delete(request: Request, bid: int):
    user, resp = _guard(request, "use_calendar")
    if resp:
        return resp
    blk = db.get_calendar_block(bid)
    cid = blk["calendar_id"] if blk else 0
    if blk:
        db.delete_calendar_block(bid)
        request.session["calendar_flash"] = {"ok": True, "msg": "Block removed."}
    return RedirectResponse(f"/calendar?id={cid}", status_code=303)


# --- Insurance PAF claims register ------------------------------------------
INSURANCE_OVERDUE_WEEKS = 8


@app.get("/insurance", response_class=HTMLResponse)
def insurance_list(request: Request, status: str = "", provider: str = "",
                   month: str = "", q: str = "", flag: str = ""):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    from datetime import date, timedelta
    today = date.today()
    cutoff = (today - timedelta(weeks=INSURANCE_OVERDUE_WEEKS)).isoformat()
    claims = db.list_insurance_claims(
        status=status, provider=provider, month=month, q=q.strip(),
        overdue_before=(cutoff if flag == "overdue" else ""))
    # Annotate each row with how long it's been outstanding and whether it's
    # past the 8-week follow-up line.
    for c in claims:
        c["days_out"] = None
        c["overdue"] = False
        cd = (c.get("claim_date") or "")[:10]
        if cd and (c.get("status") or "") != "Paid":
            try:
                d = date.fromisoformat(cd)
                c["days_out"] = (today - d).days
                c["overdue"] = c["days_out"] >= INSURANCE_OVERDUE_WEEKS * 7
            except ValueError:
                pass
    return templates.TemplateResponse("insurance.html", _ctx(
        request, user, claims=claims, summary=db.insurance_summary(claims),
        followup=db.insurance_followup_summary(cutoff),
        providers=db.list_insurance_providers(), months=db.insurance_claim_months(),
        f_status=status, f_provider=provider, f_month=month, f_q=q, f_flag=flag,
        overdue_weeks=INSURANCE_OVERDUE_WEEKS,
        today=today.isoformat(),
        flash=request.session.pop("insurance_flash", None)))


@app.get("/insurance/export.csv")
def insurance_export(request: Request, status: str = "", provider: str = "",
                     month: str = "", q: str = "", flag: str = ""):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    import csv
    import io
    from datetime import date, timedelta
    cutoff = (date.today() - timedelta(weeks=INSURANCE_OVERDUE_WEEKS)).isoformat()
    claims = db.list_insurance_claims(
        status=status, provider=provider, month=month, q=q.strip(),
        overdue_before=(cutoff if flag == "overdue" else ""))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "Provider", "Patient", "Primary member", "Amount", "Submitted",
                "Status", "Direct Deposit Date", "Cheque Date", "Reference #", "Notes"])
    for c in claims:
        w.writerow([
            (c.get("claim_date") or "")[:10], c.get("provider") or "",
            c.get("patient_name") or "", c.get("primary_member") or "",
            ("%.2f" % c["amount"]) if c.get("amount") is not None else "",
            "Yes" if c.get("submitted") else "", c.get("status") or "",
            (c.get("direct_deposit_date") or "")[:10], (c.get("cheque_date") or "")[:10],
            c.get("claim_ref") or "", (c.get("notes") or "").replace("\n", " ").strip(),
        ])
    label = month or ("overdue" if flag == "overdue" else (status.lower() if status else "all"))
    fname = f"insurance-claims-{label}.csv"
    return PlainTextResponse(buf.getvalue(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.post("/insurance")
async def insurance_create(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    form = await request.form()
    name = (form.get("patient_name") or "").strip()
    if not name and (form.get("amount") or "").strip() == "":
        request.session["insurance_flash"] = {"ok": False, "msg": "Add at least a patient name or amount."}
        return RedirectResponse("/insurance", status_code=303)
    pid = form.get("patient_id")
    provider = form.get("provider")
    if provider == "__other__":
        provider = (form.get("provider_other") or "").strip()
    db.add_insurance_claim(
        created_by=user["email"], patient_name=name,
        patient_id=int(pid) if (pid or "").isdigit() else None,
        primary_member=form.get("primary_member"),
        provider=provider, amount=form.get("amount"),
        claim_date=form.get("claim_date"), status=form.get("status") or "Unpaid",
        submitted=form.get("submitted"), claim_ref=form.get("claim_ref"),
        notes=form.get("notes"), source="manual")
    request.session["insurance_flash"] = {"ok": True, "msg": "Claim added."}
    return RedirectResponse("/insurance", status_code=303)


@app.post("/insurance/{cid:int}")
async def insurance_update(request: Request, cid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if not db.get_insurance_claim(cid):
        return JSONResponse({"error": "unknown claim"}, status_code=404)
    form = await request.form()
    # Only update the fields this form actually submitted — otherwise a row that
    # omits an input (e.g. the table has no amount/patient_name box) would blank
    # that column. 'submitted' is special: an unchecked checkbox is absent, which
    # means 0, so we always include it.
    editable = ("provider", "amount", "claim_date", "status", "direct_deposit_date",
                "cheque_date", "claim_ref", "notes", "patient_name", "primary_member")
    fields = {k: form.get(k) for k in editable if k in form}
    fields["submitted"] = form.get("submitted")
    db.update_insurance_claim(cid, **fields)
    request.session["insurance_flash"] = {"ok": True, "msg": "Claim updated."}
    back = form.get("back") or "/insurance"
    return RedirectResponse(back, status_code=303)


@app.post("/insurance/{cid:int}/delete")
def insurance_delete(request: Request, cid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    db.delete_insurance_claim(cid)
    request.session["insurance_flash"] = {"ok": True, "msg": "Claim removed."}
    return RedirectResponse("/insurance", status_code=303)


import lightspeed as lightspeed_svc


@app.get("/admin/lightspeed", response_class=HTMLResponse)
def lightspeed_admin(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    auth = db.get_lightspeed_auth()
    return templates.TemplateResponse("lightspeed_admin.html", _ctx(
        request, user,
        oauth_configured=config.lightspeed_oauth_configured(),
        connected=config.lightspeed_enabled(),
        auth=auth,
        redirect_uri=config.LIGHTSPEED_REDIRECT_URI,
        sales_count=db.count_lightspeed_sales(),
        unmatched_count=len(db.list_unmatched_sales(limit=100000)),
        sync_state=db.lightspeed_sync_status(),
        sync_job=_ls_sync,
        flash=request.session.pop("lightspeed_flash", None)))


@app.get("/admin/lightspeed/connect")
def lightspeed_connect(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    if not config.lightspeed_oauth_configured():
        request.session["lightspeed_flash"] = {"ok": False,
            "msg": "Set LIGHTSPEED_CLIENT_ID and LIGHTSPEED_CLIENT_SECRET first."}
        return RedirectResponse("/admin/lightspeed", status_code=303)
    import secrets
    state = secrets.token_urlsafe(24)
    request.session["ls_oauth_state"] = state
    return RedirectResponse(lightspeed_svc.authorize_url(state), status_code=303)


@app.get("/admin/lightspeed/callback")
def lightspeed_callback(request: Request, code: str = "", state: str = "",
                        domain_prefix: str = "", error: str = ""):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    expected = request.session.pop("ls_oauth_state", None)
    if error:
        request.session["lightspeed_flash"] = {"ok": False, "msg": f"Lightspeed declined: {error}"}
        return RedirectResponse("/admin/lightspeed", status_code=303)
    if not state or state != expected:
        request.session["lightspeed_flash"] = {"ok": False,
            "msg": "Connection check failed (state mismatch). Please try connecting again."}
        return RedirectResponse("/admin/lightspeed", status_code=303)
    try:
        lightspeed_svc.exchange_code(code, domain_prefix)
        request.session["lightspeed_flash"] = {"ok": True,
            "msg": f"Connected to Lightspeed ({domain_prefix}). You can run a sync now."}
    except lightspeed_svc.LightspeedError as e:
        request.session["lightspeed_flash"] = {"ok": False, "msg": f"Couldn't connect: {e}"}
    return RedirectResponse("/admin/lightspeed", status_code=303)


@app.post("/admin/lightspeed/disconnect")
def lightspeed_disconnect(request: Request):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    db.clear_lightspeed_auth()
    request.session["lightspeed_flash"] = {"ok": True, "msg": "Disconnected from Lightspeed."}
    return RedirectResponse("/admin/lightspeed", status_code=303)


# Tracks a background "Sync now" run so two don't overlap and the admin page can
# report progress.
_ls_sync = {"running": False, "result": None, "error": None, "started_at": None}


@app.post("/admin/lightspeed/sync")
def lightspeed_sync_now(request: Request, backfill: str = Form("")):
    user, resp = _guard(request, "manage_settings")
    if resp:
        return resp
    if not config.lightspeed_enabled():
        request.session["lightspeed_flash"] = {"ok": False, "msg": "Connect to Lightspeed first."}
        return RedirectResponse("/admin/lightspeed", status_code=303)
    if _ls_sync["running"]:
        request.session["lightspeed_flash"] = {"ok": False, "msg": "A sync is already running — give it a moment."}
        return RedirectResponse("/admin/lightspeed", status_code=303)
    bf = bool(backfill)

    def _job():
        import threading  # noqa: F401 (kept local; import side-effect only)
        import sync_lightspeed
        _ls_sync.update(running=True, error=None, started_at=datetime.now().isoformat(timespec="seconds"))
        try:
            _ls_sync["result"] = sync_lightspeed.run_sync(backfill=bf)
        except Exception as exc:  # noqa: BLE001
            _ls_sync["error"] = str(exc)
        finally:
            _ls_sync["running"] = False

    import threading
    threading.Thread(target=_job, daemon=True).start()
    request.session["lightspeed_flash"] = {
        "ok": True, "msg": ("Full backfill started" if bf else "Sync started") + " — refresh in a moment to see the results."}
    return RedirectResponse("/admin/lightspeed", status_code=303)


@app.get("/insurance/reconcile", response_class=HTMLResponse)
def insurance_reconcile(request: Request, window: int = 45):
    """Compression-garment POS sales checked against logged insurance claims, so
    staff can catch sales that were never billed/claimed."""
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    window = max(1, min(365, window))
    # Claim dates per patient (once), to check each sale against.
    claims_by_patient: dict = {}
    for c in db.list_insurance_claims(limit=100000):
        if c.get("patient_id") and (c.get("claim_date") or "").strip():
            claims_by_patient.setdefault(c["patient_id"], []).append(c["claim_date"][:10])
    sales = db.list_compression_sales(matched_only=False)
    rows, gaps, unlinked = [], 0, 0
    for s in sales:
        pid = s.get("patient_id")
        sdate = (s.get("sale_date") or "")[:10]
        row = {"sale": s, "patient": db.get_patient(pid) if pid else None,
               "sale_date": sdate, "status": "ok", "matched_claim": None}
        if not pid:
            row["status"] = "unlinked"; unlinked += 1
        else:
            near = None
            if sdate:
                sd = date.fromisoformat(sdate)
                for cd in claims_by_patient.get(pid, []):
                    try:
                        if abs((date.fromisoformat(cd) - sd).days) <= window:
                            near = cd; break
                    except ValueError:
                        continue
            if near:
                row["matched_claim"] = near
            else:
                row["status"] = "gap"; gaps += 1
        rows.append(row)
    return templates.TemplateResponse("insurance_reconcile.html", _ctx(
        request, user, rows=rows, gaps=gaps, unlinked=unlinked, window=window,
        total=len(rows), lightspeed_on=config.lightspeed_enabled(),
        flash=request.session.pop("insurance_flash", None)))


def _report_range(preset: str) -> tuple[str, str, str]:
    """Return (start, end, label) ISO dates for a named preset. `end` is today."""
    today = date.today()
    end = today.isoformat()
    p = (preset or "this_month").lower()
    if p == "last_month":
        first_this = today.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        start = last_prev.replace(day=1).isoformat()
        end = last_prev.isoformat()
        label = last_prev.strftime("%B %Y")
    elif p == "3m":
        start = (today.replace(day=1) - timedelta(days=62)).replace(day=1).isoformat()
        label = "Last 3 months"
    elif p == "6m":
        start = (today.replace(day=1) - timedelta(days=170)).replace(day=1).isoformat()
        label = "Last 6 months"
    elif p == "12m":
        start = (today.replace(day=1) - timedelta(days=350)).replace(day=1).isoformat()
        label = "Last 12 months"
    elif p == "ytd":
        start = today.replace(month=1, day=1).isoformat()
        label = f"Year to date ({today.year})"
    elif p == "all":
        start = "2000-01-01"
        label = "All time"
    else:  # this_month
        start = today.replace(day=1).isoformat()
        label = today.strftime("%B %Y")
        p = "this_month"
    return start, end, label


def _report_prev_range(preset: str, start: str, end: str):
    """The comparable preceding period for a preset, as (start, end) ISO dates, or
    None when a comparison doesn't apply (all-time)."""
    s = date.fromisoformat(start)
    e = date.fromisoformat(end)
    p = (preset or "").lower()
    if p == "all":
        return None
    if p == "this_month":
        # month-to-date vs the same number of days into the previous month
        prev_first = (s - timedelta(days=1)).replace(day=1)
        prev_last = s - timedelta(days=1)
        cand = prev_first + timedelta(days=(e - s).days)
        return prev_first.isoformat(), min(cand, prev_last).isoformat()
    if p == "last_month":
        # the full calendar month before last month
        prev_last = s - timedelta(days=1)
        return prev_last.replace(day=1).isoformat(), prev_last.isoformat()
    if p == "ytd":
        # the same span one year earlier (year over year)
        try:
            return s.replace(year=s.year - 1).isoformat(), e.replace(year=e.year - 1).isoformat()
        except ValueError:  # Feb 29
            return s.replace(year=s.year - 1).isoformat(), e.replace(day=28, year=e.year - 1).isoformat()
    # 3m / 6m / 12m: the equal-length window immediately before `start`
    length = (e - s).days
    pend = s - timedelta(days=1)
    return (pend - timedelta(days=length)).isoformat(), pend.isoformat()


def _delta(cur, prev):
    """A change descriptor from prev -> cur for display, or None if no previous."""
    if prev is None:
        return None
    diff = round(cur - prev, 2)
    pct = round(100 * diff / prev, 1) if prev else None
    return {"prev": prev, "diff": diff, "pct": pct,
            "dir": "up" if diff > 0.005 else ("down" if diff < -0.005 else "flat")}


@app.get("/reports", response_class=HTMLResponse)
def reports_pos(request: Request, range: str = "this_month", window: int = 45):
    """Lightspeed POS reporting: revenue, orders, AOV, compression units, buyer
    mix, claim-capture rate, a 12-month revenue trend and top products."""
    user, resp = _guard(request, "view_reports")
    if resp:
        return resp
    presets = [("this_month", "This month"), ("last_month", "Last month"),
               ("3m", "Last 3 months"), ("6m", "Last 6 months"),
               ("12m", "Last 12 months"), ("ytd", "Year to date"), ("all", "All time")]
    valid = {k for k, _ in presets}
    if range not in valid:
        range = "this_month"
    start, end, label = _report_range(range)
    window = max(1, min(365, window))

    summary = db.pos_revenue_summary(start, end)
    comp = db.pos_compression_units(start, end)
    mix = db.pos_buyer_mix(start, end)
    top = db.pos_top_products(start, end, limit=10)
    monthly = db.pos_monthly_revenue(12)
    max_month_rev = max((m["revenue"] for m in monthly), default=0) or 1

    # Period-over-period comparison (vs the previous comparable period).
    prev = _report_prev_range(range, start, end)
    deltas, prev_products, cmp_label = None, {}, None
    if prev:
        pstart, pend = prev
        prev_summary = db.pos_revenue_summary(pstart, pend)
        prev_comp = db.pos_compression_units(pstart, pend)
        prev_products = db.pos_product_totals(pstart, pend)
        cmp_label = ("vs previous month" if range in ("this_month", "last_month")
                     else "vs last year" if range == "ytd" else "vs previous period")
        deltas = {
            "revenue": _delta(summary["revenue"], prev_summary["revenue"]),
            "orders": _delta(summary["orders"], prev_summary["orders"]),
            "aov": _delta(summary["aov"], prev_summary["aov"]),
            "comp_units": _delta(comp["units"], prev_comp["units"]),
            "comp_revenue": _delta(comp["revenue"], prev_comp["revenue"]),
        }
    # Attach each top product's change vs the previous period.
    for pr in top:
        pv = prev_products.get((pr["name"] or "").lower())
        pr["prev_revenue"] = pv["revenue"] if pv else 0.0
        pr["prev_units"] = pv["units"] if pv else 0.0
        pr["rev_delta"] = round(pr["revenue"] - pr["prev_revenue"], 2)
        pr["unit_delta"] = round(pr["units"] - pr["prev_units"], 1)
        pr["is_new"] = (pv is None)

    # Claim-capture rate: of compression sales matched to a patient in the period,
    # how many have an insurance claim within `window` days of the sale.
    claims_by_patient: dict = {}
    for c in db.list_insurance_claims(limit=100000):
        if c.get("patient_id") and (c.get("claim_date") or "").strip():
            claims_by_patient.setdefault(c["patient_id"], []).append(c["claim_date"][:10])
    comp_sales = db.pos_compression_sales_in_range(start, end)
    matched_sales = [s for s in comp_sales if s.get("patient_id")]
    with_claim = 0
    for s in matched_sales:
        sdate = (s.get("sale_date") or "")[:10]
        if not sdate:
            continue
        try:
            sd = date.fromisoformat(sdate)
        except ValueError:
            continue
        for cd in claims_by_patient.get(s["patient_id"], []):
            try:
                if abs((date.fromisoformat(cd) - sd).days) <= window:
                    with_claim += 1
                    break
            except ValueError:
                continue
    capture = {
        "compression_sales": len(comp_sales),
        "matched": len(matched_sales),
        "unlinked": len(comp_sales) - len(matched_sales),
        "with_claim": with_claim,
        "rate": round(100 * with_claim / len(matched_sales), 1) if matched_sales else None,
    }

    return templates.TemplateResponse("reports.html", _ctx(
        request, user, app_version=app.version, lightspeed_on=config.lightspeed_enabled(),
        presets=presets, active_range=range, range_label=label,
        start=start, end=end, window=window,
        summary=summary, comp=comp, mix=mix, top=top,
        monthly=monthly, max_month_rev=max_month_rev, capture=capture,
        deltas=deltas, cmp_label=cmp_label))


@app.get("/insurance/settings", response_class=HTMLResponse)
def insurance_settings(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    return templates.TemplateResponse("insurance_settings.html", _ctx(
        request, user, providers=db.list_insurance_providers(active_only=False)))


@app.post("/insurance/providers")
async def insurance_provider_add(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    form = await request.form()
    db.add_insurance_provider(form.get("code") or "", form.get("label") or "")
    return RedirectResponse("/insurance/settings", status_code=303)


@app.post("/insurance/providers/{pid:int}")
async def insurance_provider_update(request: Request, pid: int):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    form = await request.form()
    if form.get("action") == "delete":
        db.delete_insurance_provider(pid)
    else:
        db.update_insurance_provider(pid, code=form.get("code"), label=form.get("label"),
                                     active=1 if form.get("active") else 0)
    return RedirectResponse("/insurance/settings", status_code=303)


@app.post("/patients/{patient_id}/edit")
def patient_edit(request: Request, patient_id: int, first_name: str = Form(""),
                 middle_name: str = Form(""),
                 last_name: str = Form(""), email: str = Form(""), phone: str = Form(""),
                 dob: str = Form(""), notes: str = Form(""), ghl_contact_id: str = Form("")):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    db.update_patient(patient_id, first_name=first_name, middle_name=middle_name,
                      last_name=last_name, email=email,
                      phone=phone, dob=dob, notes=notes, ghl_contact_id=ghl_contact_id)
    request.session["patients_flash"] = {"ok": True, "msg": "Patient details updated."}
    return RedirectResponse(f"/patients/{patient_id}", status_code=303)


@app.post("/patients/import-ghl")
def patients_import_ghl(request: Request):
    user, resp = _guard(request, "manage_patients")
    if resp:
        return resp
    if not config.ghl_contacts_enabled():
        request.session["patients_flash"] = {"ok": False, "msg": "GoHighLevel isn't connected, so there's nothing to import."}
        return RedirectResponse("/patients", status_code=303)
    try:
        contacts = ghl.list_all_contacts(config.reminder_location_id())
    except Exception as exc:  # noqa: BLE001
        request.session["patients_flash"] = {"ok": False, "msg": f"Couldn't reach GoHighLevel: {exc}"}
        return RedirectResponse("/patients", status_code=303)
    added, updated = 0, 0
    for c in contacts:
        first = c.get("first_name") or ""
        last = c.get("last_name") or ""
        if not (first or last) and c.get("name"):
            parts = c["name"].split(" ", 1)
            first = parts[0]
            last = parts[1] if len(parts) > 1 else ""
        existing = db.get_patient_by_ghl(c["id"])
        if existing:
            db.update_patient(existing["id"], first_name=first or existing["first_name"],
                              last_name=last or existing["last_name"],
                              email=c.get("email") or existing.get("email") or "",
                              phone=c.get("phone") or existing.get("phone") or "")
            updated += 1
        else:
            db.create_patient(first, last, c.get("email") or "", c.get("phone") or "",
                              ghl_contact_id=c["id"], created_by=f"ghl-import:{user['email']}")
            added += 1
    request.session["patients_flash"] = {
        "ok": True,
        "msg": f"Imported from GoHighLevel: {added} new, {updated} updated ({len(contacts)} contacts seen)."}
    return RedirectResponse("/patients", status_code=303)


# --- Progress photos: capture + serve ----------------------------------------
@app.get("/photos", response_class=HTMLResponse)
def photos_capture(request: Request, patient_id: int = 0):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    preset = db.get_patient(patient_id) if patient_id else None
    return templates.TemplateResponse(
        "photos_capture.html",
        _ctx(request, user, positions=db.list_photo_positions(active_only=True),
             procedures=db.list_photo_procedures(active_only=True),
             today=date.today().isoformat(),
             preset_patient=({"id": preset["id"], "label": _patient_label(preset)} if preset else None)),
    )


@app.post("/photos/upload")
async def photos_upload(request: Request, patient_id: int = Form(...),
                        position_id: int = Form(...), image: UploadFile = File(...),
                        procedure: str = Form(""), taken_on: str = Form("")):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    patient = db.get_patient(patient_id)
    position = db.get_photo_position(position_id)
    if not patient or not position:
        return JSONResponse({"error": "Unknown patient or position."}, status_code=400)
    data = await image.read()
    if not data:
        return JSONResponse({"error": "No image received."}, status_code=400)
    prev = db.latest_patient_photo(patient_id, position_id)
    try:
        meta = photos_svc.store(patient, position, data, taken_by=user["email"],
                                prev_std_rel=(prev["std_path"] if prev else None))
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"Couldn't process the image: {exc}"}, status_code=500)
    taken_on = (taken_on or "").strip()
    try:
        if taken_on:
            date.fromisoformat(taken_on)
    except ValueError:
        taken_on = ""
    photo_id = db.add_patient_photo(
        patient_id, position_id, position["name"], meta["orig_path"], meta["std_path"],
        meta["thumb_path"], meta["width"], meta["height"], meta["framing_score"],
        meta["framing_note"], user["email"], content_hash=meta.get("content_hash", ""),
        procedure=(procedure or "").strip(), taken_on=taken_on)
    return {
        "ok": True, "photo_id": photo_id,
        "framing_score": meta["framing_score"], "framing_note": meta["framing_note"],
        "thumb_url": f"/photos/thumb/{photo_id}", "std_url": f"/photos/file/{photo_id}",
        "position": position["name"],
    }


@app.post("/photos/headshot")
async def photos_capture_headshot(request: Request, patient_id: int = Form(...),
                                  image: UploadFile = File(...)):
    """Capture a profile headshot from the photo-capture screen (JSON reply, so
    the capture flow handles it like a position shot)."""
    user, resp = _guard(request, "manage_photos")
    if resp:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    patient = db.get_patient(patient_id)
    if not patient:
        return JSONResponse({"error": "Unknown patient."}, status_code=400)
    data = await image.read()
    if not data:
        return JSONResponse({"error": "No image received."}, status_code=400)
    try:
        saved = photos_svc.store_headshot(patient, data)
        db.set_patient_headshot(patient_id, saved["headshot_path"], saved["thumb_path"])
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": f"Couldn't save headshot: {exc}"}, status_code=500)
    return {
        "ok": True, "framing_score": None, "framing_note": "Profile headshot saved.",
        "thumb_url": f"/patients/{patient_id}/headshot?v={datetime.now().timestamp()}",
        "std_url": f"/patients/{patient_id}/headshot?full=1&v={datetime.now().timestamp()}",
        "position": "Headshot",
    }


@app.get("/api/photos/latest")
def api_photos_latest(request: Request, patient_id: int, position_id: int):
    if not auth.current_user(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    ph = db.latest_patient_photo(patient_id, position_id)
    if not ph:
        return {"photo": None}
    return {"photo": {"id": ph["id"], "std_url": f"/photos/file/{ph['id']}",
                      "thumb_url": f"/photos/thumb/{ph['id']}", "created_at": ph["created_at"]}}


@app.get("/photos/file/{photo_id}")
def photos_file(request: Request, photo_id: int):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    ph = db.get_patient_photo(photo_id)
    if not ph:
        return JSONResponse({"error": "not found"}, status_code=404)
    return _photo_file_response(ph["std_path"])


@app.get("/photos/thumb/{photo_id}")
def photos_thumb(request: Request, photo_id: int):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    ph = db.get_patient_photo(photo_id)
    if not ph:
        return JSONResponse({"error": "not found"}, status_code=404)
    # Prefer the thumbnail, but fall back to the full image if the thumb file is
    # missing, so a lost/!generated thumbnail never shows as a broken image.
    rel = ph["thumb_path"] or ph["std_path"]
    try:
        if rel and not photos_svc.abs_path(rel).exists():
            rel = ph["std_path"] or ph["orig_path"] or rel
    except Exception:  # noqa: BLE001
        pass
    return _photo_file_response(rel)


def _photo_norm_response(rel_path: str):
    """Serve a stored image with lighting evened out (computed on the fly)."""
    data = photos_svc.even_lighting_bytes(rel_path) if rel_path else None
    if data is None:
        return _photo_file_response(rel_path)   # fall back to the untouched image
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=3600"})


@app.get("/photos/norm/{photo_id}")
def photos_norm(request: Request, photo_id: int):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    ph = db.get_patient_photo(photo_id)
    if not ph:
        return JSONResponse({"error": "not found"}, status_code=404)
    return _photo_norm_response(ph["std_path"])


@app.get("/photos/normthumb/{photo_id}")
def photos_normthumb(request: Request, photo_id: int):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    ph = db.get_patient_photo(photo_id)
    if not ph:
        return JSONResponse({"error": "not found"}, status_code=404)
    return _photo_norm_response(ph["thumb_path"] or ph["std_path"])


@app.get("/photos/orig/{photo_id}")
def photos_orig(request: Request, photo_id: int):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    ph = db.get_patient_photo(photo_id)
    if not ph:
        return JSONResponse({"error": "not found"}, status_code=404)
    return _photo_file_response(ph["orig_path"] or ph["std_path"], download_name=f"photo-{photo_id}.jpg")


@app.post("/photos/{photo_id}/date")
async def photos_set_date(request: Request, photo_id: int):
    """Edit the date a photo was taken, from the patient record."""
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    ph = db.get_patient_photo(photo_id)
    if ph:
        form = await request.form()
        if db.update_patient_photo_date(photo_id, form.get("taken_on") or ""):
            request.session["patients_flash"] = {"ok": True, "msg": "Photo date updated."}
        else:
            request.session["patients_flash"] = {"ok": False, "msg": "Enter a valid date."}
    back = request.query_params.get("back") or (f"/patients/{ph['patient_id']}" if ph else "/patients")
    return RedirectResponse(back, status_code=303)


@app.post("/photos/{photo_id}/delete")
def photos_delete(request: Request, photo_id: int):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    ph = db.get_patient_photo(photo_id)
    if ph:
        photos_svc.delete_files(ph.get("std_path"), ph.get("thumb_path"), ph.get("orig_path"))
        db.delete_patient_photo(photo_id)
        request.session["patients_flash"] = {"ok": True, "msg": "Photo deleted."}
    back = request.query_params.get("back") or (f"/patients/{ph['patient_id']}" if ph else "/patients")
    return RedirectResponse(back, status_code=303)


# --- Photo positions (managed in the backend) --------------------------------
def _position_guide_rel(position_id: int, ext: str) -> str:
    return f"_guides/pos-{position_id}{ext}"


@app.get("/photos/guide/{position_id}")
def photos_guide(request: Request, position_id: int):
    """Serve an uploaded pose-guide image (stored under the photo root)."""
    if not auth.current_user(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    pos = db.get_photo_position(position_id)
    if not pos or not (pos.get("guide_image") or "").startswith("stored:"):
        return JSONResponse({"error": "not found"}, status_code=404)
    rel = pos["guide_image"].split("stored:", 1)[1]
    try:
        path = photos_svc.abs_path(rel)
    except Exception:  # noqa: BLE001
        return JSONResponse({"error": "bad path"}, status_code=400)
    if not path.exists():
        return JSONResponse({"error": "not found"}, status_code=404)
    mt = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    return FileResponse(str(path), media_type=mt, headers={"Cache-Control": "private, max-age=600"})


@app.get("/photos/positions", response_class=HTMLResponse)
def photos_positions(request: Request):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    return templates.TemplateResponse(
        "photos_positions.html",
        _ctx(request, user, positions=db.list_photo_positions(active_only=False),
             samples=db.position_photo_samples(),
             procedures=db.list_photo_procedures(active_only=False),
             flash=request.session.pop("positions_flash", None)),
    )


@app.post("/photos/procedures")
async def photos_procedures_save(request: Request):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    form = await request.form()
    pid = form.get("procedure_id")
    if form.get("action") == "add":
        db.add_photo_procedure(form.get("name") or "")
    elif pid and (pid or "").isdigit():
        if form.get("action") == "delete":
            db.delete_photo_procedure(int(pid))
        else:
            db.update_photo_procedure(int(pid), name=form.get("name"),
                                      active=1 if form.get("active") else 0)
    request.session["positions_flash"] = {"ok": True, "msg": "Procedures updated."}
    return RedirectResponse("/photos/positions#procedures", status_code=303)


@app.post("/photos/positions/save")
async def photos_positions_save(request: Request, position_id: int = Form(0),
                                name: str = Form(...), body_area: str = Form("leg"),
                                aspect: str = Form("3:4"), sort_order: int = Form(0),
                                active: str = Form("on"), guide: UploadFile = File(None)):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    try:
        aw, ah = (int(x) for x in aspect.split(":", 1))
    except Exception:  # noqa: BLE001
        aw, ah = 3, 4
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-") or "position"
    is_active = 1 if active in ("on", "1", "true", "yes") else 0

    if position_id:
        db.update_photo_position(position_id, name=name.strip(), slug=slug, body_area=body_area,
                                 aspect_w=aw, aspect_h=ah, sort_order=sort_order, active=is_active)
        pid = position_id
    else:
        pid = db.create_photo_position(name.strip(), slug, body_area, aw, ah, "", sort_order)

    # Optional pose-guide image upload → stored under the photo root (NOT static,
    # so update.command never wipes it).
    if guide is not None:
        data = await guide.read()
        if data:
            ext = ".png" if (guide.content_type or "").endswith("png") else ".jpg"
            rel = _position_guide_rel(pid, ext)
            dest = photos_svc.root() / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            db.update_photo_position(pid, guide_image=f"stored:{rel}")

    request.session["positions_flash"] = {"ok": True, "msg": "Position saved."}
    return RedirectResponse("/photos/positions", status_code=303)


@app.post("/photos/positions/{position_id}/delete")
def photos_positions_delete(request: Request, position_id: int):
    user, resp = _guard(request, "manage_photos")
    if resp:
        return resp
    db.delete_photo_position(position_id)
    request.session["positions_flash"] = {"ok": True, "msg": "Position removed."}
    return RedirectResponse("/photos/positions", status_code=303)
