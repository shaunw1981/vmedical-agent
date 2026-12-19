"""
config.py — central settings and the permission (roles) rules.

Everything configurable lives in the .env file; this module reads it and also
defines the three access levels and what each one can do. As we add features
later, we mostly just add new capability names here and grant them to roles.
"""

import os

from dotenv import load_dotenv

load_dotenv()

# --- Basic app settings ------------------------------------------------------
# The public web address of the dashboard (the secure Cloudflare Tunnel URL).
# Used to build the Google login redirect. Example: https://spa.example.com
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")

# Secret used to sign login cookies. Set a long random value in .env.
SESSION_SECRET = os.environ.get("SESSION_SECRET", "change-me-please")

# Where patient progress photos are stored ON THIS MAC. Everything stays local —
# nothing is ever uploaded off the machine. Defaults to the app's data/photos
# folder. You can point it at an external/encrypted drive via PHOTOS_PATH in .env.
PHOTOS_PATH = os.environ.get("PHOTOS_PATH", "").strip()


def photos_path() -> str:
    """Absolute path to the local photo store (created on first use)."""
    import os.path as _p
    base = PHOTOS_PATH or _p.join(_p.dirname(_p.abspath(__file__)), "data", "photos")
    return base

# Allow logins from this Google Workspace domain (e.g. "vmedical.ca"). You can
# list more than one, separated by commas. Leave blank to allow any Google
# account (not recommended for production).
_domains_raw = os.environ.get("ALLOWED_EMAIL_DOMAIN", "").strip().lower()
ALLOWED_EMAIL_DOMAINS = [d.strip() for d in _domains_raw.split(",") if d.strip()]

# Extra individual emails that are always allowed even if their domain isn't in
# the list above — handy for an outside admin/consultant. Comma-separated.
_extra_raw = os.environ.get("EXTRA_ALLOWED_EMAILS", "").strip().lower()
EXTRA_ALLOWED_EMAILS = [e.strip() for e in _extra_raw.split(",") if e.strip()]

# The email that should automatically be the Super Admin on first login. This
# email is always allowed to sign in, even if its domain isn't listed above.
SUPER_ADMIN_EMAIL = os.environ.get("SUPER_ADMIN_EMAIL", "").strip().lower()

# Google OAuth credentials (from Google Cloud Console).
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()

# Optional shared secret so only GoHighLevel can post to the call webhook.
GHL_WEBHOOK_SECRET = os.environ.get("GHL_WEBHOOK_SECRET", "").strip()

# --- Website contact form ----------------------------------------------------
# The new Valley Medical website POSTs each contact-form submission to
# /webhook/website/contact. Set a shared secret and have the site include it as
# ?secret=... or an x-webhook-secret header; leave blank to accept unsigned posts
# (fine for local testing, not recommended in production).
WEBSITE_WEBHOOK_SECRET = os.environ.get("WEBSITE_WEBHOOK_SECRET", "").strip()
# Where to email a heads-up when a new website enquiry arrives. Defaults to the
# same inbox Charlie escalates to; set WEBSITE_NOTIFY_EMAIL to override.
WEBSITE_NOTIFY_EMAIL = os.environ.get("WEBSITE_NOTIFY_EMAIL", "").strip()

# --- GoHighLevel social metrics (Social Planner API) -------------------------
# A sub-account Private Integration Token (GHL -> Settings -> Private
# Integrations) with the read-only Social Planner scopes
# ("View Social Planner Accounts" + "View Social Planner Posts"). Leave blank
# to keep the Social tab in its "not connected yet" setup state.
GHL_API_TOKEN = os.environ.get("GHL_API_TOKEN", "").strip()
GHL_API_BASE = os.environ.get(
    "GHL_API_BASE", "https://services.leadconnectorhq.com"
).rstrip("/")
GHL_API_VERSION = os.environ.get("GHL_API_VERSION", "2021-07-28").strip()

# One or more GHL location (sub-account) ids whose social pages to show.
# Optionally label each so the dashboard reads nicely. Comma-separated:
#   GHL_LOCATIONS=abc123def456
#   GHL_LOCATIONS=Kentville=abc123,New Minas=def456
_locs_raw = os.environ.get("GHL_LOCATIONS", "").strip()
GHL_LOCATIONS: list[dict] = []
for _part in _locs_raw.split(","):
    _part = _part.strip()
    if not _part:
        continue
    if "=" in _part:
        _label, _lid = _part.split("=", 1)
        GHL_LOCATIONS.append({"label": _label.strip(), "id": _lid.strip()})
    else:
        GHL_LOCATIONS.append({"label": "", "id": _part})


