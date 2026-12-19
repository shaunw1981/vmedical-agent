"""
db.py — the system's local memory (a single SQLite file on the Mac).

Three things live here:
  * users    — who can log in, and their role (Super Admin / Spa Manager / Team Member)
  * clients  — one row per caller, keyed by phone number (the client's "ID")
  * messages — after-hours call transcripts, each tied to a client, with a
               "responded" status the team can flip in the dashboard.

The Obsidian vault holds the readable per-client "brain"; this database holds
the structured state the dashboard needs (statuses, roles, who responded, etc.).
"""

import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

DB_PATH = Path(os.environ.get("DB_PATH", "data/app.db"))


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                email       TEXT UNIQUE NOT NULL,
                name        TEXT,
                role        TEXT NOT NULL,
                active      INTEGER NOT NULL DEFAULT 1,
                created_at  TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS clients (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                phone       TEXT UNIQUE NOT NULL,
                name        TEXT,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id     INTEGER NOT NULL REFERENCES clients(id),
                created_at    TEXT NOT NULL,
                channel       TEXT NOT NULL DEFAULT 'after_hours_call',
                transcript    TEXT,
                summary       TEXT,
                status        TEXT NOT NULL DEFAULT 'new',   -- 'new' or 'responded'
                responded_by  TEXT,
                responded_at  TEXT,
                obsidian_file TEXT,
                ghl_call_id   TEXT UNIQUE
            );

            CREATE TABLE IF NOT EXISTS settings (
                key         TEXT PRIMARY KEY,
                value       TEXT,
                updated_at  TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS charlie_messages (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at  TEXT NOT NULL,
                user_email  TEXT NOT NULL,
                role        TEXT NOT NULL,   -- 'user' or 'charlie'
                content     TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS charlie_actions (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at  TEXT NOT NULL,
                user_email  TEXT NOT NULL,
                channel     TEXT NOT NULL,   -- 'email' or 'sms'
                recipient   TEXT,            -- email address or phone
                subject     TEXT,
                body        TEXT NOT NULL,
                contact_id  TEXT,            -- GHL contact id (sms), if known
                status      TEXT NOT NULL DEFAULT 'pending',  -- pending|sent|cancelled|failed
                result      TEXT,
                sent_at     TEXT
            );

            CREATE TABLE IF NOT EXISTS inbox_convos (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                contact_id    TEXT,
                contact_name  TEXT,
                phone         TEXT,
                email         TEXT,
                channel       TEXT NOT NULL DEFAULT 'sms',
                status        TEXT NOT NULL DEFAULT 'open',   -- open | closed
                attention     TEXT NOT NULL DEFAULT 'none',   -- none | draft | handoff
                draft         TEXT,           -- Charlie's suggested reply (attention=draft)
                handoff_note  TEXT,           -- what Charlie is unsure about (attention=handoff)
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                closed_by     TEXT,
                closed_at     TEXT,
                close_reason  TEXT
            );

            CREATE TABLE IF NOT EXISTS inbox_messages (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                convo_id    INTEGER NOT NULL REFERENCES inbox_convos(id),
                created_at  TEXT NOT NULL,
                role        TEXT NOT NULL,   -- contact | charlie | team | system
                body        TEXT NOT NULL,
                via         TEXT             -- sms | email | note
            );

            CREATE TABLE IF NOT EXISTS meetings (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                granola_id     TEXT UNIQUE NOT NULL,
                category       TEXT NOT NULL,   -- 'client' or 'team'
                title          TEXT,
                meeting_date   TEXT,            -- ISO from Granola
                folder         TEXT,
                attendees      TEXT,            -- newline-separated
                summary        TEXT,
                transcript     TEXT,
                status         TEXT NOT NULL DEFAULT 'pending',
                                 -- client: pending|confirmed|dismissed ; team: filed
                captured_at    TEXT NOT NULL,
                client_contact_id TEXT,         -- GHL contact id, once confirmed
                client_name    TEXT,
                client_phone   TEXT,
                client_email   TEXT,
                obsidian_file  TEXT,
                ghl_note_id    TEXT,
                confirmed_by   TEXT,
                confirmed_at   TEXT
            );

            CREATE TABLE IF NOT EXISTS appointments (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at     TEXT NOT NULL,
                created_by     TEXT,
                contact_name   TEXT NOT NULL,
                email          TEXT,
                phone          TEXT,
                appt_at        TEXT NOT NULL,   -- local ISO 'YYYY-MM-DDTHH:MM'
                type_key       TEXT NOT NULL,
                type_label     TEXT NOT NULL,
                workflow_id    TEXT,
                workflow_name  TEXT,
                ghl_contact_id TEXT,
                ghl_appointment_id TEXT,
                status         TEXT NOT NULL DEFAULT 'scheduled',  -- scheduled|cancelled|done
                note           TEXT,
                patient_id     INTEGER,          -- link to the local patient record
                lead_days      INTEGER NOT NULL DEFAULT 3,
                email_subject  TEXT,             -- editable reminder content (owned here)
                email_body     TEXT,
                sms_text       TEXT,
                reminder_due_at TEXT,            -- when the reminder should send (local ISO)
                reminder_sent_at TEXT,           -- null until sent
                review_days    INTEGER NOT NULL DEFAULT 0,  -- days after appt for a review ask (0=off)
                review_body    TEXT,
                review_due_at  TEXT,
                review_sent_at TEXT
            );

            -- Editable reminder templates, one per appointment type. The content
            -- lives here (not in GoHighLevel) so the team can edit it in-app.
            CREATE TABLE IF NOT EXISTS reminder_templates (
                type_key      TEXT PRIMARY KEY,
                lead_days     INTEGER NOT NULL DEFAULT 3,
                email_subject TEXT,
                email_body    TEXT,
                sms_text      TEXT,
                review_days   INTEGER NOT NULL DEFAULT 0,
                review_body   TEXT,
                updated_at    TEXT,
                updated_by    TEXT
            );

            CREATE TABLE IF NOT EXISTS web_messages (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at    TEXT NOT NULL,
                name          TEXT,
                email         TEXT,
                phone         TEXT,
                subject       TEXT,
                message       TEXT NOT NULL,
                page          TEXT,            -- which page/form it came from
                status        TEXT NOT NULL DEFAULT 'new',   -- 'new' or 'responded'
                responded_by  TEXT,
                responded_at  TEXT,
                dedupe_key    TEXT UNIQUE,     -- so a retry/double-submit is ignored
                source        TEXT NOT NULL DEFAULT 'website', -- 'website' | 'inbound-email'
                ghl_contact_id TEXT,           -- link back to the GoHighLevel contact
                reply_text    TEXT             -- the latest team reply (kept for compatibility)
            );

            -- One row per message in an enquiry's conversation thread: the team's
            -- outbound replies and any inbound replies logged back. The original
            -- enquiry stays in web_messages.message (shown as the first bubble).
            CREATE TABLE IF NOT EXISTS web_message_entries (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                web_message_id INTEGER NOT NULL,
                created_at     TEXT NOT NULL,
                direction      TEXT NOT NULL,   -- 'out' (team → contact) | 'in' (contact → us)
                author         TEXT,            -- team email (out) or contact name (in)
                body           TEXT NOT NULL,
                via            TEXT             -- 'email' | 'note'
            );

            CREATE TABLE IF NOT EXISTS blog_posts (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                created_by    TEXT,
                title         TEXT NOT NULL DEFAULT '',
                slug          TEXT,
                brief         TEXT,            -- the idea/brief the team gave Charlie
                body          TEXT,            -- the draft (HTML)
                excerpt       TEXT,
                tags          TEXT,            -- comma-separated
                category_id   TEXT,            -- WordPress category id
                featured_media_id TEXT,        -- WordPress media id for the hero/featured image
                status        TEXT NOT NULL DEFAULT 'idea',
                                 -- idea|drafting|draft|ready|published
                wp_post_id    TEXT,            -- WordPress post id once pushed
                wp_link       TEXT,            -- WordPress permalink/edit link
                wp_status     TEXT,            -- 'draft' or 'publish' as sent to WP
                pushed_by     TEXT,
                pushed_at     TEXT
            );

            CREATE TABLE IF NOT EXISTS survey_responses (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at    TEXT NOT NULL,
                survey_key    TEXT NOT NULL DEFAULT 'patient_satisfaction',
                treatment     TEXT,            -- comma-separated procedure(s), optional
                answers       TEXT NOT NULL,   -- JSON: {question_key: value}
                source        TEXT             -- how they arrived: 'qr'|'email'|'link'
            );

            -- Local patient directory (lives only on the Mac). Clinical data
            -- (progress photos, etc.) attaches to these records, not to GHL.
            CREATE TABLE IF NOT EXISTS patients (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                first_name      TEXT NOT NULL DEFAULT '',
                middle_name     TEXT,
                last_name       TEXT NOT NULL DEFAULT '',
                email           TEXT,
                phone           TEXT,
                dob             TEXT,            -- optional, 'YYYY-MM-DD'
                notes           TEXT,
                ghl_contact_id  TEXT,            -- optional link to the GHL contact
                active          INTEGER NOT NULL DEFAULT 1,
                created_by      TEXT,
                headshot_path   TEXT,            -- profile/ID headshot (full), local path
                headshot_thumb  TEXT,            -- small round avatar thumbnail
                garment_profile TEXT,            -- JSON: compression-garment insurance/billing header
                lightspeed_customer_id TEXT,     -- link to the Lightspeed POS customer
                -- EMR patient-list fields (imported from the clinic's EMR export)
                sex             TEXT,
                health_card     TEXT,
                health_card_authority TEXT,
                address         TEXT,
                city            TEXT,
                province        TEXT,
                country         TEXT,
                postal_code     TEXT,
                referring_provider TEXT,
                referring_provider_phone TEXT,
                family_provider TEXT,
                family_provider_phone TEXT,
                first_appt      TEXT,
                last_appt       TEXT,
                emr_status      TEXT,
                deceased        INTEGER NOT NULL DEFAULT 0,
                deceased_date   TEXT,
                emr_key         TEXT,             -- stable EMR id, for re-sync/matching
                emr_synced_at   TEXT
            );

            -- The photo positions/poses the team can choose from (managed in
            -- the backend). Seeded with a sensible default set on first run.
            CREATE TABLE IF NOT EXISTS photo_positions (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at    TEXT NOT NULL,
                name          TEXT NOT NULL,
                slug          TEXT NOT NULL,
                body_area     TEXT,             -- 'leg'|'arm'|'other'
                aspect_w      INTEGER NOT NULL DEFAULT 3,
                aspect_h      INTEGER NOT NULL DEFAULT 4,
                guide_image   TEXT,             -- optional pose-guide image (path/url)
                sort_order    INTEGER NOT NULL DEFAULT 0,
                active        INTEGER NOT NULL DEFAULT 1
            );

            -- Patient progress photos. Files live on disk under PHOTOS_PATH;
            -- this table records metadata + the local paths.
            CREATE TABLE IF NOT EXISTS patient_photos (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at     TEXT NOT NULL,
                patient_id     INTEGER NOT NULL,
                position_id    INTEGER,
                position_name  TEXT,
                orig_path      TEXT,            -- original as captured (EXIF-rotated)
                std_path       TEXT,            -- standardized crop to the position ratio
                thumb_path     TEXT,            -- small thumbnail
                width          INTEGER,
                height         INTEGER,
                framing_score  INTEGER,         -- 0-100 similarity to the previous same-position shot
                framing_note   TEXT,
                taken_by       TEXT,
                source         TEXT NOT NULL DEFAULT 'capture',  -- 'capture'|'import'
                content_hash   TEXT,            -- SHA-256 of the source image bytes
                procedure      TEXT             -- procedure/service category (e.g. Sclero, IPL)
            );

            -- The procedure/service categories a photo can belong to (Sclero,
            -- EVLT & UGF, IPL, ZO, VISIA, …). Seeded from the archive's folders;
            -- editable on the Positions page.
            CREATE TABLE IF NOT EXISTS photo_procedures (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT NOT NULL,
                sort_order  INTEGER NOT NULL DEFAULT 0,
                active      INTEGER NOT NULL DEFAULT 1
            );

            -- Clinical notes on a patient (local).
            CREATE TABLE IF NOT EXISTS patient_notes (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at  TEXT NOT NULL,
                patient_id  INTEGER NOT NULL,
                author      TEXT,
                body        TEXT NOT NULL
            );

            -- Treatment / visit log on a patient (local).
            CREATE TABLE IF NOT EXISTS patient_treatments (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at     TEXT NOT NULL,
                patient_id     INTEGER NOT NULL,
                treatment_date TEXT,            -- 'YYYY-MM-DD'
                procedure      TEXT NOT NULL,
                provider       TEXT,
                notes          TEXT,
                created_by     TEXT
            );

            -- Charlie's "review-then-learn" queue. A proposed learning waits
            -- here until a team member approves it into memory (public/internal).
            CREATE TABLE IF NOT EXISTS charlie_learnings (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at   TEXT NOT NULL,
                created_by   TEXT,
                source       TEXT,            -- 'feedback'|'correction'|'content'|'manual'
                scope        TEXT NOT NULL DEFAULT 'internal',  -- 'public'|'internal'
                status       TEXT NOT NULL DEFAULT 'pending',   -- 'pending'|'approved'|'rejected'
                title        TEXT,
                body         TEXT NOT NULL,
                context      TEXT,            -- what prompted it (e.g. the Q&A)
                pii_note     TEXT,            -- why it was flagged as possibly personal
                decided_by   TEXT,
                decided_at   TEXT,
                note_file    TEXT             -- the memory filename once approved
            );

            -- Compression-garment measurement + billing log (one row per fitting
            -- date), the digital version of the clinic's paper SMF form.
            CREATE TABLE IF NOT EXISTS patient_measurements (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at    TEXT NOT NULL,
                patient_id    INTEGER NOT NULL,
                measure_date  TEXT,              -- the "Date" column (YYYY-MM-DD)
                ankle_right   TEXT, ankle_left   TEXT,
                calf_right    TEXT, calf_left    TEXT, calf_length TEXT,
                thigh_right   TEXT, thigh_left   TEXT, thigh_length TEXT,
                hip           TEXT, shoe_size    TEXT,
                model_fitted  TEXT,
                invoice_no    TEXT,
                billed        TEXT,             -- legacy single "Billed" amount
                total         TEXT,             -- total charged
                copay         TEXT,             -- patient co-pay portion
                pc            TEXT,             -- PC (Professional Courtesy) discount
                paid_in_full  INTEGER NOT NULL DEFAULT 0,
                from_stock    INTEGER NOT NULL DEFAULT 0,   -- fulfilled from stock
                to_order      INTEGER NOT NULL DEFAULT 0,   -- needs to be ordered
                mail_when_in  INTEGER NOT NULL DEFAULT 0,
                mailed_out    INTEGER NOT NULL DEFAULT 0,
                year_max_out  INTEGER NOT NULL DEFAULT 0,
                notes         TEXT,
                created_by    TEXT
            );

            -- Insurance PAF claims register (replaces the monthly "Red Book"
            -- spreadsheet). One row per claim submitted to a provider.
            CREATE TABLE IF NOT EXISTS insurance_claims (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at     TEXT NOT NULL,
                updated_at     TEXT NOT NULL,
                patient_id     INTEGER,            -- matched record, if any
                patient_name   TEXT,               -- as entered (kept even if unmatched)
                primary_member TEXT,               -- plan holder, if not the patient
                provider       TEXT,               -- provider code (see insurance_providers)
                amount         REAL,
                claim_date     TEXT,               -- 'YYYY-MM-DD'
                submitted      INTEGER NOT NULL DEFAULT 0,   -- submission progress
                status         TEXT NOT NULL DEFAULT 'Unpaid',  -- 'Unpaid'|'Partial'|'Paid'
                direct_deposit_date TEXT,
                cheque_date    TEXT,
                claim_ref      TEXT,               -- insurer reference number
                notes          TEXT,
                measurement_id INTEGER,            -- fitting that generated it, if any
                source         TEXT NOT NULL DEFAULT 'manual',  -- 'manual'|'import'|'fitting'
                created_by     TEXT
            );

            -- Lightspeed X-Series (POS) purchase history, pulled in and matched
            -- to patient records. raw_json keeps the full payload so we never
            -- lose data if we add fields later; version drives delta sync.
            CREATE TABLE IF NOT EXISTS lightspeed_sales (
                id              TEXT PRIMARY KEY,    -- Lightspeed sale id
                patient_id      INTEGER,             -- matched record, nullable
                ls_customer_id  TEXT,
                sale_date       TEXT,                -- 'YYYY-MM-DD...' (sale timestamp)
                status          TEXT,
                invoice_number  TEXT,
                total_price     REAL,
                total_tax       REAL,
                note            TEXT,
                version         INTEGER,             -- Lightspeed object version (delta sync)
                raw_json        TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS lightspeed_sale_lines (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                sale_id       TEXT NOT NULL,         -- -> lightspeed_sales.id
                product_id    TEXT,
                product_name  TEXT,
                sku           TEXT,
                quantity      REAL,
                price         REAL,
                discount      REAL,
                tax           REAL,
                total         REAL
            );

            -- Local cache of product names/SKUs so we don't refetch per line.
            CREATE TABLE IF NOT EXISTS lightspeed_products (
                id          TEXT PRIMARY KEY,
                name        TEXT,
                sku         TEXT,
                updated_at  TEXT
            );

            -- One row per synced entity: the cursor/version we've consumed to.
            CREATE TABLE IF NOT EXISTS lightspeed_sync_state (
                entity        TEXT PRIMARY KEY,      -- 'customers' | 'sales'
                cursor        TEXT,
                last_sync_at  TEXT
            );

            -- OAuth tokens for the Lightspeed connection (single row). The
            -- refresh token is long-lived (may rotate on refresh); the access
            -- token is short-lived and refreshed as needed.
            CREATE TABLE IF NOT EXISTS lightspeed_auth (
                id            INTEGER PRIMARY KEY CHECK (id = 1),
                domain_prefix TEXT,
                access_token  TEXT,
                refresh_token TEXT,
                expires_at    TEXT,                  -- ISO timestamp
                updated_at    TEXT
            );

            -- The provider dropdown for claims (and the compression billing
            -- header). Seeded from the spreadsheet's codes; editable in Settings.
            CREATE TABLE IF NOT EXISTS insurance_providers (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                code        TEXT NOT NULL,
                label       TEXT,
                sort_order  INTEGER NOT NULL DEFAULT 0,
                active      INTEGER NOT NULL DEFAULT 1
            );

            -- "Big Ass Calendar" — a full-year wall planner. Each calendar is a
            -- year; blocks are colour-coded day spans laid on it.
            CREATE TABLE IF NOT EXISTS calendars (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL,
                title       TEXT NOT NULL,
                year        INTEGER NOT NULL,
                active      INTEGER NOT NULL DEFAULT 1,
                created_by  TEXT
            );
            CREATE TABLE IF NOT EXISTS calendar_blocks (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                calendar_id INTEGER NOT NULL,
                created_at  TEXT NOT NULL,
                start_date  TEXT NOT NULL,        -- 'YYYY-MM-DD'
                end_date    TEXT NOT NULL,        -- 'YYYY-MM-DD' (same as start for 1 day)
                label       TEXT,
                color       TEXT NOT NULL DEFAULT '#3b82f6',
                created_by  TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_calblocks_cal ON calendar_blocks (calendar_id);

            -- System-wide notices an admin can post for everyone (with a colour
            -- and an optional visible date range).
            CREATE TABLE IF NOT EXISTS announcements (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at  TEXT NOT NULL,
                message     TEXT NOT NULL,
                color       TEXT NOT NULL DEFAULT 'blue',   -- blue|amber|green|red|grey
                start_date  TEXT,                           -- 'YYYY-MM-DD' or '' = immediately
                end_date    TEXT,                           -- 'YYYY-MM-DD' or '' = no end
                active      INTEGER NOT NULL DEFAULT 1,
                created_by  TEXT
            );

            -- Compression-garment orders (replaces the manual per-clinic
            -- spreadsheet). One row per garment line, like the sheet.
            CREATE TABLE IF NOT EXISTS orders (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                location      TEXT NOT NULL DEFAULT 'Kentville',  -- Kentville|Summerside
                supplier      TEXT,                               -- Bauerfeind|Sigvaris|…
                order_ref     TEXT,                               -- the clinic's order #
                patient_id    INTEGER,                            -- linked record, if any
                patient_name  TEXT,                               -- as entered (kept if unmatched)
                stocking_code TEXT,                               -- product / garment code
                quantity      TEXT,                               -- '1', '2', free text
                order_date    TEXT,                               -- 'YYYY-MM-DD'
                status        TEXT NOT NULL DEFAULT 'Pending',    -- Pending|Ordered|Awaiting pickup|Completed
                notes         TEXT,
                measurement_id INTEGER,                           -- fitting that created it, if any
                created_by    TEXT,
                pickup_emailed_at TEXT                             -- when the "ready for pickup" email was sent
            );
            CREATE INDEX IF NOT EXISTS idx_orders_status ON orders (status);

            -- Document / file attachments on a patient. Files live on disk;
            -- this table records metadata + the local path.
            CREATE TABLE IF NOT EXISTS patient_documents (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at   TEXT NOT NULL,
                patient_id   INTEGER NOT NULL,
                label        TEXT,
                filename     TEXT,
                stored_path  TEXT,             -- relative to the photo/data root
                mime         TEXT,
                size         INTEGER,
                uploaded_by  TEXT
            );

            -- Hosted health questionnaires: one row per link sent to a patient.
            CREATE TABLE IF NOT EXISTS patient_questionnaires (
                id             INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at     TEXT NOT NULL,
                patient_id     INTEGER NOT NULL,
                form_key       TEXT NOT NULL,          -- 'valley-medical' | 'dion-davidson'
                token          TEXT NOT NULL UNIQUE,   -- unguessable link token
                status         TEXT NOT NULL DEFAULT 'sent',  -- sent | submitted | cancelled
                data           TEXT,                   -- JSON of answers (once submitted)
                signed_name    TEXT,
                signature_path TEXT,                   -- drawn-signature PNG, relative to photo root
                submitted_at   TEXT,
                created_by     TEXT
            );
            """
        )
        # Lightweight migrations: add columns that newer versions expect, so an
        # existing database picks them up without being rebuilt.
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(messages)")}
        if "duration" not in existing:
            conn.execute("ALTER TABLE messages ADD COLUMN duration TEXT")
        user_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        if user_cols and "password_hash" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
        blog_cols = {row["name"] for row in conn.execute("PRAGMA table_info(blog_posts)")}
        if blog_cols and "slug" not in blog_cols:
            conn.execute("ALTER TABLE blog_posts ADD COLUMN slug TEXT")
        if blog_cols and "category_id" not in blog_cols:
            conn.execute("ALTER TABLE blog_posts ADD COLUMN category_id TEXT")
        if blog_cols and "featured_media_id" not in blog_cols:
            conn.execute("ALTER TABLE blog_posts ADD COLUMN featured_media_id TEXT")
        appt_cols = {row["name"] for row in conn.execute("PRAGMA table_info(appointments)")}
        if appt_cols and "ghl_appointment_id" not in appt_cols:
            conn.execute("ALTER TABLE appointments ADD COLUMN ghl_appointment_id TEXT")
        for col, ddl in [
            ("patient_id", "patient_id INTEGER"),
            ("lead_days", "lead_days INTEGER NOT NULL DEFAULT 3"),
            ("email_subject", "email_subject TEXT"),
            ("email_body", "email_body TEXT"),
            ("sms_text", "sms_text TEXT"),
            ("reminder_due_at", "reminder_due_at TEXT"),
            ("reminder_sent_at", "reminder_sent_at TEXT"),
            ("review_days", "review_days INTEGER NOT NULL DEFAULT 0"),
            ("review_body", "review_body TEXT"),
            ("review_due_at", "review_due_at TEXT"),
            ("review_sent_at", "review_sent_at TEXT"),
        ]:
            if appt_cols and col not in appt_cols:
                conn.execute(f"ALTER TABLE appointments ADD COLUMN {ddl}")
        web_cols = {row["name"] for row in conn.execute("PRAGMA table_info(web_messages)")}
        if web_cols and "source" not in web_cols:
            conn.execute("ALTER TABLE web_messages ADD COLUMN source TEXT NOT NULL DEFAULT 'website'")
        if web_cols and "ghl_contact_id" not in web_cols:
            conn.execute("ALTER TABLE web_messages ADD COLUMN ghl_contact_id TEXT")
        if web_cols and "reply_text" not in web_cols:
            conn.execute("ALTER TABLE web_messages ADD COLUMN reply_text TEXT")
        # Backfill the conversation thread from any pre-existing single reply_text,
        # so old replies show up in the new threaded view (run once).
        try:
            prior = conn.execute(
                "SELECT id, reply_text, responded_by, responded_at, created_at FROM web_messages "
                "WHERE reply_text IS NOT NULL AND TRIM(reply_text) != ''"
            ).fetchall()
            for r in prior:
                seen = conn.execute(
                    "SELECT 1 FROM web_message_entries WHERE web_message_id = ? LIMIT 1", (r["id"],)
                ).fetchone()
                if not seen:
                    conn.execute(
                        "INSERT INTO web_message_entries "
                        "(web_message_id, created_at, direction, author, body, via) "
                        "VALUES (?,?,?,?,?,?)",
                        (r["id"], r["responded_at"] or r["created_at"], "out",
                         r["responded_by"], r["reply_text"], "email"),
                    )
        except Exception:  # noqa: BLE001 - best effort backfill
            pass
        patient_cols = {row["name"] for row in conn.execute("PRAGMA table_info(patients)")}
        if patient_cols and "headshot_path" not in patient_cols:
            conn.execute("ALTER TABLE patients ADD COLUMN headshot_path TEXT")
        if patient_cols and "headshot_thumb" not in patient_cols:
            conn.execute("ALTER TABLE patients ADD COLUMN headshot_thumb TEXT")
        if patient_cols and "garment_profile" not in patient_cols:
            conn.execute("ALTER TABLE patients ADD COLUMN garment_profile TEXT")
        if patient_cols and "middle_name" not in patient_cols:
            conn.execute("ALTER TABLE patients ADD COLUMN middle_name TEXT")
        photo_cols = {row["name"] for row in conn.execute("PRAGMA table_info(patient_photos)")}
        if photo_cols and "source" not in photo_cols:
            # 'capture' (taken in-app) vs 'import' (bulk-imported from the archive)
            conn.execute("ALTER TABLE patient_photos ADD COLUMN source TEXT NOT NULL DEFAULT 'capture'")
        if photo_cols and "content_hash" not in photo_cols:
            # SHA-256 of the standardized image, so the same photo can't be
            # imported twice even when it arrives from a different archive path.
            conn.execute("ALTER TABLE patient_photos ADD COLUMN content_hash TEXT")
        if photo_cols and "procedure" not in photo_cols:
            conn.execute("ALTER TABLE patient_photos ADD COLUMN procedure TEXT")
        if photo_cols and "taken_on" not in photo_cols:
            # The date the photo was taken (YYYY-MM-DD), editable by staff. For
            # existing rows, seed it from created_at's date so the timeline is
            # unchanged until someone edits it.
            conn.execute("ALTER TABLE patient_photos ADD COLUMN taken_on TEXT")
            conn.execute("UPDATE patient_photos SET taken_on = substr(created_at, 1, 10) "
                         "WHERE taken_on IS NULL OR taken_on = ''")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_photos_patient_hash "
                     "ON patient_photos (patient_id, content_hash)")
        # Per-role capability overrides, set by admins on the Permissions page.
        # Only rows that DIFFER from the code defaults are stored; everything else
        # falls back to config.ROLE_CAPABILITIES.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS capability_overrides ("
            "  role       TEXT NOT NULL,"
            "  capability TEXT NOT NULL,"
            "  allowed    INTEGER NOT NULL,"
            "  updated_at TEXT,"
            "  PRIMARY KEY (role, capability))")
        # Seed the procedure categories once, from the archive's service folders.
        if not conn.execute("SELECT COUNT(*) FROM photo_procedures").fetchone()[0]:
            procs = ["DS", "EVLT & UGF", "Sclero", "IPL", "ZO", "VISIA", "Refirme",
                     "Lamprobe", "Hypopigmentation", "LV", "Ultrasound", "Dysport", "Misc"]
            conn.executemany("INSERT INTO photo_procedures (name, sort_order, active) "
                             "VALUES (?, ?, 1)", [(p, i * 10) for i, p in enumerate(procs)])
        # Ensure newer categories exist on databases seeded before they were added.
        # (Only inserts when the name has never existed, so a soft-deleted one
        # isn't resurrected.)
        for _pname in ("Ultrasound", "Dysport"):
            if not conn.execute("SELECT 1 FROM photo_procedures WHERE name = ?", (_pname,)).fetchone():
                _mo = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM photo_procedures").fetchone()[0]
                conn.execute("INSERT INTO photo_procedures (name, sort_order, active) VALUES (?, ?, 1)",
                             (_pname, _mo + 10))
        meas_cols = {row["name"] for row in conn.execute("PRAGMA table_info(patient_measurements)")}
        for col in ("total", "copay", "pc"):
            if meas_cols and col not in meas_cols:
                conn.execute(f"ALTER TABLE patient_measurements ADD COLUMN {col} TEXT")
        for col in ("from_stock", "to_order"):
            if meas_cols and col not in meas_cols:
                conn.execute(f"ALTER TABLE patient_measurements ADD COLUMN {col} INTEGER NOT NULL DEFAULT 0")
        claim_cols = {row["name"] for row in conn.execute("PRAGMA table_info(insurance_claims)")}
        if claim_cols and "primary_member" not in claim_cols:
            conn.execute("ALTER TABLE insurance_claims ADD COLUMN primary_member TEXT")
        order_cols = {row["name"] for row in conn.execute("PRAGMA table_info(orders)")}
        if order_cols and "pickup_emailed_at" not in order_cols:
            conn.execute("ALTER TABLE orders ADD COLUMN pickup_emailed_at TEXT")
        pat_cols2 = {row["name"] for row in conn.execute("PRAGMA table_info(patients)")}
        if pat_cols2 and "lightspeed_customer_id" not in pat_cols2:
            conn.execute("ALTER TABLE patients ADD COLUMN lightspeed_customer_id TEXT")
        if pat_cols2:
            _emr_text = ("sex", "health_card", "health_card_authority", "address", "city",
                         "province", "country", "postal_code", "referring_provider",
                         "referring_provider_phone", "family_provider", "family_provider_phone",
                         "first_appt", "last_appt", "emr_status", "deceased_date",
                         "emr_key", "emr_synced_at")
            for col in _emr_text:
                if col not in pat_cols2:
                    conn.execute(f"ALTER TABLE patients ADD COLUMN {col} TEXT")
            if "deceased" not in pat_cols2:
                conn.execute("ALTER TABLE patients ADD COLUMN deceased INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_patients_emr_key ON patients (emr_key)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ls_sales_patient "
                     "ON lightspeed_sales (patient_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ls_sales_customer "
                     "ON lightspeed_sales (ls_customer_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ls_lines_sale "
                     "ON lightspeed_sale_lines (sale_id)")

        # Seed the default photo positions once (if the table is empty). Order
        # matches the clinic's reference poses: A=front, B/C=side, D=back.
        have = conn.execute("SELECT COUNT(*) FROM photo_positions").fetchone()[0]
        if not have:
            now = datetime.now().isoformat(timespec="seconds")
            defaults = [
                ("Legs — Front", "legs-front", "leg", 3, 4, "/static/photo-guides/pose-front.svg", 10),
                ("Left Leg — Side", "left-leg-side", "leg", 3, 4, "/static/photo-guides/pose-left.svg", 20),
                ("Right Leg — Side", "right-leg-side", "leg", 3, 4, "/static/photo-guides/pose-right.svg", 30),
                ("Legs — Back", "legs-back", "leg", 3, 4, "/static/photo-guides/pose-back.svg", 40),
            ]
            conn.executemany(
                "INSERT INTO photo_positions (created_at, name, slug, body_area, aspect_w, "
                "aspect_h, guide_image, sort_order, active) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
                [(now, *d) for d in defaults],
            )

        # Seed the insurance providers once, from the clinic's spreadsheet codes.
        if not conn.execute("SELECT COUNT(*) FROM insurance_providers").fetchone()[0]:
            seed = [("BC", "Blue Cross"), ("CL", "Canada Life"), ("GH", "GreenShield"),
                    ("GS", "GroupSource"), ("CL-DR", "Canada Life — Dr"),
                    ("Chambers", "Chambers Plan"), ("BC-VAC", "Blue Cross — VAC"),
                    ("BC-NHSA", "Blue Cross NHSA"), ("BC-Teachers", "Blue Cross Teachers Plan"),
                    ("Sun Life", "Sun Life"), ("Sun Life PS", "Sun Life Public Service"),
                    ("Manulife", "Manulife"), ("Desjardins", "Desjardins"),
                    ("PC", "Patient copay / private")]
            conn.executemany(
                "INSERT INTO insurance_providers (code, label, sort_order, active) "
                "VALUES (?, ?, ?, 1)", [(c, l, i * 10) for i, (c, l) in enumerate(seed)])
        # Ensure newer standard providers exist on already-seeded databases. Only
        # inserts when the code is entirely absent, so an admin who removes one
        # (soft-delete keeps the row) won't see it reappear.
        for code, label in [("Sun Life", "Sun Life"), ("Desjardins", "Desjardins"),
                            ("BC-NHSA", "Blue Cross NHSA"),
                            ("BC-Teachers", "Blue Cross Teachers Plan"),
                            ("Sun Life PS", "Sun Life Public Service"),
                            ("Manulife", "Manulife")]:
            if not conn.execute("SELECT 1 FROM insurance_providers WHERE code = ?",
                                (code,)).fetchone():
                nxt = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 10 "
                                   "FROM insurance_providers").fetchone()[0]
                conn.execute("INSERT INTO insurance_providers (code, label, sort_order, active) "
                             "VALUES (?, ?, ?, 1)", (code, label, nxt))


# --- Users -------------------------------------------------------------------
def get_user_by_email(email: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE email = ?", (email.lower(),)
        ).fetchone()
        return dict(row) if row else None


def upsert_user_on_login(email: str, name: str, role_if_new: str) -> dict:
    """Create the user on first login (with role_if_new); otherwise return them."""
    email = email.lower()
    existing = get_user_by_email(email)
    if existing:
        # Keep their existing role; just refresh the display name.
        with _connect() as conn:
            conn.execute("UPDATE users SET name = ? WHERE email = ?", (name, email))
        existing["name"] = name
        return existing

    with _connect() as conn:
        conn.execute(
            "INSERT INTO users (email, name, role, active, created_at) "
            "VALUES (?, ?, ?, 1, ?)",
            (email, name, role_if_new, datetime.now().isoformat(timespec="seconds")),
        )
    return get_user_by_email(email)


def create_user(email: str, name: str, role: str,
                password_hash: Optional[str] = None, active: bool = True) -> dict:
    """Create a team member directly (from the Team page). Raises on duplicate email."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO users (email, name, role, active, created_at, password_hash) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (email.lower(), name, role, 1 if active else 0,
             datetime.now().isoformat(timespec="seconds"), password_hash),
        )
    return get_user_by_email(email)


def set_user_password(email: str, password_hash: Optional[str]) -> None:
    """Set (or clear, with None) a user's password hash."""
    with _connect() as conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE email = ?",
                     (password_hash, email.lower()))


def delete_user(email: str) -> None:
    """Remove a team member entirely."""
    with _connect() as conn:
        conn.execute("DELETE FROM users WHERE email = ?", (email.lower(),))


def list_users() -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM users ORDER BY role, email"
        ).fetchall()]


