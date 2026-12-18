#!/usr/bin/env python3
"""Sync Lightspeed X-Series (POS) customers + sales into the dashboard.

Pulls customers (to match to patient records) and sales (purchase history),
storing them locally. Uses the version cursor so after the first backfill it
only fetches what changed.

Run it on the machine that holds data/app.db (the clinic Mac), with the app's
virtualenv, after setting the Lightspeed env vars (LIGHTSPEED_DOMAIN_PREFIX,
LIGHTSPEED_PERSONAL_TOKEN):

    .venv/bin/python sync_lightspeed.py --ping              # auth smoke test
    .venv/bin/python sync_lightspeed.py --backfill          # full first pull
    .venv/bin/python sync_lightspeed.py                     # incremental (cursor)
    .venv/bin/python sync_lightspeed.py --limit 50          # cap, for testing

Customer→patient matching is conservative: Lightspeed-id, then exact email,
then phone (last 10 digits), then exact first+last name. Anything weaker is left
unmatched and shown on the Insurance/POS "unmatched sales" screen for a manual
link — it never auto-merges on a guess.
"""
import sys
from typing import Optional

import config
import db
import lightspeed


def match_patient(c: dict):
    """(patient_dict | None, how)."""
    p = db.get_patient_by_lightspeed(c["id"])
    if p:
        return p, "id"
    if c.get("email"):
        p = db.find_patient_by_email(c["email"])
        if p:
            return p, "email"
    if c.get("phone"):
        p = db.find_patient_by_phone(c["phone"])
        if p:
            return p, "phone"
    if c.get("first_name") and c.get("last_name"):
        p = db.find_patient_by_name(c["first_name"], c["last_name"])
        if p:
            return p, "name"
    return None, ""


def _usable_customer(c: dict) -> bool:
    """Enough identity to be worth a patient record (skip blank/anonymous
    walk-in customers)."""
    name = (c.get("first_name") or "").strip() or (c.get("last_name") or "").strip()
    if (c.get("email") or "").strip():
        return True
    if not name:
        return False
    # Skip obvious placeholder customers.
    low = ((c.get("first_name") or "") + " " + (c.get("last_name") or "")).strip().lower()
    return low not in ("walk in", "walk-in", "walkin", "cash", "cash sale", "customer")


def sync_customers(backfill: bool, limit: int = 0, create_missing: Optional[bool] = None) -> dict:
    if create_missing is None:
        create_missing = config.LIGHTSPEED_AUTO_CREATE_PATIENTS
    cursor = "" if backfill else db.get_sync_cursor("customers")
    stats = {"seen": 0, "matched": 0, "linked": 0, "created": 0, "unmatched": 0}
    last_version = cursor
    for c in lightspeed.iter_customers(after=cursor):
        stats["seen"] += 1
        p, how = match_patient(c)
        if p:
            stats["matched"] += 1
            # Store the link if the record doesn't already have it.
            if not (p.get("lightspeed_customer_id") or "").strip():
                db.set_patient_lightspeed(p["id"], c["id"])
                stats["linked"] += 1
        elif create_missing and _usable_customer(c):
            # New/unmatched Lightspeed customer → create the patient and link it.
            pid = db.create_patient(c.get("first_name", ""), c.get("last_name", ""),
                                    email=c.get("email", ""), phone=c.get("phone", ""),
                                    created_by="lightspeed")
            db.set_patient_lightspeed(pid, c["id"])
            stats["created"] += 1
        else:
            stats["unmatched"] += 1
        if c.get("version") is not None:
            last_version = str(c["version"])
        if limit and stats["seen"] >= limit:
            break
    if last_version and not limit:
        db.set_sync_cursor("customers", last_version)
    return stats