def ghl_social_enabled() -> bool:
    """True once a token and at least one location id are configured."""
    return bool(GHL_API_TOKEN and GHL_LOCATIONS)


# --- Appointment reminders ---------------------------------------------------
# The clinic's timezone, used when handing an appointment time to GoHighLevel
# (so "2pm" means 2pm at the clinic, not UTC). Any IANA name works, e.g.
# America/Halifax, America/Toronto, America/Vancouver.
CLINIC_TIMEZONE = os.environ.get("TIMEZONE", "America/Halifax").strip() or "America/Halifax"

# The GHL location (sub-account) that contacts + workflows live in for reminders.
# Defaults to the first GHL_LOCATIONS entry; override with GHL_REMINDER_LOCATION.
_REMINDER_LOCATION = os.environ.get("GHL_REMINDER_LOCATION", "").strip()

# The appointment types the team can pick from. Each drops the contact into the
# matching GoHighLevel workflow (mapped in-app on the Reminder settings page).
# (stable_key, display label) — keys are stored, so don't rename them casually.
APPOINTMENT_TYPES: list[tuple[str, str]] = [
    ("spa_aesthetics_laser", "Spa/Aesthetics/Laser"),
    ("sclerotherapy", "Sclerotherapy"),
    ("evlt", "EVLT"),
    ("consult_dr_davidson", "Consultation Dr Davidson"),
    ("ultrasound", "Ultrasound"),
    ("compression_brace_fitting", "Compression/Brace Fitting"),
]
APPOINTMENT_TYPE_LABELS = dict(APPOINTMENT_TYPES)

# The clinic's actual GoHighLevel workflow for each type. Used as the default
# mapping so reminders work out of the box; can be overridden in-app under
# Reminders → Reminder settings.
DEFAULT_APPOINTMENT_WORKFLOWS = {
    "spa_aesthetics_laser": "cdbad5bf-4259-4f2c-803d-ae76453844d5",
    "sclerotherapy": "e92f01cf-c8f0-439e-b212-08d03d80523f",
    "evlt": "08526574-5694-415b-8638-ffaf89c94fde",
    "consult_dr_davidson": "3df3e2f8-fbc8-4e9b-ae8d-30ff58751bf8",
    "ultrasound": "30e0614e-0c6e-44bf-89bd-8b3c3e8eda0f",
    "compression_brace_fitting": "6ae719b1-9d50-4f85-9757-f195d96db40f",
}

# How long a booked appointment lasts (minutes), used to set its end time when
# we also create the appointment on the contact's GHL record.
APPOINTMENT_DURATION_MINUTES = int(
    os.environ.get("APPOINTMENT_DURATION_MINUTES", "60") or "60"
)

# Optional API key so a future Chrome extension can call the JSON endpoints
# (contact lookup + schedule reminder) without a browser session. Leave blank
# to keep those endpoints session-only.
DASHBOARD_API_KEY = os.environ.get("DASHBOARD_API_KEY", "").strip()


def reminder_location_id() -> str:
    """The GHL sub-account id used for reminder contacts/workflows."""
    if _REMINDER_LOCATION:
        return _REMINDER_LOCATION
    return GHL_LOCATIONS[0]["id"] if GHL_LOCATIONS else ""


def ghl_contacts_enabled() -> bool:
    """True once a token and a reminder location are configured."""
    return bool(GHL_API_TOKEN and reminder_location_id())


# --- Lightspeed X-Series (POS) -----------------------------------------------
# VMedical's Lightspeed subdomain, e.g. "valleymedical" for
# valleymedical.retail.lightspeed.app. Phase 1 uses a Personal token; OAuth
# (client id/secret + refresh token) can be added later for multi-retailer use.
LIGHTSPEED_DOMAIN_PREFIX = os.environ.get("LIGHTSPEED_DOMAIN_PREFIX", "").strip()
LIGHTSPEED_PERSONAL_TOKEN = os.environ.get("LIGHTSPEED_PERSONAL_TOKEN", "").strip()
LIGHTSPEED_API_VERSION = os.environ.get("LIGHTSPEED_API_VERSION", "2.0").strip() or "2.0"
LIGHTSPEED_WEBHOOK_SECRET = os.environ.get("LIGHTSPEED_WEBHOOK_SECRET", "").strip()