def set_user_role(email: str, role: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE users SET role = ? WHERE email = ?", (role, email.lower()))


def set_user_active(email: str, active: bool) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE users SET active = ? WHERE email = ?",
            (1 if active else 0, email.lower()),
        )


def rename_user(old_email: str, new_email: str) -> None:
    """Change a user's email, keeping their id, role, password and active flag.
    Raises if there's no user with old_email, or if new_email is already taken
    by another account (resolve that collision before renaming)."""
    old_email, new_email = old_email.strip().lower(), new_email.strip().lower()
    if not new_email:
        raise ValueError("new email is empty")
    if old_email == new_email:
        return
    with _connect() as conn:
        if conn.execute("SELECT 1 FROM users WHERE email = ?", (new_email,)).fetchone():
            raise ValueError(f"a user with email {new_email} already exists")
        cur = conn.execute("UPDATE users SET email = ? WHERE email = ?",
                           (new_email, old_email))
        if cur.rowcount == 0:
            raise ValueError(f"no user with email {old_email}")


# --- Clients (keyed by phone number) ----------------------------------------
def get_or_create_client(phone: str, name: Optional[str] = None) -> dict:
    phone = (phone or "unknown").strip()
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM clients WHERE phone = ?", (phone,)
        ).fetchone()
        if row:
            # Fill in a name if we didn't have one before.
            if name and not row["name"]:
                conn.execute(
                    "UPDATE clients SET name = ?, updated_at = ? WHERE id = ?",
                    (name, now, row["id"]),
                )
            return dict(row)
        cur = conn.execute(
            "INSERT INTO clients (phone, name, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            (phone, name, now, now),
        )
        return {"id": int(cur.lastrowid), "phone": phone, "name": name}