def _product_lookup(cache: dict, pid: str):
    if not pid:
        return "", ""
    if pid in cache:
        return cache[pid]
    prod = db.get_lightspeed_product(pid)
    if prod and (prod.get("name") or prod.get("sku")):
        cache[pid] = (prod.get("name") or "", prod.get("sku") or "")
        return cache[pid]
    fetched = None
    try:
        fetched = lightspeed.get_product(pid)
    except lightspeed.LightspeedError:
        fetched = None
    if fetched:
        db.upsert_lightspeed_product(fetched["id"], fetched["name"], fetched["sku"])
        cache[pid] = (fetched["name"], fetched["sku"])
    else:
        cache[pid] = ("", "")
    return cache[pid]


def sync_sales(backfill: bool, limit: int = 0) -> dict:
    cursor = "" if backfill else db.get_sync_cursor("sales")
    stats = {"seen": 0, "stored": 0, "matched": 0, "unmatched": 0}
    cache: dict = {}
    last_version = cursor
    for parsed in lightspeed.iter_sales(after=cursor):
        sale, lines = parsed["sale"], parsed["lines"]
        stats["seen"] += 1
        # Fill in product names/skus from the cache (fetch + cache on miss).
        for ln in lines:
            if not ln.get("product_name"):
                name, sku = _product_lookup(cache, ln.get("product_id"))
                ln["product_name"] = ln["product_name"] or name
                ln["sku"] = ln["sku"] or sku
        patient = db.get_patient_by_lightspeed(sale["ls_customer_id"]) if sale["ls_customer_id"] else None
        pid = patient["id"] if patient else None
        db.upsert_lightspeed_sale(sale, lines, patient_id=pid)
        stats["stored"] += 1
        stats["matched" if pid else "unmatched"] += 1
        if sale.get("version") is not None:
            last_version = str(sale["version"])
        if limit and stats["seen"] >= limit:
            break
    if last_version and not limit:
        db.set_sync_cursor("sales", last_version)
    return stats


def run_sync(backfill: bool = False, limit: int = 0) -> dict:
    """Run a customers + sales sync and return combined stats. Importable so the
    dashboard's 'Sync now' button and the scheduled job can both call it."""
    db.init_db()
    cust = sync_customers(backfill, limit)
    relinked = db.relink_unmatched_sales()   # attach old sales to just-created patients
    sales = sync_sales(backfill, limit)
    return {"customers": cust, "sales": sales, "relinked": relinked,
            "total_sales": db.count_lightspeed_sales()}


def main(argv: list) -> int:
    if not config.lightspeed_enabled():
        print("Lightspeed isn't configured. Set LIGHTSPEED_DOMAIN_PREFIX and "
              "LIGHTSPEED_PERSONAL_TOKEN in the environment (.env) and retry.")
        return 1

    if "--ping" in argv:
        try:
            payload = lightspeed.ping()
        except lightspeed.LightspeedError as e:
            print(f"Ping failed: {e}")
            return 1
        items = lightspeed._extract_items(payload)
        print(f"OK — reached {config.lightspeed_base_url()} "
              f"(api {config.LIGHTSPEED_API_VERSION}); sample returned {len(items)} customer(s).")
        if items:
            import json
            print("First customer keys:", sorted(items[0].keys()))
        return 0

    db.init_db()
    backfill = "--backfill" in argv
    limit = 0
    if "--limit" in argv:
        try:
            limit = int(argv[argv.index("--limit") + 1])
        except (ValueError, IndexError):
            limit = 0

    print(f"{'Backfill' if backfill else 'Incremental'} sync"
          + (f" (limit {limit})" if limit else "") + "…")
    cust = sync_customers(backfill, limit)
    print(f"Customers: seen {cust['seen']}, matched {cust['matched']} "
          f"(newly linked {cust['linked']}), created {cust.get('created', 0)}, "
          f"unmatched {cust['unmatched']}")
    relinked = db.relink_unmatched_sales()
    if relinked:
        print(f"Re-linked {relinked} previously-unmatched sale(s) to patients.")
    sales = sync_sales(backfill, limit)
    print(f"Sales: seen {sales['seen']}, stored {sales['stored']}, "
          f"matched to a patient {sales['matched']}, unmatched {sales['unmatched']}")
    print(f"Total sales on file: {db.count_lightspeed_sales()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