# OAuth 2.0 (the route for Core-plan retailers — personal tokens are Plus-only).
# Register an app in the Lightspeed developer portal to get these; the redirect
# URI must match what you set there (defaults to this dashboard's callback).
LIGHTSPEED_CLIENT_ID = os.environ.get("LIGHTSPEED_CLIENT_ID", "").strip()
LIGHTSPEED_CLIENT_SECRET = os.environ.get("LIGHTSPEED_CLIENT_SECRET", "").strip()
LIGHTSPEED_REDIRECT_URI = (os.environ.get("LIGHTSPEED_REDIRECT_URI", "").strip()
                           or f"{BASE_URL}/admin/lightspeed/callback")
LIGHTSPEED_AUTH_URL = os.environ.get(
    "LIGHTSPEED_AUTH_URL", "https://secure.retail.lightspeed.app/connect").strip()
# Space-separated OAuth scopes to request (leave blank to use the app's default).
LIGHTSPEED_SCOPES = os.environ.get("LIGHTSPEED_SCOPES", "").strip()
# When a Lightspeed customer matches no existing patient, create a patient record
# from it (so their purchases link). On by default; set to 0 to only match.
LIGHTSPEED_AUTO_CREATE_PATIENTS = os.environ.get(
    "LIGHTSPEED_AUTO_CREATE_PATIENTS", "1").strip().lower() not in ("0", "false", "no", "off", "")
# Page size for list calls (X-Series max is 200).
try:
    LIGHTSPEED_PAGE_SIZE = min(200, max(1, int(os.environ.get("LIGHTSPEED_PAGE_SIZE", "200"))))
except ValueError:
    LIGHTSPEED_PAGE_SIZE = 200


def lightspeed_base_url() -> str:
    """Per-retailer API base, e.g. https://valleymedical.retail.lightspeed.app"""
    if not LIGHTSPEED_DOMAIN_PREFIX:
        return ""
    return f"https://{LIGHTSPEED_DOMAIN_PREFIX}.retail.lightspeed.app"


def lightspeed_oauth_configured() -> bool:
    """True once the OAuth app credentials are set (connection still needs the
    one-time authorize step that stores tokens)."""
    return bool(LIGHTSPEED_CLIENT_ID and LIGHTSPEED_CLIENT_SECRET)


def lightspeed_enabled() -> bool:
    """True once we can authenticate: either a personal token (Plus plan) or an
    OAuth app whose tokens have been stored by the connect flow."""
    if LIGHTSPEED_DOMAIN_PREFIX and LIGHTSPEED_PERSONAL_TOKEN:
        return True
    if lightspeed_oauth_configured():
        try:
            import db
            auth = db.get_lightspeed_auth()
            return bool(auth and auth.get("refresh_token"))
        except Exception:  # noqa: BLE001
            return False
    return False


# --- Charlie (the AI assistant) ----------------------------------------------
# Charlie answers the team's questions, grounded in the Obsidian knowledge base.
#
# Two engines are supported, chosen with CHARLIE_PROVIDER:
#   "anthropic" (default) — Claude via the Anthropic API. Needs ANTHROPIC_API_KEY.
#   "ollama"              — a local model (e.g. Qwen) served by Ollama on this
#                           machine. Nothing leaves the box; no API key needed.
CHARLIE_PROVIDER = (os.environ.get("CHARLIE_PROVIDER", "anthropic").strip().lower()
                    or "anthropic")

# Anthropic (cloud) settings. claude-opus-5 is most capable; claude-sonnet-5 is
# cheaper. Only used when a path runs on the "anthropic" provider.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
CHARLIE_MODEL = os.environ.get("CHARLIE_MODEL", "claude-opus-5").strip() or "claude-opus-5"

# Ollama (local) settings. OLLAMA_MODEL must match a tag you've pulled — run
# `ollama list` to see them (e.g. qwen2.5:14b, qwen2.5:7b). OLLAMA_TIMEOUT is in
# seconds; local generation is slower than the cloud, so keep it generous.
OLLAMA_URL = (os.environ.get("OLLAMA_URL", "http://localhost:11434").strip().rstrip("/")
              or "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:14b").strip() or "qwen2.5:14b"
OLLAMA_TIMEOUT = int(os.environ.get("OLLAMA_TIMEOUT", "120") or "120")

# Optional: run the patient-texting path (converse) on a different provider than
# everything else — e.g. keep patient SMS on Anthropic while internal Ask-Charlie
# runs locally on Ollama. Leave blank to use CHARLIE_PROVIDER everywhere.
CHARLIE_CONVERSE_PROVIDER = os.environ.get("CHARLIE_CONVERSE_PROVIDER", "").strip().lower()