# --- Messages ----------------------------------------------------------------
def add_message(
    client_id: int,
    transcript: str,
    summary: Optional[str] = None,
    duration: Optional[str] = None,
    channel: str = "after_hours_call",
    obsidian_file: Optional[str] = None,
    ghl_call_id: Optional[str] = None,
) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO messages "
            "(client_id, created_at, channel, transcript, summary, duration, "
            " status, obsidian_file, ghl_call_id) "
            "VALUES (?, ?, ?, ?, ?, ?, 'new', ?, ?)",
            (
                client_id,
                datetime.now().isoformat(timespec="seconds"),
                channel,
                transcript,
                summary,
                duration,
                obsidian_file,
                ghl_call_id,
            ),
        )
        return int(cur.lastrowid)


def list_messages(status: Optional[str] = None) -> list[dict]:
    """Messages joined with their client, newest first. Optional status filter."""
    query = (
        "SELECT m.*, c.phone AS client_phone, c.name AS client_name "
        "FROM messages m JOIN clients c ON c.id = m.client_id "
    )
    params: tuple = ()
    if status:
        query += "WHERE m.status = ? "
        params = (status,)
    query += "ORDER BY m.id DESC"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def count_new_messages() -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM messages WHERE status = 'new'"
        ).fetchone()[0]


def mark_message_responded(message_id: int, responded_by: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE messages SET status = 'responded', responded_by = ?, "
            "responded_at = ? WHERE id = ?",
            (responded_by, datetime.now().isoformat(timespec="seconds"), message_id),
        )


# --- Website contact-form messages (folded into the Messages inbox) ----------
def add_web_message(name: Optional[str], email: Optional[str], phone: Optional[str],
                    subject: Optional[str], message: str, page: Optional[str] = None,
                    dedupe_key: Optional[str] = None, source: str = "website",
                    ghl_contact_id: Optional[str] = None) -> Optional[int]:
    """
    Store a website/GHL enquiry. Returns the new id, or None if it was a duplicate
    (same dedupe_key already seen — a retry or double-submit).
    """
    with _connect() as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO web_messages "
            "(created_at, name, email, phone, subject, message, page, status, dedupe_key, "
            "source, ghl_contact_id) VALUES (?, ?, ?, ?, ?, ?, ?, 'new', ?, ?, ?)",
            (datetime.now().isoformat(timespec="seconds"),
             name, email, phone, subject, message, page, dedupe_key, source, ghl_contact_id),
        )
        return int(cur.lastrowid) if cur.rowcount else None


def get_web_message(web_message_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM web_messages WHERE id = ?", (web_message_id,)).fetchone()
        return dict(row) if row else None


def set_web_message_reply(web_message_id: int, reply_text: str, responded_by: str) -> None:
    """Record a reply the team emailed and mark the enquiry responded."""
    with _connect() as conn:
        conn.execute(
            "UPDATE web_messages SET reply_text = ?, status = 'responded', responded_by = ?, "
            "responded_at = ? WHERE id = ?",
            (reply_text, responded_by, datetime.now().isoformat(timespec="seconds"), web_message_id),
        )


def add_web_message_entry(web_message_id: int, direction: str, body: str,
                          author: str = "", via: str = "email") -> int:
    """Append a message to an enquiry's thread. An outbound reply marks the
    enquiry responded; an inbound (logged) reply reopens it as needing attention."""
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO web_message_entries "
            "(web_message_id, created_at, direction, author, body, via) VALUES (?,?,?,?,?,?)",
            (web_message_id, now, direction, author, (body or "").strip(), via),
        )
        if direction == "out":
            conn.execute(
                "UPDATE web_messages SET status='responded', responded_by=?, responded_at=?, "
                "reply_text=? WHERE id=?",
                (author, now, (body or "").strip(), web_message_id),
            )
        else:  # a contact wrote back → surface it as needing a response again
            conn.execute("UPDATE web_messages SET status='new' WHERE id=?", (web_message_id,))
        return int(cur.lastrowid)