# Optional: run blog content generation on a different provider/model than the
# rest — e.g. draft posts with Claude (higher quality) while Ask-Charlie runs
# locally on Ollama. Leave CHARLIE_CONTENT_PROVIDER blank to use CHARLIE_PROVIDER.
# CHARLIE_CONTENT_MODEL overrides the model just for content (e.g. claude-opus-5,
# or qwen2.5:32b); blank falls back to the provider's default model.
CHARLIE_CONTENT_PROVIDER = os.environ.get("CHARLIE_CONTENT_PROVIDER", "").strip().lower()
CHARLIE_CONTENT_MODEL = os.environ.get("CHARLIE_CONTENT_MODEL", "").strip()

CHARLIE_NAME = os.environ.get("CHARLIE_NAME", "Charlie").strip() or "Charlie"


def charlie_provider_for(path: str) -> str:
    """Which engine runs a path: 'ask' (staff Q&A), 'converse' (SMS), 'content' (blog)."""
    if path == "converse" and CHARLIE_CONVERSE_PROVIDER:
        return CHARLIE_CONVERSE_PROVIDER
    if path == "content" and CHARLIE_CONTENT_PROVIDER:
        return CHARLIE_CONTENT_PROVIDER
    return CHARLIE_PROVIDER


def charlie_model_for(path: str) -> str:
    """The model name for a path, honoring per-path overrides."""
    prov = charlie_provider_for(path)
    if path == "content" and CHARLIE_CONTENT_MODEL:
        return CHARLIE_CONTENT_MODEL
    return OLLAMA_MODEL if prov == "ollama" else CHARLIE_MODEL


def content_engine_label() -> str:
    """Human label of the engine drafting blog content, for the editor."""
    prov = charlie_provider_for("content")
    model = charlie_model_for("content")
    return (f"Claude · {model}" if prov == "anthropic" else f"local · {model}")


def charlie_model() -> str:
    """The model name to show in the UI/diagnostics for the primary provider."""
    return OLLAMA_MODEL if CHARLIE_PROVIDER == "ollama" else CHARLIE_MODEL


def charlie_enabled() -> bool:
    """Charlie is ready when it has an engine: a local Ollama, or an Anthropic key."""
    if CHARLIE_PROVIDER == "ollama":
        return True
    return bool(ANTHROPIC_API_KEY)


# Charlie's Inbox: when Charlie converses with a contact by text and isn't sure
# how to answer, she hands off to the team here (and emails this address for
# clarity). Nothing goes to the contact without a team member's click.
INBOX_ESCALATION_EMAIL = os.environ.get(
    "INBOX_ESCALATION_EMAIL", "hello@vmedical.ca"
).strip() or "hello@vmedical.ca"


def charlie_conversations_enabled() -> bool:
    """Charlie can hold text conversations once the AI + the GHL number are set."""
    return bool(charlie_enabled() and ghl_contacts_enabled())

# --- Granola meeting notes ---------------------------------------------------
# Granola records client consults + team meetings and produces an AI summary
# and transcript for each. We read them through Granola's public API using a
# workspace API key (starts with "grn_", created in the Granola desktop app).
# Leave GRANOLA_API_KEY blank to keep the Meetings section in its setup state.
GRANOLA_API_KEY = os.environ.get("GRANOLA_API_KEY", "").strip()
GRANOLA_API_BASE = os.environ.get(
    "GRANOLA_API_BASE", "https://public-api.granola.ai/v1"
).rstrip("/")

# Which Granola folders map to each section. Notes in a "Client Consults" folder
# go to the intake queue; notes in a "Team Meeting" folder go to Team meetings.
# Comma-separated; matching is case-insensitive and forgiving of small variants.
_client_folders_raw = os.environ.get(
    "GRANOLA_CLIENT_FOLDERS", "Client Consults,Client Consult,Client Calls,Client Call"
)
GRANOLA_CLIENT_FOLDERS = [f.strip() for f in _client_folders_raw.split(",") if f.strip()]
_team_folders_raw = os.environ.get(
    "GRANOLA_TEAM_FOLDERS", "Team Meeting,Team Meetings,Staff Meeting,Team/Staff"
)
GRANOLA_TEAM_FOLDERS = [f.strip() for f in _team_folders_raw.split(",") if f.strip()]

# How many days back to pull when syncing meetings from Granola.
GRANOLA_SYNC_DAYS = int(os.environ.get("GRANOLA_SYNC_DAYS", "30") or "30")