def list_web_message_entries(web_message_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM web_message_entries WHERE web_message_id = ? ORDER BY id ASC",
            (web_message_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def list_web_messages(status: Optional[str] = None) -> list[dict]:
    """Website enquiries, newest first. Optional status filter ('new'|'responded')."""
    query = "SELECT * FROM web_messages "
    params: tuple = ()
    if status:
        query += "WHERE status = ? "
        params = (status,)
    query += "ORDER BY id DESC"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def count_new_web_messages() -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM web_messages WHERE status = 'new'"
        ).fetchone()[0]


def mark_web_message_responded(web_message_id: int, responded_by: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE web_messages SET status = 'responded', responded_by = ?, "
            "responded_at = ? WHERE id = ?",
            (responded_by, datetime.now().isoformat(timespec="seconds"), web_message_id),
        )


# --- Blog posts (Content section → WordPress) --------------------------------
_BLOG_FIELDS = {"title", "slug", "brief", "body", "excerpt", "tags", "category_id", "status"}


def create_blog_post(created_by: str, title: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO blog_posts (created_at, updated_at, created_by, title, status) "
            "VALUES (?, ?, ?, ?, 'idea')",
            (now, now, created_by, title),
        )
        return int(cur.lastrowid)


def get_blog_post(post_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM blog_posts WHERE id = ?", (post_id,)).fetchone()
        return dict(row) if row else None


def list_blog_posts(status: Optional[str] = None) -> list[dict]:
    query = "SELECT * FROM blog_posts "
    params: tuple = ()
    if status:
        query += "WHERE status = ? "
        params = (status,)
    query += "ORDER BY updated_at DESC, id DESC"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def update_blog_post(post_id: int, **fields) -> None:
    """Update whitelisted blog fields (title/brief/body/excerpt/tags/status)."""
    sets = {k: v for k, v in fields.items() if k in _BLOG_FIELDS}
    if not sets:
        return
    sets["updated_at"] = datetime.now().isoformat(timespec="seconds")
    cols = ", ".join(f"{k} = ?" for k in sets)
    with _connect() as conn:
        conn.execute(f"UPDATE blog_posts SET {cols} WHERE id = ?",
                     (*sets.values(), post_id))


def set_blog_wp(post_id: int, wp_post_id: str, wp_link: str, wp_status: str,
                pushed_by: str, status: str) -> None:
    """Record a successful push to WordPress and the resulting blog status."""
    with _connect() as conn:
        conn.execute(
            "UPDATE blog_posts SET wp_post_id = ?, wp_link = ?, wp_status = ?, "
            "pushed_by = ?, pushed_at = ?, status = ?, updated_at = ? WHERE id = ?",
            (wp_post_id, wp_link, wp_status, pushed_by,
             datetime.now().isoformat(timespec="seconds"), status,
             datetime.now().isoformat(timespec="seconds"), post_id),
        )


def delete_blog_post(post_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM blog_posts WHERE id = ?", (post_id,))


def set_blog_featured(post_id: int, media_id: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE blog_posts SET featured_media_id = ?, updated_at = ? WHERE id = ?",
                     (media_id, datetime.now().isoformat(timespec="seconds"), post_id))


def list_published_posts(limit: int = 20) -> list[dict]:
    """Previously published posts — Charlie's living style corpus, newest first."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM blog_posts WHERE status = 'published' OR wp_status = 'publish' "
            "ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


# --- Patient satisfaction surveys (anonymous) --------------------------------
def add_survey_response(answers: dict, treatment: Optional[list] = None,
                        source: Optional[str] = None,
                        survey_key: str = "patient_satisfaction") -> int:
    """Store one anonymous survey response. `answers` is a plain dict."""
    import json as _json
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO survey_responses (created_at, survey_key, treatment, answers, source) "
            "VALUES (?, ?, ?, ?, ?)",
            (datetime.now().isoformat(timespec="seconds"), survey_key,
             ", ".join(treatment or []) or None, _json.dumps(answers), source),
        )
        return int(cur.lastrowid)


def list_survey_responses(survey_key: str = "patient_satisfaction") -> list[dict]:
    """All responses for a survey, newest first, with answers parsed to a dict."""
    import json as _json
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM survey_responses WHERE survey_key = ? ORDER BY id DESC",
            (survey_key,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["answers"] = _json.loads(d.get("answers") or "{}")
        except Exception:  # noqa: BLE001
            d["answers"] = {}
        d["treatment"] = [t.strip() for t in (d.get("treatment") or "").split(",") if t.strip()]
        out.append(d)
    return out


def count_survey_responses(survey_key: str = "patient_satisfaction") -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM survey_responses WHERE survey_key = ?", (survey_key,)
        ).fetchone()[0]


# --- Local patient directory -------------------------------------------------
_PATIENT_FIELDS = {"first_name", "middle_name", "last_name", "email", "phone", "dob", "notes",
                   "ghl_contact_id", "active", "lightspeed_customer_id",
                   "sex", "health_card", "health_card_authority", "address", "city",
                   "province", "country", "postal_code", "referring_provider",
                   "referring_provider_phone", "family_provider", "family_provider_phone",
                   "first_appt", "last_appt", "emr_status", "deceased", "deceased_date",
                   "emr_key", "emr_synced_at"}


def create_patient(first_name: str = "", last_name: str = "", email: str = "",
                   phone: str = "", dob: str = "", notes: str = "",
                   ghl_contact_id: str = "", created_by: str = "",
                   middle_name: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO patients (created_at, updated_at, first_name, middle_name, last_name, "
            "email, phone, dob, notes, ghl_contact_id, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (now, now, first_name.strip(), (middle_name or "").strip(), last_name.strip(),
             (email or "").strip(), (phone or "").strip(), (dob or "").strip(),
             (notes or "").strip(), (ghl_contact_id or "").strip() or None, created_by),
        )
        return int(cur.lastrowid)


def get_patient(patient_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patients WHERE id = ?", (patient_id,)).fetchone()
        return dict(row) if row else None


def get_patient_by_emr_key(emr_key: str) -> Optional[dict]:
    if not emr_key:
        return None
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patients WHERE emr_key = ?", (emr_key,)).fetchone()
        return dict(row) if row else None


def find_patient_by_name_dob(first_name: str, last_name: str, dob: str) -> Optional[dict]:
    """Match on first+last+DOB (the EMR export's near-unique key). Prefers an
    active record."""
    first = (first_name or "").strip().lower()
    last = (last_name or "").strip().lower()
    dob = (dob or "").strip()
    if not (first and last and dob):
        return None
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM patients WHERE lower(first_name) = ? AND lower(last_name) = ? "
            "AND dob = ? ORDER BY active DESC, id", (first, last, dob)).fetchall()
        return dict(rows[0]) if rows else None


def get_patient_by_ghl(ghl_contact_id: str) -> Optional[dict]:
    if not ghl_contact_id:
        return None
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patients WHERE ghl_contact_id = ?",
                           (ghl_contact_id,)).fetchone()
        return dict(row) if row else None


def update_patient(patient_id: int, **fields) -> None:
    sets = {k: (v.strip() if isinstance(v, str) else v)
            for k, v in fields.items() if k in _PATIENT_FIELDS}
    if not sets:
        return
    sets["updated_at"] = datetime.now().isoformat(timespec="seconds")
    cols = ", ".join(f"{k} = ?" for k in sets)
    with _connect() as conn:
        conn.execute(f"UPDATE patients SET {cols} WHERE id = ?", (*sets.values(), patient_id))


def set_patient_headshot(patient_id: int, headshot_path: str, headshot_thumb: str) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        conn.execute(
            "UPDATE patients SET headshot_path = ?, headshot_thumb = ?, updated_at = ? WHERE id = ?",
            (headshot_path or None, headshot_thumb or None, now, patient_id),
        )


def find_patient_by_name(first_name: str, last_name: str) -> Optional[dict]:
    """Exact (case-insensitive) match on first+last — used to avoid duplicating
    patients during the photo import. Prefers an active record."""
    first = (first_name or "").strip()
    last = (last_name or "").strip()
    if not last and not first:
        return None
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM patients WHERE LOWER(TRIM(first_name)) = LOWER(?) "
            "AND LOWER(TRIM(last_name)) = LOWER(?) ORDER BY active DESC, id ASC",
            (first, last),
        ).fetchall()
        return dict(rows[0]) if rows else None


def search_patients(q: str, limit: int = 20, include_inactive: bool = False) -> list[dict]:
    """Search local patients by name / email / phone.

    The query is split into words and every word must match somewhere, so
    "Whynacht S" finds last name "Whynacht" + first name starting "S" (i.e.
    Shaun Whynacht), in either order, and "last, first" works too. A single
    word keeps the old behaviour (a substring of a name, email or phone)."""
    import re as _re
    q = (q or "").strip()
    if not q:
        return []
    tokens = [t for t in _re.split(r"[\s,]+", q) if t][:6]   # cap pathological input
    if not tokens:
        return []
    clauses, params = [], []
    for t in tokens:
        pre = f"{t}%"        # a name (or a word in it) that starts with the word
        mid = f"% {t}%"      # e.g. the 2nd word of a compound name ("Van Dyke")
        sub = f"%{t}%"       # email / phone may match anywhere
        # Names match on the start of a word only (so "Wh" won't hit "Ashworth"),
        # in any order, which lets "Whynacht S" line up last name + first initial.
        clauses.append("(first_name LIKE ? OR first_name LIKE ? "
                       "OR middle_name LIKE ? OR middle_name LIKE ? "
                       "OR last_name LIKE ? OR last_name LIKE ? "
                       "OR email LIKE ? OR phone LIKE ?)")
        params += [pre, mid, pre, mid, pre, mid, sub, sub]
    where = "(" + " AND ".join(clauses) + ")"
    if not include_inactive:
        where += " AND active = 1"
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM patients WHERE {where} ORDER BY last_name, first_name LIMIT ?",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def search_patients_split(last: str = "", first: str = "", limit: int = 20,
                          include_inactive: bool = False) -> list[dict]:
    """Search with the last name and first name given separately. Each matches
    the start of a name (or of a word within it); the first-name box also
    matches a middle name. Whichever box is filled is required (AND)."""
    last, first = (last or "").strip(), (first or "").strip()
    if not last and not first:
        return []
    clauses, params = [], []
    if last:
        clauses.append("(last_name LIKE ? OR last_name LIKE ?)")
        params += [f"{last}%", f"% {last}%"]
    if first:
        clauses.append("(first_name LIKE ? OR first_name LIKE ? "
                       "OR middle_name LIKE ? OR middle_name LIKE ?)")
        params += [f"{first}%", f"% {first}%", f"{first}%", f"% {first}%"]
    where = "(" + " AND ".join(clauses) + ")"
    if not include_inactive:
        where += " AND active = 1"
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM patients WHERE {where} ORDER BY last_name, first_name LIMIT ?",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def list_patients(limit: int = 500, include_inactive: bool = False,
                  updated_since: Optional[str] = None, order: str = "name") -> list[dict]:
    """List patients. Optionally keep only those updated on/after updated_since
    (an ISO timestamp), and order by 'name' (last, first) or 'recent'
    (most-recently-updated first)."""
    clauses = [] if include_inactive else ["active = 1"]
    params: list = []
    if updated_since:
        clauses.append("updated_at >= ?")
        params.append(updated_since)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    order_sql = "updated_at DESC, id DESC" if order == "recent" else "last_name, first_name"
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM patients {where} ORDER BY {order_sql} LIMIT ?", tuple(params)
        ).fetchall()
        return [dict(r) for r in rows]


def count_patients(include_inactive: bool = False) -> int:
    where = "" if include_inactive else "WHERE active = 1"
    with _connect() as conn:
        return conn.execute(f"SELECT COUNT(*) FROM patients {where}").fetchone()[0]


# --- Duplicate detection + merge --------------------------------------------
# Every table that points at a patient; a merge moves all of these.
_PATIENT_CHILD_TABLES = ("appointments", "patient_photos", "patient_notes",
                         "patient_treatments", "patient_measurements", "patient_documents",
                         "insurance_claims", "patient_questionnaires", "lightspeed_sales")

# A few common nickname ↔ formal pairs; prefix/fuzzy matching covers the rest.
_NICKNAMES = {
    "pam": "pamela", "cathy": "catherine", "kathy": "katherine", "kate": "katherine",
    "liz": "elizabeth", "beth": "elizabeth", "betty": "elizabeth", "bob": "robert",
    "rob": "robert", "bobby": "robert", "bill": "william", "will": "william",
    "billy": "william", "jim": "james", "jimmy": "james", "mike": "michael",
    "dave": "david", "tom": "thomas", "tommy": "thomas", "tony": "anthony",
    "chris": "christopher", "dan": "daniel", "danny": "daniel", "sue": "susan",
    "deb": "deborah", "debbie": "deborah", "rick": "richard", "dick": "richard",
    "rich": "richard", "ted": "edward", "ed": "edward", "peggy": "margaret",
    "meg": "margaret", "maggie": "margaret", "trish": "patricia", "pat": "patricia",
    "patty": "patricia", "jen": "jennifer", "jenny": "jennifer", "ron": "ronald",
    "ken": "kenneth", "steve": "stephen", "greg": "gregory", "joe": "joseph",
    "joey": "joseph", "andy": "andrew", "matt": "matthew", "nick": "nicholas",
    "sam": "samuel", "charlie": "charles", "chuck": "charles", "fran": "frances",
    "cindy": "cynthia", "val": "valerie", "vicki": "victoria", "terry": "terrence",
}


def _norm_name(s: str) -> str:
    import re
    return re.sub(r"[^a-z]", "", (s or "").lower())


def _norm_phone(s: str) -> str:
    import re
    d = re.sub(r"\D", "", s or "")
    return d[-10:] if len(d) >= 10 else d      # last 10 digits, ignore country code


def _edit_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a or not b:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _first_names_match(a: str, b: str) -> bool:
    """Only called after last names already match, so it can be lenient about
    typos. Precision isn't critical — a human reviews every pair before merging."""
    a, b = _norm_name(a), _norm_name(b)
    if not a or not b:
        return a == b
    if a == b:
        return True
    if len(a) >= 3 and len(b) >= 3 and (a.startswith(b) or b.startswith(a)):
        return True                                   # Pam / Pamela
    na, nb = _NICKNAMES.get(a), _NICKNAMES.get(b)
    if (na and na == b) or (nb and nb == a) or (na and na == nb):
        return True                                   # Cathy / Catherine
    d = _edit_distance(a, b)
    if d <= 1:
        return True                                   # Jon/John, Ann/Anne, Cathy/Kathy
    if d <= 2 and min(len(a), len(b)) >= 5:
        return True                                   # Corinne/Corrine, Steven/Stephen
    return False


class _Union:
    def __init__(self): self.p = {}
    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]; x = self.p[x]
        return x
    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def _patient_record_counts(conn, pid: int) -> dict:
    counts = {}
    for t in _PATIENT_CHILD_TABLES:
        counts[t] = conn.execute(
            f"SELECT COUNT(*) FROM {t} WHERE patient_id = ?", (pid,)).fetchone()[0]
    counts["photos"] = counts.get("patient_photos", 0)
    return counts


def delete_patient(patient_id: int) -> dict:
    """Permanently delete a patient and all their linked records (photos rows,
    measurements, claims, notes, purchases, etc.). Returns rows removed per table.
    Photo *files* on disk are handled by the caller if needed."""
    removed = {}
    with _connect() as conn:
        for t in _PATIENT_CHILD_TABLES:
            cur = conn.execute(f"DELETE FROM {t} WHERE patient_id = ?", (patient_id,))
            removed[t] = cur.rowcount
        conn.execute("DELETE FROM patients WHERE id = ?", (patient_id,))
    return removed


# Words that shouldn't appear in a person's name — they signal photo-caption /
# import junk rather than a real patient.
_NAME_PHOTO_WORDS = {"watermarked", "photo", "photos", "gsr", "evlt", "sclero",
                     "before", "after", "weeks", "week", "post", "baseline",
                     "visia", "ipl", "lamprobe", "refirme"}
_NAME_STOPWORDS = {"and", "the", "to", "with", "in", "no", "a", "of", "on", "for", "it"}
_NAME_PLACEHOLDERS = {"test", "unknown", "walkin", "cash", "customer", "null", "na", "none"}


def _suspicious_name_reason(first, last) -> str:
    import re
    full = f"{(first or '').strip()} {(last or '').strip()}".strip()
    if not full:
        return "blank name"
    if "@" in full:
        return "looks like an email"
    if any(ch.isdigit() for ch in full):
        return "contains numbers"
    if any(ch in full for ch in "()[]/:"):
        return "caption-like text"
    if re.search(r"[^A-Za-z .,'\-]", full):
        return "unusual characters"
    toks = [t for t in re.split(r"[ ,]+", full.lower()) if t]
    if any(t in _NAME_PHOTO_WORDS for t in toks):
        return "photo-caption text"
    if any(t in _NAME_PLACEHOLDERS for t in toks):
        return "placeholder"
    if len(toks) >= 4 and sum(1 for t in toks if t in _NAME_STOPWORDS) >= 2:
        return "not a real name"
    if len(full) > 45:
        return "very long"
    return ""


def find_suspicious_patients(limit: int = 1000) -> list[dict]:
    """Active patient records whose names look like import junk (photo captions,
    gibberish, placeholders). Each carries its record counts so staff can see
    what deleting one would remove. Safe-to-delete (no data) sort first."""
    with _connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM patients WHERE active = 1").fetchall()]
        out = []
        for r in rows:
            reason = _suspicious_name_reason(r.get("first_name"), r.get("last_name"))
            if not reason:
                continue
            counts = _patient_record_counts(conn, r["id"])
            clinical = (counts.get("patient_photos", 0) + counts.get("patient_measurements", 0)
                        + counts.get("insurance_claims", 0) + counts.get("patient_documents", 0)
                        + counts.get("patient_notes", 0) + counts.get("patient_treatments", 0)
                        + counts.get("patient_questionnaires", 0))
            purchases = counts.get("lightspeed_sales", 0)
            out.append({
                "id": r["id"], "first_name": r.get("first_name") or "",
                "last_name": r.get("last_name") or "",
                "name": f"{r.get('first_name','')} {r.get('last_name','')}".strip() or "(blank)",
                "email": r.get("email") or "", "phone": r.get("phone") or "",
                "created_by": r.get("created_by") or "", "reason": reason,
                "photos": counts.get("patient_photos", 0), "counts": counts,
                "clinical": clinical, "purchases": purchases,
                "has_data": (clinical > 0 or purchases > 0)})
        out.sort(key=lambda x: (x["has_data"], x["name"].lower()))
        return out[:limit]


def find_duplicate_candidates(max_groups: int = 300) -> list[dict]:
    """Group patients that are probably the same person — by shared email or
    phone, or by a similar last name plus a matching/nickname/typo first name.
    Returns groups (never auto-merges); each group lists its patients with
    record counts and a reason, highest-confidence first."""
    import difflib
    with _connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, first_name, last_name, email, phone, dob, headshot_thumb, created_at "
            "FROM patients WHERE active = 1").fetchall()]
        uf = _Union()
        reasons: dict[frozenset, str] = {}

        def mark(a, b, why, strength):
            uf.union(a, b)
            key = frozenset((a, b))
            # keep the strongest reason seen for a pair
            if key not in reasons or strength > reasons[key][0]:
                reasons[key] = (strength, why)

        # 1) Exact shared email / phone — high confidence.
        by_email: dict[str, list] = {}
        by_phone: dict[str, list] = {}
        for r in rows:
            e = (r["email"] or "").strip().lower()
            if e:
                by_email.setdefault(e, []).append(r["id"])
            p = _norm_phone(r["phone"])
            if len(p) >= 7:
                by_phone.setdefault(p, []).append(r["id"])
        for ids in by_email.values():
            for i in range(1, len(ids)):
                mark(ids[0], ids[i], "same email", 3)
        for ids in by_phone.values():
            for i in range(1, len(ids)):
                mark(ids[0], ids[i], "same phone", 3)

        # 2) Fuzzy name match, blocked by first letter of the last name to stay fast.
        blocks: dict[str, list] = {}
        for r in rows:
            ln = _norm_name(r["last_name"])
            if ln:
                blocks.setdefault(ln[0], []).append(r)
        for group in blocks.values():
            for i in range(len(group)):
                for j in range(i + 1, len(group)):
                    a, b = group[i], group[j]
                    la, lb = _norm_name(a["last_name"]), _norm_name(b["last_name"])
                    if not la or not lb:
                        continue
                    last_same = la == lb
                    last_sim = last_same or difflib.SequenceMatcher(None, la, lb).ratio() >= 0.88
                    if not last_sim:
                        continue
                    # If both records carry a birthdate and they differ, they are
                    # two different people who happen to share a name — never the
                    # same patient, so don't flag them. (This cleans up name-only
                    # false positives now that the EMR import gave records a DOB.)
                    da, dbb = (a["dob"] or "").strip(), (b["dob"] or "").strip()
                    if da and dbb and da != dbb:
                        continue
                    # Likewise, two contactable records with different emails or
                    # different phones are different people who share a name.
                    ea, eb = (a["email"] or "").strip().lower(), (b["email"] or "").strip().lower()
                    if ea and eb and ea != eb:
                        continue
                    pa, pb = _norm_phone(a["phone"]), _norm_phone(b["phone"])
                    if len(pa) >= 7 and len(pb) >= 7 and pa != pb:
                        continue
                    if _first_names_match(a["first_name"], b["first_name"]):
                        why = "same name" if (last_same and _norm_name(a["first_name"]) ==
                                              _norm_name(b["first_name"])) else "similar name"
                        mark(a["id"], b["id"], why, 2 if why == "same name" else 1)

        # Assemble connected groups.
        by_id = {r["id"]: r for r in rows}
        groups: dict[int, list] = {}
        for rid in by_id:
            if rid in uf.p:
                groups.setdefault(uf.find(rid), []).append(rid)
        result = []
        for ids in groups.values():
            if len(ids) < 2:
                continue
            # strongest reason + strength across the group's pairs
            strength, reason = 1, "similar name"
            for key, (s, why) in reasons.items():
                if key <= set(ids) and s >= strength:
                    strength, reason = s, why
            members = []
            for pid in ids:
                r = by_id[pid]
                members.append({
                    "id": pid,
                    "name": f"{r['first_name']} {r['last_name']}".strip(),
                    "email": r["email"] or "", "phone": r["phone"] or "",
                    "has_headshot": bool(r["headshot_thumb"]),
                    "counts": _patient_record_counts(conn, pid),
                })
            # richest record first (sensible default "keep")
            members.sort(key=lambda m: m["counts"]["photos"] + sum(m["counts"].values()), reverse=True)
            result.append({"reason": reason, "strength": strength, "patients": members})

        result.sort(key=lambda g: (g["strength"], len(g["patients"])), reverse=True)
        return result[:max_groups]


def merge_patients(keep_id: int, dup_id: int, by: str = "") -> dict:
    """Move every record from dup_id onto keep_id, fill any blank keep fields
    from the dup, then delete the dup patient. Returns moved-row counts."""
    if keep_id == dup_id:
        raise ValueError("keep and duplicate are the same patient")
    with _connect() as conn:
        keep = conn.execute("SELECT * FROM patients WHERE id = ?", (keep_id,)).fetchone()
        dup = conn.execute("SELECT * FROM patients WHERE id = ?", (dup_id,)).fetchone()
        if not keep or not dup:
            raise ValueError("patient not found")
        keep, dup = dict(keep), dict(dup)
        moved = {}
        for t in _PATIENT_CHILD_TABLES:
            cur = conn.execute(f"UPDATE {t} SET patient_id = ? WHERE patient_id = ?",
                               (keep_id, dup_id))
            moved[t] = cur.rowcount
        # Fill any blank field on the kept record from the duplicate. We copy
        # every patient column (so EMR details imported onto one record survive
        # a merge into the other), except the structural/identity ones and notes
        # (appended below). A field counts as blank when it is NULL/empty, and
        # deceased is treated as blank when 0 so a "deceased" flag carries over.
        _never = {"id", "created_at", "updated_at", "active", "notes"}
        upd = {}
        for f in keep.keys():
            if f in _never:
                continue
            dv = dup.get(f)
            if f == "deceased":
                if not keep.get("deceased") and dv:
                    upd["deceased"] = dv
                continue
            keep_blank = not str(keep.get(f) or "").strip()
            dup_has = str(dv or "").strip()
            if keep_blank and dup_has:
                upd[f] = dv
        kn, dn = (keep.get("notes") or "").strip(), (dup.get("notes") or "").strip()
        if dn and dn not in kn:
            upd["notes"] = (kn + "\n" + dn).strip() if kn else dn
        if upd:
            cols = ", ".join(f"{k} = ?" for k in upd)
            conn.execute(f"UPDATE patients SET {cols}, updated_at = ? WHERE id = ?",
                         (*upd.values(), datetime.now().isoformat(timespec="seconds"), keep_id))
        conn.execute("DELETE FROM patients WHERE id = ?", (dup_id,))
        moved["merged_fields"] = list(upd.keys())
        return moved


# --- Photo positions (managed in the backend) --------------------------------
_POSITION_FIELDS = {"name", "slug", "body_area", "aspect_w", "aspect_h",
                    "guide_image", "sort_order", "active"}


def list_photo_positions(active_only: bool = True) -> list[dict]:
    where = "WHERE active = 1" if active_only else ""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM photo_positions {where} ORDER BY sort_order, id"
        ).fetchall()
        return [dict(r) for r in rows]


def get_photo_position(position_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM photo_positions WHERE id = ?", (position_id,)).fetchone()
        return dict(row) if row else None


def position_photo_samples() -> dict:
    """Per position_id: {'count': n, 'sample_photo_id': id} — the newest photo in
    that position, for a thumbnail preview (used to classify unlabelled poses)."""
    with _connect() as conn:
        return {r["position_id"]: {"count": r["c"], "sample_photo_id": r["sid"]}
                for r in conn.execute(
                    "SELECT position_id, COUNT(*) AS c, MAX(id) AS sid FROM patient_photos "
                    "WHERE position_id IS NOT NULL GROUP BY position_id")}


def create_photo_position(name: str, slug: str, body_area: str = "leg",
                          aspect_w: int = 3, aspect_h: int = 4,
                          guide_image: str = "", sort_order: int = 0) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO photo_positions (created_at, name, slug, body_area, aspect_w, "
            "aspect_h, guide_image, sort_order, active) VALUES (?,?,?,?,?,?,?,?,1)",
            (datetime.now().isoformat(timespec="seconds"), name, slug, body_area,
             aspect_w, aspect_h, guide_image or None, sort_order),
        )
        return int(cur.lastrowid)


def update_photo_position(position_id: int, **fields) -> None:
    sets = {k: v for k, v in fields.items() if k in _POSITION_FIELDS}
    if not sets:
        return
    cols = ", ".join(f"{k} = ?" for k in sets)
    with _connect() as conn:
        conn.execute(f"UPDATE photo_positions SET {cols} WHERE id = ?",
                     (*sets.values(), position_id))
        # position_name is denormalized onto each photo; keep it in step so that
        # renaming a pose (e.g. "Pose E" → "Face – front") relabels its existing
        # photos in the visit grid without a re-import.
        if "name" in sets:
            conn.execute("UPDATE patient_photos SET position_name = ? WHERE position_id = ?",
                         (sets["name"], position_id))


def delete_photo_position(position_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM photo_positions WHERE id = ?", (position_id,))


# --- Patient progress photos -------------------------------------------------
def get_capability_overrides() -> dict:
    """Admin-set per-role capability overrides as {(role, capability): bool}."""
    with _connect() as conn:
        return {(r["role"], r["capability"]): bool(r["allowed"])
                for r in conn.execute("SELECT role, capability, allowed FROM capability_overrides")}


def set_capability_overrides(items) -> None:
    """Replace the whole override set. `items` is an iterable of
    (role, capability, allowed:bool). Pass only rows that differ from defaults."""
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        conn.execute("DELETE FROM capability_overrides")
        conn.executemany(
            "INSERT INTO capability_overrides (role, capability, allowed, updated_at) "
            "VALUES (?,?,?,?)",
            [(role, cap, 1 if allowed else 0, now) for role, cap, allowed in items])


def add_patient_photo(patient_id: int, position_id: Optional[int], position_name: str,
                      orig_path: str, std_path: str, thumb_path: str,
                      width: int, height: int, framing_score: Optional[int],
                      framing_note: str, taken_by: str,
                      created_at: str = "", source: str = "capture",
                      content_hash: str = "", procedure: str = "",
                      taken_on: str = "") -> int:
    # created_at carries the real capture date for imported photos (so the
    # timeline and "most recent = baseline" reflect when the shot was taken,
    # not when it was imported). Defaults to now for in-app captures.
    created_at = (created_at or "").strip() or datetime.now().isoformat(timespec="seconds")
    taken_on = (taken_on or "").strip() or created_at[:10]
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO patient_photos (created_at, patient_id, position_id, position_name, "
            "orig_path, std_path, thumb_path, width, height, framing_score, framing_note, "
            "taken_by, source, content_hash, procedure, taken_on) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (created_at, patient_id, position_id, position_name,
             orig_path, std_path, thumb_path, width, height, framing_score, framing_note,
             taken_by, source or "capture", content_hash or None, (procedure or "").strip() or None,
             taken_on),
        )
        return int(cur.lastrowid)


# --- Photo procedure/service categories --------------------------------------
def list_photo_procedures(active_only: bool = True) -> list[dict]:
    q = "SELECT * FROM photo_procedures"
    if active_only:
        q += " WHERE active = 1"
    q += " ORDER BY sort_order, name"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(q)]


def add_photo_procedure(name: str) -> int:
    name = (name or "").strip()
    if not name:
        return 0
    with _connect() as conn:
        if conn.execute("SELECT 1 FROM photo_procedures WHERE name = ?", (name,)).fetchone():
            return 0
        nxt = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 10 FROM photo_procedures").fetchone()[0]
        cur = conn.execute("INSERT INTO photo_procedures (name, sort_order, active) VALUES (?, ?, 1)",
                           (name, nxt))
        return int(cur.lastrowid)


def update_photo_procedure(proc_id: int, **fields) -> None:
    allowed = {k: v for k, v in fields.items() if k in ("name", "sort_order", "active")}
    if not allowed:
        return
    cols = ", ".join(f"{k} = ?" for k in allowed)
    with _connect() as conn:
        conn.execute(f"UPDATE photo_procedures SET {cols} WHERE id = ?", (*allowed.values(), proc_id))


def delete_photo_procedure(proc_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE photo_procedures SET active = 0 WHERE id = ?", (proc_id,))


def ensure_photo_procedure(name: str) -> None:
    """Add a procedure category if it isn't already present (active or not).
    Used by the archive backfill when it meets a folder we haven't seen."""
    name = (name or "").strip()
    if not name:
        return
    with _connect() as conn:
        if not conn.execute("SELECT 1 FROM photo_procedures WHERE name = ?", (name,)).fetchone():
            nxt = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 10 FROM photo_procedures").fetchone()[0]
            conn.execute("INSERT INTO photo_procedures (name, sort_order, active) VALUES (?, ?, 1)",
                         (name, nxt))


def set_photo_procedure_by_hash(patient_id: int, content_hash: str, procedure: str) -> int:
    """Set the procedure on the photo(s) matching a patient + content hash that
    don't have one yet. Returns the number of rows updated. For the backfill."""
    if not content_hash:
        return 0
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE patient_photos SET procedure = ? WHERE patient_id = ? AND content_hash = ? "
            "AND (procedure IS NULL OR procedure = '')",
            ((procedure or "").strip() or None, patient_id, content_hash))
        return cur.rowcount


def set_photo_procedure_by_date_pos(patient_id: int, date: str, position_name: str,
                                    procedure: str) -> int:
    """Set the procedure on imported photos matched by patient + capture date +
    pose, which is exactly how the importer keyed them. Only fills blanks.
    Returns rows updated. For the archive procedure backfill."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE patient_photos SET procedure = ? WHERE patient_id = ? "
            "AND substr(created_at, 1, 10) = ? AND position_name = ? "
            "AND (procedure IS NULL OR procedure = '')",
            ((procedure or "").strip() or None, patient_id, date, position_name))
        return cur.rowcount


def count_photos_without_procedure() -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM patient_photos WHERE source = 'import' "
                            "AND (procedure IS NULL OR procedure = '')").fetchone()[0]


def photo_procedures_in_use(patient_id: int) -> list[str]:
    with _connect() as conn:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT procedure FROM patient_photos WHERE patient_id = ? "
            "AND procedure IS NOT NULL AND procedure != '' ORDER BY procedure", (patient_id,))]


def set_photo_content_hash(photo_id: int, content_hash: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE patient_photos SET content_hash = ? WHERE id = ?",
                     (content_hash or None, photo_id))


def photo_hash_exists(patient_id: int, content_hash: str) -> bool:
    """True if this patient already has a photo with the same source-image
    content hash — used by the importer to skip the same photo arriving from a
    different archive path (which the path-based ledger can't catch)."""
    if not content_hash:
        return False
    with _connect() as conn:
        return conn.execute(
            "SELECT 1 FROM patient_photos WHERE patient_id = ? AND content_hash = ? LIMIT 1",
            (patient_id, content_hash)).fetchone() is not None


def get_patient_photo(photo_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patient_photos WHERE id = ?", (photo_id,)).fetchone()
        return dict(row) if row else None


def _photo_date_expr() -> str:
    """Effective photo date for sorting: taken_on, else the created_at date."""
    return "COALESCE(NULLIF(taken_on, ''), substr(created_at, 1, 10))"


def list_patient_photos(patient_id: int, position_id: Optional[int] = None) -> list[dict]:
    query = "SELECT * FROM patient_photos WHERE patient_id = ?"
    params: tuple = (patient_id,)
    if position_id is not None:
        query += " AND position_id = ?"
        params = (patient_id, position_id)
    query += f" ORDER BY {_photo_date_expr()} DESC, id DESC"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def latest_patient_photo(patient_id: int, position_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM patient_photos WHERE patient_id = ? AND position_id = ? "
            f"ORDER BY {_photo_date_expr()} DESC, id DESC LIMIT 1", (patient_id, position_id)).fetchone()
        return dict(row) if row else None


def update_patient_photo_date(photo_id: int, taken_on: str) -> bool:
    """Set a photo's taken-on date (YYYY-MM-DD). Returns False if invalid."""
    taken_on = (taken_on or "").strip()
    try:
        date.fromisoformat(taken_on)
    except ValueError:
        return False
    with _connect() as conn:
        conn.execute("UPDATE patient_photos SET taken_on = ? WHERE id = ?", (taken_on, photo_id))
    return True


def delete_patient_photo(photo_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM patient_photos WHERE id = ?", (photo_id,))


def count_patient_photos(patient_id: int) -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM patient_photos WHERE patient_id = ?",
                           (patient_id,)).fetchone()[0]


# --- Patient clinical notes --------------------------------------------------
def add_patient_note(patient_id: int, body: str, author: str = "") -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO patient_notes (created_at, patient_id, author, body) VALUES (?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), patient_id, author, body.strip()))
        return int(cur.lastrowid)


def list_patient_notes(patient_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM patient_notes WHERE patient_id = ? ORDER BY id DESC", (patient_id,))]


def delete_patient_note(note_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM patient_notes WHERE id = ?", (note_id,))


# --- Patient treatments / visits ---------------------------------------------
def add_patient_treatment(patient_id: int, procedure: str, treatment_date: str = "",
                          provider: str = "", notes: str = "", created_by: str = "") -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO patient_treatments (created_at, patient_id, treatment_date, procedure, "
            "provider, notes, created_by) VALUES (?,?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), patient_id, (treatment_date or "").strip(),
             procedure.strip(), (provider or "").strip(), (notes or "").strip(), created_by))
        return int(cur.lastrowid)


def list_patient_treatments(patient_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM patient_treatments WHERE patient_id = ? "
            "ORDER BY COALESCE(treatment_date, created_at) DESC, id DESC", (patient_id,))]


def delete_patient_treatment(treatment_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM patient_treatments WHERE id = ?", (treatment_id,))


# --- Patient documents -------------------------------------------------------
def add_patient_document(patient_id: int, label: str, filename: str, stored_path: str,
                         mime: str, size: int, uploaded_by: str = "") -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO patient_documents (created_at, patient_id, label, filename, stored_path, "
            "mime, size, uploaded_by) VALUES (?,?,?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), patient_id, (label or "").strip(),
             filename, stored_path, mime, size, uploaded_by))
        return int(cur.lastrowid)