def granola_enabled() -> bool:
    return bool(GRANOLA_API_KEY)

# --- Website / WordPress content ---------------------------------------------
# The Content section lets the team draft blog posts with Charlie and push them
# to the WordPress CMS that feeds the (headless) website. Auth uses a WordPress
# Application Password (Users → Profile → Application Passwords, WP 5.6+): create
# one for "Valley Medical Dashboard" and paste it below (spaces are fine).
WORDPRESS_URL = os.environ.get("WORDPRESS_URL", "").strip().rstrip("/")
WORDPRESS_USER = os.environ.get("WORDPRESS_USER", "").strip()
WORDPRESS_APP_PASSWORD = os.environ.get("WORDPRESS_APP_PASSWORD", "").strip()
# Default WordPress author id to attribute posts to (optional; blank = the app
# password's own user).
WORDPRESS_DEFAULT_AUTHOR = os.environ.get("WORDPRESS_DEFAULT_AUTHOR", "").strip()
# Absolute URL of the Valley Medical logo used in the blog template's brand
# header. Leave blank to use the template's default relative path.
WORDPRESS_LOGO_URL = os.environ.get("WORDPRESS_LOGO_URL", "").strip()

# Branding used in outgoing customer emails (e.g. the order-pickup notice).
CLINIC_NAME = os.environ.get("CLINIC_NAME", "Valley Medical").strip() or "Valley Medical"
BRAND_LOGO_URL = os.environ.get("BRAND_LOGO_URL", "").strip() or WORDPRESS_LOGO_URL


def wordpress_enabled() -> bool:
    """True once the WordPress URL + credentials are configured."""
    return bool(WORDPRESS_URL and WORDPRESS_USER and WORDPRESS_APP_PASSWORD)


def content_enabled() -> bool:
    """Content drafting works as long as Charlie has an engine; pushing to the
    site additionally needs WordPress configured."""
    return charlie_enabled()

# --- Email monitor (reads the "AI Call Recap" emails) ------------------------
# The app checks this mailbox on a schedule and turns each new recap email into
# a dashboard message + Obsidian note. Leave IMAP_USER/IMAP_PASSWORD blank to
# turn the email monitor off.
IMAP_HOST = os.environ.get("IMAP_HOST", "imap.gmail.com").strip()
IMAP_PORT = int(os.environ.get("IMAP_PORT", "993") or "993")
IMAP_USER = os.environ.get("IMAP_USER", "").strip()
IMAP_PASSWORD = os.environ.get("IMAP_PASSWORD", "").replace(" ", "").strip()
# Only emails from this sender with this subject prefix are treated as recaps.
RECAP_FROM = os.environ.get("RECAP_FROM", "reply@c.clientconnector.app").strip().lower()
RECAP_SUBJECT_PREFIX = os.environ.get("RECAP_SUBJECT_PREFIX", "AI Call Recap").strip()
# How often to check the inbox, in seconds.
EMAIL_POLL_SECONDS = int(os.environ.get("EMAIL_POLL_SECONDS", "60") or "60")


def email_monitor_enabled() -> bool:
    return bool(IMAP_USER and IMAP_PASSWORD)

# --- Outgoing email (Charlie sends from this mailbox) ------------------------
# Reuses the same Google account + app password as the email monitor above, so
# no extra credential is needed. Charlie only sends after a human approves.
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com"
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or "587")
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip()  # defaults to IMAP_USER
# The address replies to website/enquiry contacts are sent FROM (and Reply-To).
# The sending mailbox must be allowed to send as this address.
CLINIC_REPLY_FROM = os.environ.get("CLINIC_REPLY_FROM", "hello@vmedical.ca").strip() or "hello@vmedical.ca"


def email_send_enabled() -> bool:
    return bool(IMAP_USER and IMAP_PASSWORD)

# --- Roles and permissions ---------------------------------------------------
# The three access levels, highest to lowest.
ROLES = ["super_admin", "spa_manager", "team_member"]
ROLE_LABELS = {
    "super_admin": "Super Admin",
    "spa_manager": "Spa Manager",
    "team_member": "Team Member",
}
DEFAULT_ROLE = "team_member"

# Capabilities = the individual things a person can do. Add to this list as the
# platform grows; then grant them to roles in ROLE_CAPABILITIES below.
#   view_messages     - see the after-hours phone message inbox
#   respond_messages  - mark a message as responded
#   manage_users      - invite/remove team members and change their roles
#   manage_settings   - change system settings (e.g. reminder workflow mapping)
#   view_social       - see the social-media posting-activity dashboard
#   view_reminders    - see the scheduled appointment reminders
#   schedule_reminders- look up a contact and schedule an appointment reminder
#   view_clients      - open client records (details, notes, appointment history)
#   use_charlie       - chat with Charlie, the AI assistant
#   view_meetings     - see the Granola meeting notes (queue + team meetings)
#   manage_meetings   - sync Granola, confirm a consult to a client, dismiss
#   use_inbox         - see and act on Charlie's conversation inbox (drafts,
#                       hand-offs): send a reply, direct Charlie, or take over
#   use_content       - draft blog posts with Charlie and push them to WordPress
#   manage_knowledge  - edit Charlie's knowledge base + personality (Obsidian)
#   view_surveys      - see the anonymous patient-satisfaction survey results
#   manage_patients   - add/search/edit the local patient directory + GHL import
#   manage_photos     - capture/view patient progress photos + manage positions
#   view_reports      - see the Lightspeed POS reporting dashboard
ROLE_CAPABILITIES = {
    "super_admin": {
        "view_messages",
        "respond_messages",
        "manage_users",
        "manage_settings",
        "view_social",
        "view_reminders",
        "schedule_reminders",
        "view_clients",
        "manage_patients",
        "manage_photos",
        "view_reports",
        "use_charlie",
        "view_meetings",
        "manage_meetings",
        "use_inbox",
        "use_content",
        "manage_knowledge",
        "view_surveys",
        "use_calendar",
    },
    "spa_manager": {
        "view_messages",
        "respond_messages",
        "manage_users",  # managers can manage team members (but not super admins)
        "view_social",
        "view_reminders",
        "schedule_reminders",
        "view_clients",
        "manage_patients",
        "manage_photos",
        "view_reports",
        "use_charlie",
        "view_meetings",
        "manage_meetings",
        "use_inbox",
        "use_content",
        "manage_knowledge",
        "view_surveys",
        "use_calendar",
    },
    "team_member": {
        "view_messages",
        "respond_messages",
        "view_reminders",
        "schedule_reminders",
        "view_clients",
        "manage_patients",
        "manage_photos",
        "use_charlie",
        "view_meetings",
        "manage_meetings",  # team members confirm which client a consult belongs to
        "use_inbox",
        "use_content",
        "use_calendar",
    },
}


# Menu/feature capabilities admins can turn on or off per role on the
# Permissions page, in display order. (role × capability matrix). Dangerous
# account controls (manage_users, manage_settings) are intentionally omitted so
# admins can't lock the team — or themselves — out of administration.
FEATURE_CAPABILITIES = [
    ("use_inbox",        "Incoming Texts"),
    ("view_messages",    "Voice Messages"),
    ("manage_patients",  "Patient Records · Insurance · Orders"),
    ("view_reports",     "POS Reports"),
    ("manage_photos",    "Progress Photos"),
    ("view_reminders",   "Reminders"),
    ("use_calendar",     "Calendar"),
    ("view_social",      "Social"),
    ("use_content",      "Content"),
    ("manage_knowledge", "Knowledge"),
    ("view_surveys",     "Surveys"),
    ("view_meetings",    "Meetings"),
    ("use_charlie",      "Ask Charlie"),
]

# Capabilities a super admin can never lose, whatever the overrides say — this
# keeps at least one role able to reach the Permissions page and user admin.
_PROTECTED = {("super_admin", "manage_settings"), ("super_admin", "manage_users")}

# Admin-set overrides, loaded from the database at startup via load_overrides().
# Keyed by (role, capability) -> bool. Empty until loaded.
_CAP_OVERRIDES: dict = {}


def load_overrides(mapping) -> None:
    """Install per-role capability overrides (from db.get_capability_overrides())."""
    global _CAP_OVERRIDES
    _CAP_OVERRIDES = {(r, c): bool(a) for (r, c), a in dict(mapping).items()}


def default_can(role: str, capability: str) -> bool:
    """The built-in default (ignores admin overrides)."""
    return capability in ROLE_CAPABILITIES.get(role, set())


def can(role: str, capability: str) -> bool:
    """True if the given role is allowed to do the given thing, honouring any
    admin override, but never dropping a super admin's protected capabilities."""
    if (role, capability) in _PROTECTED:
        return True
    ov = _CAP_OVERRIDES.get((role, capability))
    if ov is not None:
        return ov
    return capability in ROLE_CAPABILITIES.get(role, set())