def list_patient_documents(patient_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM patient_documents WHERE patient_id = ? ORDER BY id DESC", (patient_id,))]


def get_patient_document(doc_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patient_documents WHERE id = ?", (doc_id,)).fetchone()
        return dict(row) if row else None


def delete_patient_document(doc_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM patient_documents WHERE id = ?", (doc_id,))


# --- Hosted health questionnaires --------------------------------------------
def create_questionnaire(patient_id: int, form_key: str, created_by: str = "") -> dict:
    """Start a questionnaire for a patient and return its row (with the token)."""
    import secrets
    token = secrets.token_urlsafe(24)
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO patient_questionnaires (created_at, patient_id, form_key, token, "
            "status, created_by) VALUES (?,?,?,?, 'sent', ?)",
            (now, patient_id, form_key, token, created_by))
        qid = cur.lastrowid
    return get_questionnaire(qid)


def get_questionnaire(qid: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patient_questionnaires WHERE id = ?", (qid,)).fetchone()
        return dict(row) if row else None


def get_questionnaire_by_token(token: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patient_questionnaires WHERE token = ?", (token,)).fetchone()
        return dict(row) if row else None


def submit_questionnaire(token: str, data: dict, signed_name: str = "",
                         signature_path: str = "") -> bool:
    """Store a patient's answers. Returns False if the token is unknown or already
    submitted (so a link can't be re-used to overwrite)."""
    import json
    q = get_questionnaire_by_token(token)
    if not q or q["status"] == "submitted":
        return False
    with _connect() as conn:
        conn.execute(
            "UPDATE patient_questionnaires SET status='submitted', data=?, signed_name=?, "
            "signature_path=?, submitted_at=? WHERE token=?",
            (json.dumps(data), signed_name, signature_path,
             datetime.now().isoformat(timespec="seconds"), token))
    return True


def list_patient_questionnaires(patient_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, form_key, token, status, signed_name, submitted_at, created_at "
            "FROM patient_questionnaires WHERE patient_id = ? ORDER BY id DESC", (patient_id,))]


def count_questionnaires_pending() -> int:
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM patient_questionnaires WHERE status = 'sent'").fetchone()[0]


def list_pending_questionnaires(limit: int = 6) -> list[dict]:
    """Questionnaire links that were sent but not yet completed — so staff can
    nudge the patient. Newest first."""
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT q.id, q.patient_id, q.form_key, q.created_at, "
            "p.first_name, p.last_name "
            "FROM patient_questionnaires q LEFT JOIN patients p ON p.id = q.patient_id "
            "WHERE q.status = 'sent' ORDER BY q.id DESC LIMIT ?", (limit,))]


def cancel_questionnaire(qid: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE patient_questionnaires SET status='cancelled' "
                     "WHERE id = ? AND status = 'sent'", (qid,))


# --- Compression-garment measurements (the SMF form) -------------------------
_MEASUREMENT_FIELDS = [
    "measure_date", "ankle_right", "ankle_left", "calf_right", "calf_left",
    "calf_length", "thigh_right", "thigh_left", "thigh_length", "hip", "shoe_size",
    "model_fitted", "invoice_no", "billed", "total", "copay", "pc",
    "paid_in_full", "mail_when_in", "year_max_out",
    "from_stock", "to_order", "notes",
]
_MEASUREMENT_BOOLS = {"paid_in_full", "mail_when_in", "year_max_out",
                      "from_stock", "to_order"}


def _clean_measurement(fields: dict) -> dict:
    out = {}
    for k in _MEASUREMENT_FIELDS:
        v = fields.get(k)
        if k in _MEASUREMENT_BOOLS:
            out[k] = 1 if v in (1, True, "1", "on", "true", "yes") else 0
        else:
            out[k] = (v.strip() if isinstance(v, str) else v) or None
    return out


def add_patient_measurement(patient_id: int, created_by: str = "", **fields) -> int:
    vals = _clean_measurement(fields)
    cols = ", ".join(_MEASUREMENT_FIELDS)
    ph = ", ".join("?" for _ in _MEASUREMENT_FIELDS)
    with _connect() as conn:
        cur = conn.execute(
            f"INSERT INTO patient_measurements (created_at, patient_id, created_by, {cols}) "
            f"VALUES (?, ?, ?, {ph})",
            (datetime.now().isoformat(timespec="seconds"), patient_id, created_by,
             *[vals[k] for k in _MEASUREMENT_FIELDS]),
        )
        return int(cur.lastrowid)


def update_patient_measurement(measurement_id: int, **fields) -> None:
    vals = _clean_measurement(fields)
    cols = ", ".join(f"{k} = ?" for k in _MEASUREMENT_FIELDS)
    with _connect() as conn:
        conn.execute(f"UPDATE patient_measurements SET {cols} WHERE id = ?",
                     (*[vals[k] for k in _MEASUREMENT_FIELDS], measurement_id))


def get_patient_measurement(measurement_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patient_measurements WHERE id = ?",
                           (measurement_id,)).fetchone()
        return dict(row) if row else None


def list_patient_measurements(patient_id: int) -> list[dict]:
    """Oldest first, to read like the paper form (filled top-down over time)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM patient_measurements WHERE patient_id = ? "
            "ORDER BY measure_date IS NULL, measure_date ASC, id ASC", (patient_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def delete_patient_measurement(measurement_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM patient_measurements WHERE id = ?", (measurement_id,))


def count_patient_measurements(patient_id: int) -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM patient_measurements WHERE patient_id = ?",
                           (patient_id,)).fetchone()[0]


def set_garment_profile(patient_id: int, profile_json: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE patients SET garment_profile = ?, updated_at = ? WHERE id = ?",
                     (profile_json or None, datetime.now().isoformat(timespec="seconds"), patient_id))


# --- Insurance providers (the dropdown) --------------------------------------
def list_insurance_providers(active_only: bool = True) -> list[dict]:
    q = "SELECT * FROM insurance_providers"
    if active_only:
        q += " WHERE active = 1"
    q += " ORDER BY sort_order, code"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(q)]


def add_insurance_provider(code: str, label: str = "") -> int:
    code = (code or "").strip()
    if not code:
        return 0
    with _connect() as conn:
        nxt = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 10 FROM insurance_providers").fetchone()[0]
        cur = conn.execute("INSERT INTO insurance_providers (code, label, sort_order, active) "
                           "VALUES (?, ?, ?, 1)", (code, (label or "").strip(), nxt))
        return int(cur.lastrowid)


def update_insurance_provider(provider_id: int, **fields) -> None:
    allowed = {k: v for k, v in fields.items() if k in ("code", "label", "sort_order", "active")}
    if not allowed:
        return
    cols = ", ".join(f"{k} = ?" for k in allowed)
    with _connect() as conn:
        conn.execute(f"UPDATE insurance_providers SET {cols} WHERE id = ?",
                     (*allowed.values(), provider_id))


def delete_insurance_provider(provider_id: int) -> None:
    # Soft-delete: keep historical claims readable, just drop it from the picker.
    with _connect() as conn:
        conn.execute("UPDATE insurance_providers SET active = 0 WHERE id = ?", (provider_id,))


# --- Insurance claims register -----------------------------------------------
_CLAIM_FIELDS = ("patient_id", "patient_name", "primary_member", "provider", "amount",
                 "claim_date", "submitted", "status", "direct_deposit_date", "cheque_date",
                 "claim_ref", "notes", "measurement_id", "source")


def _clean_claim(fields: dict) -> dict:
    out = {}
    for k in _CLAIM_FIELDS:
        if k not in fields:
            continue
        v = fields[k]
        if k == "amount":
            try:
                v = float(str(v).replace("$", "").replace(",", "").strip()) if v not in (None, "") else None
            except (TypeError, ValueError):
                v = None
        elif k in ("submitted",):
            v = 1 if v in (1, "1", True, "on", "true", "yes") else 0
        elif k in ("patient_id", "measurement_id"):
            v = int(v) if str(v or "").strip().isdigit() else None
        elif isinstance(v, str):
            v = v.strip()
        out[k] = v
    return out


def add_insurance_claim(created_by: str = "", **fields) -> int:
    vals = _clean_claim(fields)
    now = datetime.now().isoformat(timespec="seconds")
    cols = list(vals.keys())
    with _connect() as conn:
        cur = conn.execute(
            f"INSERT INTO insurance_claims (created_at, updated_at, created_by, {', '.join(cols)}) "
            f"VALUES (?, ?, ?, {', '.join('?' for _ in cols)})",
            (now, now, created_by, *[vals[c] for c in cols]))
        return int(cur.lastrowid)


def update_insurance_claim(claim_id: int, **fields) -> None:
    vals = _clean_claim(fields)
    if not vals:
        return
    vals["updated_at"] = datetime.now().isoformat(timespec="seconds")
    cols = ", ".join(f"{k} = ?" for k in vals)
    with _connect() as conn:
        conn.execute(f"UPDATE insurance_claims SET {cols} WHERE id = ?",
                     (*vals.values(), claim_id))


def get_insurance_claim(claim_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM insurance_claims WHERE id = ?", (claim_id,)).fetchone()
        return dict(row) if row else None


def delete_insurance_claim(claim_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM insurance_claims WHERE id = ?", (claim_id,))


def list_insurance_claims(status: str = "", provider: str = "", month: str = "",
                          q: str = "", patient_id: Optional[int] = None,
                          overdue_before: str = "", limit: int = 1000) -> list[dict]:
    where, params = [], []
    if status:
        where.append("status = ?"); params.append(status)
    if provider:
        where.append("provider = ?"); params.append(provider)
    if month:   # 'YYYY-MM'
        where.append("substr(claim_date, 1, 7) = ?"); params.append(month)
    if patient_id:
        where.append("patient_id = ?"); params.append(patient_id)
    if overdue_before:   # unpaid AND dated on/before this cutoff (YYYY-MM-DD)
        where.append("status != 'Paid' AND claim_date IS NOT NULL AND claim_date != '' "
                     "AND claim_date <= ?")
        params.append(overdue_before)
    if q:
        where.append("(patient_name LIKE ? OR claim_ref LIKE ? OR notes LIKE ?)")
        params += [f"%{q}%", f"%{q}%", f"%{q}%"]
    sql = "SELECT * FROM insurance_claims"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY (claim_date IS NULL), claim_date DESC, id DESC LIMIT ?"
    params.append(limit)
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params)]


def insurance_claim_months() -> list[str]:
    with _connect() as conn:
        return [r[0] for r in conn.execute(
            "SELECT DISTINCT substr(claim_date, 1, 7) m FROM insurance_claims "
            "WHERE claim_date IS NOT NULL AND claim_date != '' ORDER BY m DESC")]


def insurance_followup_summary(cutoff: str) -> dict:
    """Clinic-wide outstanding picture for the alert tiles, independent of the
    current filters. `cutoff` is the 8-weeks-ago date (YYYY-MM-DD)."""
    with _connect() as conn:
        up = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM insurance_claims "
                          "WHERE status != 'Paid'").fetchone()
        ov = conn.execute("SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM insurance_claims "
                          "WHERE status != 'Paid' AND claim_date IS NOT NULL AND claim_date != '' "
                          "AND claim_date <= ?", (cutoff,)).fetchone()
    return {"unpaid_count": up[0], "unpaid_total": round(up[1] or 0, 2),
            "overdue_count": ov[0], "overdue_total": round(ov[1] or 0, 2)}


def insurance_summary(claims: list[dict]) -> dict:
    total = sum((c.get("amount") or 0) for c in claims)
    unpaid = [c for c in claims if (c.get("status") or "") != "Paid"]
    unpaid_amt = sum((c.get("amount") or 0) for c in unpaid)
    return {"count": len(claims), "total": round(total, 2),
            "unpaid_count": len(unpaid), "unpaid_total": round(unpaid_amt, 2),
            "paid_count": len(claims) - len(unpaid)}


# --- Big Ass Calendar --------------------------------------------------------
def list_calendars(include_inactive: bool = False) -> list[dict]:
    where = "" if include_inactive else "WHERE active = 1"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM calendars {where} ORDER BY year DESC, title").fetchall()]


def get_calendar(cal_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM calendars WHERE id = ?", (cal_id,)).fetchone()
        return dict(row) if row else None


def create_calendar(title: str, year: int, created_by: str = "") -> int:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO calendars (created_at, updated_at, title, year, created_by) "
            "VALUES (?,?,?,?,?)",
            (now, now, (title or "").strip() or f"Calendar {year}", int(year), created_by))
        return int(cur.lastrowid)


def rename_calendar(cal_id: int, title: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE calendars SET title = ?, updated_at = ? WHERE id = ?",
                     ((title or "").strip(), datetime.now().isoformat(timespec="seconds"), cal_id))


def delete_calendar(cal_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM calendar_blocks WHERE calendar_id = ?", (cal_id,))
        conn.execute("DELETE FROM calendars WHERE id = ?", (cal_id,))


def list_calendar_blocks(cal_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM calendar_blocks WHERE calendar_id = ? ORDER BY start_date, id",
            (cal_id,)).fetchall()]


def add_calendar_block(cal_id: int, start_date: str, end_date: str, label: str,
                       color: str = "#3b82f6", created_by: str = "") -> int:
    s = (start_date or "").strip()
    e = (end_date or "").strip() or s
    if e < s:
        s, e = e, s
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO calendar_blocks (calendar_id, created_at, start_date, end_date, "
            "label, color, created_by) VALUES (?,?,?,?,?,?,?)",
            (cal_id, now, s, e, (label or "").strip(), (color or "#3b82f6").strip(), created_by))
        return int(cur.lastrowid)


def get_calendar_block(block_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM calendar_blocks WHERE id = ?", (block_id,)).fetchone()
        return dict(row) if row else None


def update_calendar_block(block_id: int, start_date: str, end_date: str,
                          label: str, color: str) -> None:
    s = (start_date or "").strip()
    e = (end_date or "").strip() or s
    if e < s:
        s, e = e, s
    with _connect() as conn:
        conn.execute("UPDATE calendar_blocks SET start_date = ?, end_date = ?, label = ?, "
                     "color = ? WHERE id = ?",
                     (s, e, (label or "").strip(), (color or "#3b82f6").strip(), block_id))


def delete_calendar_block(block_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM calendar_blocks WHERE id = ?", (block_id,))


# --- Compression-garment orders ---------------------------------------------
_ORDER_FIELDS = ("location", "supplier", "order_ref", "patient_id", "patient_name",
                 "stocking_code", "quantity", "order_date", "status", "notes",
                 "measurement_id")


def _clean_order(fields: dict) -> dict:
    out = {}
    for k in _ORDER_FIELDS:
        if k not in fields:
            continue
        v = fields[k]
        if k in ("patient_id", "measurement_id"):
            v = int(v) if str(v or "").strip().isdigit() else None
        elif isinstance(v, str):
            v = v.strip()
        out[k] = v
    return out


def add_order(created_by: str = "", **fields) -> int:
    vals = _clean_order(fields)
    vals.setdefault("status", "Pending")
    vals.setdefault("location", "Kentville")
    now = datetime.now().isoformat(timespec="seconds")
    cols = list(vals.keys())
    with _connect() as conn:
        cur = conn.execute(
            f"INSERT INTO orders (created_at, updated_at, created_by, {', '.join(cols)}) "
            f"VALUES (?, ?, ?, {', '.join('?' for _ in cols)})",
            (now, now, created_by, *[vals[c] for c in cols]))
        return int(cur.lastrowid)


def update_order(order_id: int, **fields) -> None:
    vals = _clean_order(fields)
    if not vals:
        return
    cols = ", ".join(f"{k} = ?" for k in vals)
    with _connect() as conn:
        conn.execute(f"UPDATE orders SET {cols}, updated_at = ? WHERE id = ?",
                     (*vals.values(), datetime.now().isoformat(timespec="seconds"), order_id))


def get_order(order_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return dict(row) if row else None


def delete_order(order_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM orders WHERE id = ?", (order_id,))


def mark_order_pickup_emailed(order_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE orders SET pickup_emailed_at = ? WHERE id = ?",
                     (datetime.now().isoformat(timespec="seconds"), order_id))


def list_orders(location: str = "", status: str = "", q: str = "",
                patient_id: Optional[int] = None, limit: int = 2000) -> list[dict]:
    where, params = [], []
    if location:
        where.append("location = ?"); params.append(location)
    if status:
        where.append("status = ?"); params.append(status)
    if patient_id:
        where.append("patient_id = ?"); params.append(patient_id)
    if q:
        where.append("(patient_name LIKE ? OR stocking_code LIKE ? OR order_ref LIKE ? OR notes LIKE ?)")
        params += [f"%{q}%"] * 4
    sql = "SELECT * FROM orders"
    if where:
        sql += " WHERE " + " AND ".join(where)
    # Pending/active first, newest within; completed sink to the bottom.
    sql += (" ORDER BY CASE status WHEN 'Pending' THEN 0 WHEN 'Ordered' THEN 1 "
            "WHEN 'Awaiting pickup' THEN 2 ELSE 3 END, (order_date IS NULL), order_date DESC, id DESC LIMIT ?")
    params.append(limit)
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params)]


def order_status_counts(location: str = "") -> dict:
    where = "WHERE location = ?" if location else ""
    params = (location,) if location else ()
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT status, COUNT(*) n FROM orders {where} GROUP BY status", params).fetchall()
    return {r["status"]: r["n"] for r in rows}


# --- System-wide announcements ----------------------------------------------
_ANNOUNCEMENT_COLORS = ("blue", "amber", "green", "red", "grey")


def create_announcement(message: str, color: str = "blue", start_date: str = "",
                        end_date: str = "", created_by: str = "") -> int:
    color = (color or "blue").strip().lower()
    if color not in _ANNOUNCEMENT_COLORS:
        color = "blue"
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO announcements (created_at, message, color, start_date, end_date, "
            "active, created_by) VALUES (?,?,?,?,?,1,?)",
            (datetime.now().isoformat(timespec="seconds"), (message or "").strip(), color,
             (start_date or "").strip(), (end_date or "").strip(), created_by))
        return int(cur.lastrowid)


def list_announcements() -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM announcements ORDER BY id DESC")]


def list_active_announcements() -> list[dict]:
    """Active notices whose date window includes today (blank dates = open-ended)."""
    today = date.today().isoformat()
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM announcements WHERE active = 1 "
            "AND (start_date IS NULL OR start_date = '' OR start_date <= ?) "
            "AND (end_date IS NULL OR end_date = '' OR end_date >= ?) "
            "ORDER BY id DESC", (today, today))]


def set_announcement_active(aid: int, active: bool) -> None:
    with _connect() as conn:
        conn.execute("UPDATE announcements SET active = ? WHERE id = ?",
                     (1 if active else 0, aid))


def delete_announcement(aid: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM announcements WHERE id = ?", (aid,))


# --- Lightspeed X-Series (POS) -----------------------------------------------
def get_patient_by_lightspeed(ls_customer_id: str) -> Optional[dict]:
    if not ls_customer_id:
        return None
    with _connect() as conn:
        row = conn.execute("SELECT * FROM patients WHERE lightspeed_customer_id = ?",
                           (ls_customer_id,)).fetchone()
        return dict(row) if row else None


def find_patient_by_email(email: str) -> Optional[dict]:
    email = (email or "").strip().lower()
    if not email:
        return None
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM patients WHERE lower(email) = ? AND active = 1 "
            "ORDER BY id LIMIT 1", (email,)).fetchone()
        return dict(row) if row else None


def find_patient_by_phone(phone: str) -> Optional[dict]:
    """Match on the trailing 10 digits, so formatting differences don't matter."""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) < 7:
        return None
    tail = digits[-10:]
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM patients WHERE phone IS NOT NULL AND phone != '' "
                            "AND active = 1").fetchall()
    for r in rows:
        pd = "".join(ch for ch in (r["phone"] or "") if ch.isdigit())
        if pd and pd[-10:] == tail:
            return dict(r)
    return None


def set_patient_lightspeed(patient_id: int, ls_customer_id: str) -> None:
    update_patient(patient_id, lightspeed_customer_id=ls_customer_id)
    # Backfill the link onto any already-stored sales for that customer.
    with _connect() as conn:
        conn.execute("UPDATE lightspeed_sales SET patient_id = ? WHERE ls_customer_id = ?",
                     (patient_id, ls_customer_id))


def upsert_lightspeed_product(pid: str, name: str = "", sku: str = "") -> None:
    if not pid:
        return
    with _connect() as conn:
        conn.execute(
            "INSERT INTO lightspeed_products (id, name, sku, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET name=excluded.name, sku=excluded.sku, "
            "updated_at=excluded.updated_at",
            (pid, name, sku, datetime.now().isoformat(timespec="seconds")))


def get_lightspeed_product(pid: str) -> Optional[dict]:
    if not pid:
        return None
    with _connect() as conn:
        row = conn.execute("SELECT * FROM lightspeed_products WHERE id = ?", (pid,)).fetchone()
        return dict(row) if row else None


def upsert_lightspeed_sale(sale: dict, lines: list[dict], patient_id: Optional[int] = None) -> None:
    """Idempotently store a sale + its line items. `sale` keys: id, ls_customer_id,
    sale_date, status, invoice_number, total_price, total_tax, note, version,
    raw_json. `lines` is a list of dicts for lightspeed_sale_lines."""
    now = datetime.now().isoformat(timespec="seconds")
    sid = sale.get("id")
    if not sid:
        return
    with _connect() as conn:
        exists = conn.execute("SELECT 1 FROM lightspeed_sales WHERE id = ?", (sid,)).fetchone()
        conn.execute(
            "INSERT INTO lightspeed_sales (id, patient_id, ls_customer_id, sale_date, status, "
            "invoice_number, total_price, total_tax, note, version, raw_json, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET patient_id=excluded.patient_id, "
            "ls_customer_id=excluded.ls_customer_id, sale_date=excluded.sale_date, "
            "status=excluded.status, invoice_number=excluded.invoice_number, "
            "total_price=excluded.total_price, total_tax=excluded.total_tax, note=excluded.note, "
            "version=excluded.version, raw_json=excluded.raw_json, updated_at=excluded.updated_at",
            (sid, patient_id, sale.get("ls_customer_id"), sale.get("sale_date"),
             sale.get("status"), sale.get("invoice_number"), sale.get("total_price"),
             sale.get("total_tax"), sale.get("note"), sale.get("version"),
             sale.get("raw_json"), now, now))
        # Replace line items wholesale (a sale can be edited in Lightspeed).
        conn.execute("DELETE FROM lightspeed_sale_lines WHERE sale_id = ?", (sid,))
        for ln in lines:
            conn.execute(
                "INSERT INTO lightspeed_sale_lines (sale_id, product_id, product_name, sku, "
                "quantity, price, discount, tax, total) VALUES (?,?,?,?,?,?,?,?,?)",
                (sid, ln.get("product_id"), ln.get("product_name"), ln.get("sku"),
                 ln.get("quantity"), ln.get("price"), ln.get("discount"), ln.get("tax"),
                 ln.get("total")))
    _ = exists  # (reserved: could distinguish insert vs update for stats)


def list_patient_purchases(patient_id: int, limit: int = 50) -> list[dict]:
    """A patient's purchases with their line items attached, newest first."""
    with _connect() as conn:
        sales = [dict(r) for r in conn.execute(
            "SELECT * FROM lightspeed_sales WHERE patient_id = ? "
            "ORDER BY (sale_date IS NULL), sale_date DESC, id DESC LIMIT ?",
            (patient_id, limit))]
        for s in sales:
            s["lines"] = [dict(r) for r in conn.execute(
                "SELECT * FROM lightspeed_sale_lines WHERE sale_id = ? ORDER BY id", (s["id"],))]
    return sales


# Words in a product name/SKU that mark a line as compression garments. Edit to
# match how the clinic names them in Lightspeed.
_COMPRESSION_KEYWORDS = ("compression", "stocking", "sigvaris", "bauerfeind",
                         "venotrain", "juzo", "mediven", "jobst")


def _compression_clause(alias: str = "l") -> tuple[str, list]:
    parts, params = [], []
    for k in _COMPRESSION_KEYWORDS:
        parts.append(f"lower({alias}.product_name) LIKE ? OR lower({alias}.sku) LIKE ?")
        params += [f"%{k}%", f"%{k}%"]
    return "(" + " OR ".join(parts) + ")", params


def list_compression_sales(limit: int = 3000, matched_only: bool = False) -> list[dict]:
    """Lightspeed sales that include a compression-garment line item."""
    clause, params = _compression_clause("l")
    where = clause + (" AND s.patient_id IS NOT NULL" if matched_only else "")
    sql = ("SELECT DISTINCT s.id, s.patient_id, s.ls_customer_id, s.sale_date, "
           "s.invoice_number, s.total_price FROM lightspeed_sales s "
           "JOIN lightspeed_sale_lines l ON l.sale_id = s.id "
           f"WHERE {where} ORDER BY (s.sale_date IS NULL), s.sale_date DESC, s.id DESC LIMIT ?")
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params + [limit])]


def compression_last_purchase_by_patient() -> list[dict]:
    """Per matched patient: their most recent compression purchase + order count."""
    clause, params = _compression_clause("l")
    sql = ("SELECT s.patient_id, MAX(s.sale_date) last_date, COUNT(DISTINCT s.id) orders "
           "FROM lightspeed_sales s JOIN lightspeed_sale_lines l ON l.sale_id = s.id "
           f"WHERE {clause} AND s.patient_id IS NOT NULL GROUP BY s.patient_id")
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql, params)]


def patient_purchase_summary(patient_id: int) -> dict:
    """Totals for a patient's Lightspeed purchases: count, lifetime spend, last date."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(total_price), 0) t, MAX(sale_date) last "
            "FROM lightspeed_sales WHERE patient_id = ?", (patient_id,)).fetchone()
    return {"count": row["n"] or 0, "total": round(row["t"] or 0, 2),
            "last_date": (row["last"] or "")[:10]}


def list_unmatched_sales(limit: int = 200) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM lightspeed_sales WHERE patient_id IS NULL "
            "ORDER BY (sale_date IS NULL), sale_date DESC, id DESC LIMIT ?", (limit,))]


def _d(sale_date_col: str = "sale_date") -> str:
    return f"substr({sale_date_col}, 1, 10)"


def pos_revenue_summary(start: str, end: str) -> dict:
    with _connect() as conn:
        r = conn.execute(
            f"SELECT COUNT(*) orders, COALESCE(SUM(total_price),0) revenue, "
            f"COALESCE(SUM(total_tax),0) tax, COUNT(DISTINCT ls_customer_id) buyers "
            f"FROM lightspeed_sales WHERE {_d()} BETWEEN ? AND ?", (start, end)).fetchone()
    orders = r["orders"] or 0
    revenue = round(r["revenue"] or 0, 2)
    return {"orders": orders, "revenue": revenue, "tax": round(r["tax"] or 0, 2),
            "buyers": r["buyers"] or 0, "aov": round(revenue / orders, 2) if orders else 0.0}


def pos_monthly_revenue(months: int = 12) -> list[dict]:
    """Revenue + order count per month for the last `months` calendar months."""
    from datetime import date as _date
    today = _date.today()
    keys = []
    y, m = today.year, today.month
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m = 12; y -= 1
    keys.reverse()
    start = keys[0] + "-01"
    with _connect() as conn:
        rows = {r["m"]: r for r in conn.execute(
            "SELECT substr(sale_date,1,7) m, COUNT(*) orders, COALESCE(SUM(total_price),0) revenue "
            "FROM lightspeed_sales WHERE substr(sale_date,1,10) >= ? GROUP BY m", (start,))}
    return [{"month": k, "revenue": round((rows[k]["revenue"] if k in rows else 0) or 0, 2),
             "orders": (rows[k]["orders"] if k in rows else 0)} for k in keys]


def pos_top_products(start: str, end: str, limit: int = 10) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT l.product_name name, COALESCE(SUM(l.quantity),0) units, "
            "COALESCE(SUM(l.total),0) revenue FROM lightspeed_sale_lines l "
            "JOIN lightspeed_sales s ON s.id = l.sale_id "
            f"WHERE {_d('s.sale_date')} BETWEEN ? AND ? AND l.product_name IS NOT NULL AND l.product_name != '' "
            "GROUP BY lower(l.product_name) ORDER BY revenue DESC, units DESC LIMIT ?",
            (start, end, limit)).fetchall()
    return [{"name": r["name"], "units": round(r["units"] or 0, 1), "revenue": round(r["revenue"] or 0, 2)} for r in rows]


def pos_product_totals(start: str, end: str) -> dict:
    """All products sold in the range, keyed by lowercased name, for period-over-
    period comparison. Each value is {name, units, revenue}."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT l.product_name name, COALESCE(SUM(l.quantity),0) units, "
            "COALESCE(SUM(l.total),0) revenue FROM lightspeed_sale_lines l "
            "JOIN lightspeed_sales s ON s.id = l.sale_id "
            f"WHERE {_d('s.sale_date')} BETWEEN ? AND ? AND l.product_name IS NOT NULL AND l.product_name != '' "
            "GROUP BY lower(l.product_name)", (start, end)).fetchall()
    return {(r["name"] or "").lower(): {"name": r["name"],
            "units": round(r["units"] or 0, 1), "revenue": round(r["revenue"] or 0, 2)}
            for r in rows}


def pos_compression_units(start: str, end: str) -> dict:
    clause, params = _compression_clause("l")
    with _connect() as conn:
        r = conn.execute(
            "SELECT COALESCE(SUM(l.quantity),0) units, COALESCE(SUM(l.total),0) revenue "
            "FROM lightspeed_sale_lines l JOIN lightspeed_sales s ON s.id = l.sale_id "
            f"WHERE {clause} AND {_d('s.sale_date')} BETWEEN ? AND ?",
            (*params, start, end)).fetchone()
    return {"units": round(r["units"] or 0, 1), "revenue": round(r["revenue"] or 0, 2)}


def pos_compression_sales_in_range(start: str, end: str) -> list[dict]:
    clause, params = _compression_clause("l")
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT DISTINCT s.id, s.patient_id, s.sale_date FROM lightspeed_sales s "
            "JOIN lightspeed_sale_lines l ON l.sale_id = s.id "
            f"WHERE {clause} AND {_d('s.sale_date')} BETWEEN ? AND ?", (*params, start, end))]


def pos_buyer_mix(start: str, end: str) -> dict:
    """New vs returning buyers in the period: a buyer is 'new' if their first-ever
    sale falls within the period, else 'returning'."""
    with _connect() as conn:
        period = [r["c"] for r in conn.execute(
            f"SELECT DISTINCT ls_customer_id c FROM lightspeed_sales "
            f"WHERE {_d()} BETWEEN ? AND ? AND ls_customer_id IS NOT NULL AND ls_customer_id != ''",
            (start, end))]
        firsts = {r["c"]: r["f"] for r in conn.execute(
            "SELECT ls_customer_id c, MIN(substr(sale_date,1,10)) f FROM lightspeed_sales "
            "WHERE ls_customer_id IS NOT NULL AND ls_customer_id != '' GROUP BY ls_customer_id")}
    new = sum(1 for c in period if start <= (firsts.get(c) or "") <= end)
    return {"new": new, "returning": len(period) - new, "total": len(period)}


def relink_unmatched_sales() -> int:
    """Attach stored sales that have no patient yet to a patient who now carries
    the matching Lightspeed customer id (e.g. one just auto-created). Returns the
    number of sales newly linked."""
    cond = ("patient_id IS NULL AND ls_customer_id IS NOT NULL AND ls_customer_id != '' "
            "AND EXISTS (SELECT 1 FROM patients p WHERE p.lightspeed_customer_id = lightspeed_sales.ls_customer_id)")
    with _connect() as conn:
        n = conn.execute(f"SELECT COUNT(*) FROM lightspeed_sales WHERE {cond}").fetchone()[0]
        conn.execute(
            "UPDATE lightspeed_sales SET patient_id = "
            "(SELECT p.id FROM patients p WHERE p.lightspeed_customer_id = lightspeed_sales.ls_customer_id) "
            f"WHERE {cond}")
        return n


def count_lightspeed_sales() -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM lightspeed_sales").fetchone()[0]


def get_sync_cursor(entity: str) -> str:
    with _connect() as conn:
        row = conn.execute("SELECT cursor FROM lightspeed_sync_state WHERE entity = ?",
                           (entity,)).fetchone()
        return (row["cursor"] if row else "") or ""


def set_sync_cursor(entity: str, cursor: str) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        conn.execute(
            "INSERT INTO lightspeed_sync_state (entity, cursor, last_sync_at) VALUES (?,?,?) "
            "ON CONFLICT(entity) DO UPDATE SET cursor=excluded.cursor, last_sync_at=excluded.last_sync_at",
            (entity, str(cursor or ""), now))


def lightspeed_sync_status() -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM lightspeed_sync_state")]


def get_lightspeed_auth() -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM lightspeed_auth WHERE id = 1").fetchone()
        return dict(row) if row else None


def save_lightspeed_auth(domain_prefix: str, access_token: str, refresh_token: str,
                         expires_at: str) -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        conn.execute(
            "INSERT INTO lightspeed_auth (id, domain_prefix, access_token, refresh_token, "
            "expires_at, updated_at) VALUES (1, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET domain_prefix=excluded.domain_prefix, "
            "access_token=excluded.access_token, refresh_token=excluded.refresh_token, "
            "expires_at=excluded.expires_at, updated_at=excluded.updated_at",
            (domain_prefix, access_token, refresh_token, expires_at, now))


def clear_lightspeed_auth() -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM lightspeed_auth WHERE id = 1")


# --- Charlie learnings (review-then-learn queue) -----------------------------
def add_learning(body: str, scope: str = "internal", source: str = "manual",
                 title: str = "", context: str = "", pii_note: str = "",
                 created_by: str = "") -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO charlie_learnings (created_at, created_by, source, scope, status, "
            "title, body, context, pii_note) VALUES (?,?,?,?,'pending',?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), created_by, source,
             ("public" if scope == "public" else "internal"), title.strip(),
             body.strip(), (context or "").strip(), (pii_note or "").strip()))
        return int(cur.lastrowid)


def list_learnings(status: Optional[str] = None, limit: int = 200) -> list[dict]:
    query = "SELECT * FROM charlie_learnings "
    params: tuple = ()
    if status:
        query += "WHERE status = ? "
        params = (status,)
    query += "ORDER BY id DESC LIMIT ?"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, (*params, limit)).fetchall()]


def get_learning(learning_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM charlie_learnings WHERE id = ?", (learning_id,)).fetchone()
        return dict(row) if row else None


def count_pending_learnings() -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM charlie_learnings WHERE status = 'pending'").fetchone()[0]


def decide_learning(learning_id: int, status: str, decided_by: str,
                    note_file: str = "", scope: Optional[str] = None) -> None:
    sets = {"status": status, "decided_by": decided_by,
            "decided_at": datetime.now().isoformat(timespec="seconds")}
    if note_file:
        sets["note_file"] = note_file
    if scope in ("public", "internal"):
        sets["scope"] = scope
    cols = ", ".join(f"{k} = ?" for k in sets)
    with _connect() as conn:
        conn.execute(f"UPDATE charlie_learnings SET {cols} WHERE id = ?",
                     (*sets.values(), learning_id))


def delete_learning(learning_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM charlie_learnings WHERE id = ?", (learning_id,))


# --- Settings (small key/value store, e.g. reminder workflow mapping) --------
def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with _connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row and row["value"] is not None else default


def set_setting(key: str, value: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, value, datetime.now().isoformat(timespec="seconds")),
        )


def delete_setting(key: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))


# --- Appointment reminders ---------------------------------------------------
def add_appointment(
    contact_name: str,
    appt_at: str,
    type_key: str,
    type_label: str,
    email: Optional[str] = None,
    phone: Optional[str] = None,
    workflow_id: Optional[str] = None,
    workflow_name: Optional[str] = None,
    ghl_contact_id: Optional[str] = None,
    ghl_appointment_id: Optional[str] = None,
    created_by: Optional[str] = None,
    note: Optional[str] = None,
    patient_id: Optional[int] = None,
    lead_days: int = 3,
    email_subject: Optional[str] = None,
    email_body: Optional[str] = None,
    sms_text: Optional[str] = None,
    reminder_due_at: Optional[str] = None,
    review_days: int = 0,
    review_body: Optional[str] = None,
    review_due_at: Optional[str] = None,
) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO appointments "
            "(created_at, created_by, contact_name, email, phone, appt_at, "
            " type_key, type_label, workflow_id, workflow_name, ghl_contact_id, "
            " ghl_appointment_id, status, note, patient_id, lead_days, email_subject, "
            " email_body, sms_text, reminder_due_at, review_days, review_body, review_due_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                datetime.now().isoformat(timespec="seconds"),
                created_by, contact_name, email, phone, appt_at,
                type_key, type_label, workflow_id, workflow_name, ghl_contact_id,
                ghl_appointment_id, note, patient_id, lead_days, email_subject,
                email_body, sms_text, reminder_due_at, review_days, review_body, review_due_at,
            ),
        )
        return int(cur.lastrowid)


def get_appointment(appt_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appt_id,)).fetchone()
        return dict(row) if row else None


_APPT_EDIT_FIELDS = {"contact_name", "email", "phone", "appt_at", "type_key", "type_label",
                     "lead_days", "email_subject", "email_body", "sms_text",
                     "reminder_due_at", "review_days", "review_body", "review_due_at", "status"}


def update_appointment(appt_id: int, **fields) -> None:
    sets = {k: v for k, v in fields.items() if k in _APPT_EDIT_FIELDS}
    if not sets:
        return
    cols = ", ".join(f"{k} = ?" for k in sets)
    with _connect() as conn:
        conn.execute(f"UPDATE appointments SET {cols} WHERE id = ?", (*sets.values(), appt_id))


def due_reminders(now_iso: str) -> list[dict]:
    """Scheduled appointments whose reminder is due and not yet sent."""
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM appointments WHERE status = 'scheduled' AND reminder_sent_at IS NULL "
            "AND reminder_due_at IS NOT NULL AND reminder_due_at <= ? ORDER BY reminder_due_at",
            (now_iso,),
        ).fetchall()]


def due_reviews(now_iso: str) -> list[dict]:
    """Appointments whose post-visit review ask is due and not yet sent."""
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM appointments WHERE status != 'cancelled' AND review_sent_at IS NULL "
            "AND review_due_at IS NOT NULL AND review_due_at <= ? ORDER BY review_due_at",
            (now_iso,),
        ).fetchall()]


def mark_reminder_sent(appt_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE appointments SET reminder_sent_at = ? WHERE id = ?",
                     (datetime.now().isoformat(timespec="seconds"), appt_id))


def mark_review_sent(appt_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE appointments SET review_sent_at = ? WHERE id = ?",
                     (datetime.now().isoformat(timespec="seconds"), appt_id))


def clear_reminder_sent(appt_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE appointments SET reminder_sent_at = NULL WHERE id = ?", (appt_id,))


# --- Reminder templates (editable per appointment type) ----------------------
def get_reminder_template(type_key: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM reminder_templates WHERE type_key = ?",
                           (type_key,)).fetchone()
        return dict(row) if row else None


def all_reminder_templates() -> dict:
    with _connect() as conn:
        return {r["type_key"]: dict(r)
                for r in conn.execute("SELECT * FROM reminder_templates").fetchall()}


def save_reminder_template(type_key: str, lead_days: int, email_subject: str,
                           email_body: str, sms_text: str, review_days: int = 0,
                           review_body: str = "", updated_by: str = "") -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        conn.execute(
            "INSERT INTO reminder_templates "
            "(type_key, lead_days, email_subject, email_body, sms_text, review_days, "
            " review_body, updated_at, updated_by) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(type_key) DO UPDATE SET lead_days=excluded.lead_days, "
            "email_subject=excluded.email_subject, email_body=excluded.email_body, "
            "sms_text=excluded.sms_text, review_days=excluded.review_days, "
            "review_body=excluded.review_body, updated_at=excluded.updated_at, "
            "updated_by=excluded.updated_by",
            (type_key, lead_days, email_subject, email_body, sms_text, review_days,
             review_body, now, updated_by),
        )


def delete_reminder_template(type_key: str) -> None:
    """Remove a saved template override so the type falls back to the code default."""
    with _connect() as conn:
        conn.execute("DELETE FROM reminder_templates WHERE type_key = ?", (type_key,))


def list_appointments(status: Optional[str] = None, limit: int = 200) -> list[dict]:
    """Appointments, soonest upcoming first then past. Optional status filter."""
    query = "SELECT * FROM appointments "
    params: list = []
    if status:
        query += "WHERE status = ? "
        params.append(status)
    # Upcoming (appt_at >= now) ascending, then past descending.
    now = datetime.now().isoformat(timespec="minutes")
    query += (
        "ORDER BY CASE WHEN appt_at >= ? THEN 0 ELSE 1 END, "
        "CASE WHEN appt_at >= ? THEN appt_at END ASC, appt_at DESC LIMIT ?"
    )
    params.extend([now, now, limit])
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def list_upcoming_appointments(limit: int = 5) -> list[dict]:
    now = datetime.now().isoformat(timespec="minutes")
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM appointments WHERE status = 'scheduled' AND appt_at >= ? "
            "ORDER BY appt_at ASC LIMIT ?",
            (now, limit),
        ).fetchall()]


def count_upcoming_appointments() -> int:
    now = datetime.now().isoformat(timespec="minutes")
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM appointments WHERE status = 'scheduled' AND appt_at >= ?",
            (now,),
        ).fetchone()[0]


def cancel_appointment(appt_id: int) -> None:
    with _connect() as conn:
        conn.execute("UPDATE appointments SET status = 'cancelled' WHERE id = ?", (appt_id,))


def list_appointments_for(ghl_contact_id: Optional[str] = None,
                          email: Optional[str] = None,
                          phone: Optional[str] = None) -> list[dict]:
    """All appointments for one person (matched by GHL id, else email/phone)."""
    clauses, params = [], []
    if ghl_contact_id:
        clauses.append("ghl_contact_id = ?"); params.append(ghl_contact_id)
    if email:
        clauses.append("lower(email) = ?"); params.append(email.lower())
    if phone:
        clauses.append("phone = ?"); params.append(phone)
    if not clauses:
        return []
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM appointments WHERE {' OR '.join(clauses)} ORDER BY appt_at DESC",
            params,
        ).fetchall()]


def list_client_summaries() -> list[dict]:
    """One row per distinct person we've scheduled, for the Clients list.

    Grouped by GHL contact id when known, else email, else phone. Returns the
    most recent name/contact info plus appointment counts and next/last dates.
    """
    with _connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM appointments ORDER BY created_at DESC"
        ).fetchall()]
    now = datetime.now().isoformat(timespec="minutes")
    groups: dict[str, dict] = {}
    for a in rows:
        key = a.get("ghl_contact_id") or (a.get("email") or "").lower() or a.get("phone") or f"row{a['id']}"
        g = groups.get(key)
        if not g:
            g = groups[key] = {
                "key": key,
                "contact_id": a.get("ghl_contact_id") or "",
                "name": a.get("contact_name"),
                "email": a.get("email") or "",
                "phone": a.get("phone") or "",
                "total": 0, "upcoming": 0,
                "next_appt": None, "last_appt": None,
            }
        # First-seen (newest created) wins for display fields already set above.
        g["contact_id"] = g["contact_id"] or (a.get("ghl_contact_id") or "")
        g["email"] = g["email"] or (a.get("email") or "")
        g["phone"] = g["phone"] or (a.get("phone") or "")
        if a.get("status") != "cancelled":
            g["total"] += 1
            at = a.get("appt_at")
            if at and at >= now:
                g["upcoming"] += 1
                if g["next_appt"] is None or at < g["next_appt"]:
                    g["next_appt"] = at
            if g["last_appt"] is None or (at and at > g["last_appt"]):
                g["last_appt"] = at
    return sorted(groups.values(),
                  key=lambda g: g["next_appt"] or g["last_appt"] or "", reverse=True)


# --- Charlie's Inbox (conversations) -----------------------------------------
def add_inbox_message(convo_id: int, role: str, body: str,
                      via: Optional[str] = None) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO inbox_messages (convo_id, created_at, role, body, via) "
            "VALUES (?, ?, ?, ?, ?)",
            (convo_id, datetime.now().isoformat(timespec="seconds"), role, body, via),
        )
        conn.execute("UPDATE inbox_convos SET updated_at = ? WHERE id = ?",
                     (datetime.now().isoformat(timespec="seconds"), convo_id))
        return int(cur.lastrowid)


def get_open_convo_by_phone(phone: str) -> Optional[dict]:
    if not phone:
        return None
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM inbox_convos WHERE phone = ? AND status = 'open' "
            "ORDER BY id DESC LIMIT 1", (phone,),
        ).fetchone()
        return dict(row) if row else None


def get_or_create_convo(phone: Optional[str] = None, contact_id: Optional[str] = None,
                        contact_name: Optional[str] = None, email: Optional[str] = None,
                        channel: str = "sms") -> dict:
    """Find the open conversation for this phone, or start a new one."""
    existing = get_open_convo_by_phone(phone) if phone else None
    if existing:
        # Backfill contact identity if we learn it later.
        with _connect() as conn:
            conn.execute(
                "UPDATE inbox_convos SET "
                "contact_id = COALESCE(NULLIF(?, ''), contact_id), "
                "contact_name = COALESCE(NULLIF(?, ''), contact_name), "
                "email = COALESCE(NULLIF(?, ''), email) WHERE id = ?",
                (contact_id or "", contact_name or "", email or "", existing["id"]),
            )
        return get_convo(existing["id"])
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO inbox_convos (contact_id, contact_name, phone, email, channel, "
            " status, attention, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'open', 'none', ?, ?)",
            (contact_id, contact_name, phone, email, channel, now, now),
        )
        new_id = int(cur.lastrowid)
    return get_convo(new_id)


def get_convo(convo_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM inbox_convos WHERE id = ?", (convo_id,)).fetchone()
        return dict(row) if row else None


def list_convo_messages(convo_id: int) -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM inbox_messages WHERE convo_id = ? ORDER BY id ASC",
            (convo_id,),
        ).fetchall()]


def set_convo_attention(convo_id: int, attention: str, draft: Optional[str] = None,
                        handoff_note: Optional[str] = None) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE inbox_convos SET attention = ?, draft = ?, handoff_note = ?, "
            "updated_at = ? WHERE id = ?",
            (attention, draft, handoff_note,
             datetime.now().isoformat(timespec="seconds"), convo_id),
        )


def set_convo_contact_id(convo_id: int, contact_id: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE inbox_convos SET contact_id = ? WHERE id = ?",
                     (contact_id, convo_id))


def close_convo(convo_id: int, by: str, reason: str = "team handling") -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        conn.execute(
            "UPDATE inbox_convos SET status = 'closed', attention = 'none', "
            "closed_by = ?, closed_at = ?, close_reason = ?, updated_at = ? WHERE id = ?",
            (by, now, reason, now, convo_id),
        )


def list_inbox(status: str = "open", limit: int = 100) -> list[dict]:
    """Conversations for the inbox (newest activity first), each with its messages."""
    with _connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM inbox_convos WHERE status = ? "
            "ORDER BY updated_at DESC, id DESC LIMIT ?", (status, limit),
        ).fetchall()]
    for c in rows:
        c["messages"] = list_convo_messages(c["id"])
    return rows


def count_inbox_attention() -> int:
    """Open conversations that need a team member (draft to send or hand-off)."""
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM inbox_convos WHERE status = 'open' AND attention != 'none'"
        ).fetchone()[0]


# --- Granola meeting notes ---------------------------------------------------
def upsert_meeting(granola_id: str, category: str, title: str,
                   meeting_date: Optional[str] = None, folder: Optional[str] = None,
                   attendees: Optional[str] = None, summary: Optional[str] = None,
                   transcript: Optional[str] = None) -> dict:
    """
    Insert a pulled Granola meeting into the queue if we haven't seen it. Returns
    {"id", "new"}. Existing rows are refreshed with any newly-available summary/
    transcript but keep their status (so a confirmed note stays confirmed).
    """
    now = datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        row = conn.execute(
            "SELECT id FROM meetings WHERE granola_id = ?", (granola_id,)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE meetings SET title = ?, meeting_date = ?, folder = ?, "
                "attendees = ?, "
                "summary = COALESCE(NULLIF(?, ''), summary), "
                "transcript = COALESCE(NULLIF(?, ''), transcript) "
                "WHERE id = ?",
                (title, meeting_date, folder, attendees, summary or "",
                 transcript or "", row["id"]),
            )
            return {"id": int(row["id"]), "new": False}
        status = "filed" if category == "team" else "pending"
        cur = conn.execute(
            "INSERT INTO meetings (granola_id, category, title, meeting_date, folder, "
            " attendees, summary, transcript, status, captured_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (granola_id, category, title, meeting_date, folder, attendees,
             summary, transcript, status, now),
        )
        return {"id": int(cur.lastrowid), "new": True}


def list_meetings(category: Optional[str] = None, status: Optional[str] = None,
                  limit: int = 200) -> list[dict]:
    """Meetings, newest by meeting date first. Optional category/status filter."""
    query = "SELECT * FROM meetings "
    clauses, params = [], []
    if category:
        clauses.append("category = ?"); params.append(category)
    if status:
        clauses.append("status = ?"); params.append(status)
    if clauses:
        query += "WHERE " + " AND ".join(clauses) + " "
    query += "ORDER BY COALESCE(meeting_date, captured_at) DESC, id DESC LIMIT ?"
    params.append(limit)
    with _connect() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


def get_meeting(meeting_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM meetings WHERE id = ?", (meeting_id,)).fetchone()
        return dict(row) if row else None


def count_pending_meetings() -> int:
    """Client consults still waiting to be confirmed (for the sidebar badge)."""
    with _connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM meetings WHERE category = 'client' AND status = 'pending'"
        ).fetchone()[0]


def confirm_meeting(meeting_id: int, contact_id: str, client_name: str,
                    confirmed_by: str, client_phone: Optional[str] = None,
                    client_email: Optional[str] = None,
                    obsidian_file: Optional[str] = None,
                    ghl_note_id: Optional[str] = None) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE meetings SET status = 'confirmed', client_contact_id = ?, "
            "client_name = ?, client_phone = ?, client_email = ?, obsidian_file = ?, "
            "ghl_note_id = ?, confirmed_by = ?, confirmed_at = ? WHERE id = ?",
            (contact_id, client_name, client_phone, client_email, obsidian_file,
             ghl_note_id, confirmed_by, datetime.now().isoformat(timespec="seconds"),
             meeting_id),
        )


def dismiss_meeting(meeting_id: int, by: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE meetings SET status = 'dismissed', confirmed_by = ?, confirmed_at = ? "
            "WHERE id = ?",
            (by, datetime.now().isoformat(timespec="seconds"), meeting_id),
        )


def set_meeting_obsidian_file(meeting_id: int, path: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE meetings SET obsidian_file = ? WHERE id = ?", (path, meeting_id))


# --- Charlie chat history -----------------------------------------------------
def add_charlie_message(user_email: str, role: str, content: str) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO charlie_messages (created_at, user_email, role, content) "
            "VALUES (?, ?, ?, ?)",
            (datetime.now().isoformat(timespec="seconds"), user_email.lower(), role, content),
        )
        return int(cur.lastrowid)


def list_charlie_messages(user_email: str, limit: int = 40) -> list[dict]:
    """This user's most recent Charlie turns, oldest-first for display."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM charlie_messages WHERE user_email = ? "
            "ORDER BY id DESC LIMIT ?",
            (user_email.lower(), limit),
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def clear_charlie_messages(user_email: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM charlie_messages WHERE user_email = ?", (user_email.lower(),))


def add_charlie_action(user_email: str, channel: str, recipient: str, body: str,
                       subject: Optional[str] = None, contact_id: Optional[str] = None) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO charlie_actions "
            "(created_at, user_email, channel, recipient, subject, body, contact_id, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
            (datetime.now().isoformat(timespec="seconds"), user_email.lower(),
             channel, recipient, subject, body, contact_id),
        )
        return int(cur.lastrowid)


def get_charlie_action(action_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM charlie_actions WHERE id = ?", (action_id,)).fetchone()
        return dict(row) if row else None


def latest_pending_action(user_email: str) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM charlie_actions WHERE user_email = ? AND status = 'pending' "
            "ORDER BY id DESC LIMIT 1",
            (user_email.lower(),),
        ).fetchone()
        return dict(row) if row else None


def list_charlie_actions(limit: int = 100) -> list[dict]:
    """Resolved Charlie sends (sent/failed/cancelled), newest first — the send log."""
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM charlie_actions WHERE status != 'pending' "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()]


def set_charlie_action_status(action_id: int, status: str, result: Optional[str] = None) -> None:
    sent_at = datetime.now().isoformat(timespec="seconds") if status == "sent" else None
    with _connect() as conn:
        conn.execute(
            "UPDATE charlie_actions SET status = ?, result = ?, sent_at = ? WHERE id = ?",
            (status, result, sent_at, action_id),
        )


def list_messages_for_phone(phone: str) -> list[dict]:
    """After-hours call messages for a given phone number, newest first."""
    if not phone:
        return []
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT m.*, c.phone AS client_phone, c.name AS client_name "
            "FROM messages m JOIN clients c ON c.id = m.client_id "
            "WHERE c.phone = ? ORDER BY m.id DESC",
            (phone,),
        ).fetchall()]


# --- Dashboard metrics (for the Overview charts) -----------------------------
def status_breakdown() -> dict:
    """How many messages are still new vs. responded (all-time)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) c FROM messages GROUP BY status"
        ).fetchall()
    counts = {r["status"]: r["c"] for r in rows}
    new = counts.get("new", 0)
    responded = counts.get("responded", 0)
    return {"new": new, "responded": responded, "total": new + responded}


def messages_by_day(days: int = 14) -> list[dict]:
    """
    A continuous per-day series for the last `days` days (gap-filled with zeros),
    oldest first. Each entry: day (ISO), label (day-of-month), weekday, total,
    responded, new. Drives the Overview activity chart.
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT date(created_at) d, COUNT(*) total, "
            "SUM(CASE WHEN status = 'responded' THEN 1 ELSE 0 END) responded "
            "FROM messages GROUP BY date(created_at)"
        ).fetchall()
    by_day = {r["d"]: (r["total"], r["responded"] or 0) for r in rows}
    today = datetime.now().date()
    out: list[dict] = []
    for i in range(days - 1, -1, -1):
        d = today - timedelta(days=i)
        total, responded = by_day.get(d.isoformat(), (0, 0))
        out.append({
            "day": d.isoformat(),
            "label": d.strftime("%-d"),
            "weekday": d.strftime("%a"),
            "total": total,
            "responded": responded,
            "new": total - responded,
        })
    return out
