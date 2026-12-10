"""Lightspeed X-Series (POS) API client.

Phase 1 scaffold: a thin, defensive client around the X-Series 2.0 API used to
pull customers and sales (purchase history) into the dashboard.

Auth: a Personal token sent in the Authorization header (set
LIGHTSPEED_PERSONAL_TOKEN + LIGHTSPEED_DOMAIN_PREFIX). OAuth can be layered on
later without changing the call sites.

Pagination: X-Series 2.0 is version/cursor based — each list response carries a
`version.max` we resume from via the `after` parameter, with `page_size` up to
200. The exact response shape is confirmed in Phase 0 against a live call; the
parsing below is isolated in small helpers (`_extract_items`, `_extract_cursor`,
`parse_sale`, `parse_customer`) so it's a one-line change if a field name
differs.

Nothing here reaches the network until a credentialled call is made, so the
module imports safely in any environment.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Iterator, Optional

import httpx

import config


class LightspeedError(RuntimeError):
    pass


class NotConfigured(LightspeedError):
    pass


# --- Low-level HTTP ----------------------------------------------------------

def _headers() -> dict:
    return {
        "Authorization": f"Bearer {config.LIGHTSPEED_PERSONAL_TOKEN}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _api_url(path: str) -> str:
    base = config.lightspeed_base_url()
    if not base:
        raise NotConfigured("LIGHTSPEED_DOMAIN_PREFIX is not set.")
    ver = config.LIGHTSPEED_API_VERSION
    path = path.lstrip("/")
    return f"{base}/api/{ver}/{path}"


def _retry_after_seconds(resp: httpx.Response) -> float:
    """X-Series sends Retry-After as an HTTP date (RFC 1123); fall back to a
    plain number of seconds, then a sane default."""
    ra = resp.headers.get("Retry-After", "")
    if not ra:
        return 5.0
    try:
        return max(1.0, float(ra))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(ra)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(1.0, (when - datetime.now(timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return 5.0


def get(path: str, params: Optional[dict] = None, *, max_retries: int = 5) -> dict:
    """GET a path under /api/{version}/, honouring 429 Retry-After with backoff."""
    if not config.lightspeed_enabled():
        raise NotConfigured("Lightspeed is not configured (set LIGHTSPEED_DOMAIN_PREFIX "
                            "and LIGHTSPEED_PERSONAL_TOKEN).")
    url = _api_url(path)
    attempt = 0
    while True:
        with httpx.Client(timeout=30) as client:
            resp = client.get(url, headers=_headers(), params=params)
        if resp.status_code == 429 and attempt < max_retries:
            time.sleep(min(60.0, _retry_after_seconds(resp)))
            attempt += 1
            continue
        if resp.status_code >= 500 and attempt < max_retries:
            time.sleep(min(30.0, 2 ** attempt))
            attempt += 1
            continue
        if resp.status_code >= 400:
            raise LightspeedError(f"{resp.status_code} {resp.request.method} {path}: "
                                  f"{(resp.text or '')[:300]}")
        try:
            return resp.json()
        except ValueError as e:
            raise LightspeedError(f"Non-JSON response from {path}: {e}") from e


# --- Response shape helpers (confirm against a live payload in Phase 0) -------

def _extract_items(payload: dict) -> list:
    """X-Series 2.0 returns {'data': [...], 'version': {...}}. Be lenient."""
    if isinstance(payload, dict):
        for key in ("data", "customers", "sales", "products"):
            if isinstance(payload.get(key), list):
                return payload[key]
    return payload if isinstance(payload, list) else []


def _extract_cursor(payload: dict) -> str:
    """The max version in this page, used as the `after` cursor next time."""
    if isinstance(payload, dict):
        v = payload.get("version")
        if isinstance(v, dict) and v.get("max") is not None:
            return str(v["max"])
        if v is not None and not isinstance(v, dict):
            return str(v)
    return ""


def _paginate(path: str, after: str = "", params: Optional[dict] = None) -> Iterator[dict]:
    """Yield every item from a list endpoint, following the version cursor.
    Stops when a page comes back empty."""
    cursor = after or ""
    base_params = dict(params or {})
    base_params.setdefault("page_size", config.LIGHTSPEED_PAGE_SIZE)
    while True:
        p = dict(base_params)
        if cursor:
            p["after"] = cursor
        payload = get(path, p)
        items = _extract_items(payload)
        if not items:
            break
        for it in items:
            yield it
        new_cursor = _extract_cursor(payload)
        # No forward progress → stop (avoids an infinite loop on an odd payload).
        if not new_cursor or new_cursor == cursor:
            break
        cursor = new_cursor


# --- Typed-ish accessors -----------------------------------------------------

def _money(v) -> Optional[float]:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def parse_customer(c: dict) -> dict:
    """Normalise the fields we match on. Lightspeed splits name into
    first_name/last_name; `name` may also be present."""
    first = (c.get("first_name") or "").strip()
    last = (c.get("last_name") or "").strip()
    name = (c.get("name") or f"{first} {last}").strip()
    phone = (c.get("phone") or c.get("mobile") or c.get("fax") or "").strip()
    return {
        "id": str(c.get("id") or ""),
        "first_name": first, "last_name": last, "name": name,
        "email": (c.get("email") or "").strip(),
        "phone": phone,
        "version": c.get("version"),
        "raw": c,
    }


def parse_sale(s: dict) -> dict:
    """Normalise a sale into {sale, lines} for db.upsert_lightspeed_sale.
    Line-item/field names are isolated here so Phase 0 can tune them."""
    import json as _json
    cust = s.get("customer_id") or (s.get("customer") or {}).get("id")
    raw_lines = s.get("line_items") or s.get("register_sale_products") or []
    lines = []
    for ln in raw_lines:
        qty = ln.get("quantity")
        price = _money(ln.get("price") if ln.get("price") is not None else ln.get("unit_price"))
        tax = _money(ln.get("tax") if ln.get("tax") is not None else ln.get("unit_tax"))
        disc = _money(ln.get("discount") if ln.get("discount") is not None else ln.get("discount_total"))
        try:
            qn = float(qty) if qty is not None else None
        except (TypeError, ValueError):
            qn = None
        total = None
        if price is not None and qn is not None:
            total = round(price * qn - (disc or 0) + (tax or 0), 2)
        lines.append({
            "product_id": str(ln.get("product_id") or ""),
            "product_name": (ln.get("name") or ln.get("product_name") or "").strip(),
            "sku": (ln.get("sku") or "").strip(),
            "quantity": qn, "price": price, "discount": disc, "tax": tax, "total": total,
        })
    sale = {
        "id": str(s.get("id") or ""),
        "ls_customer_id": str(cust or ""),
        "sale_date": (s.get("sale_date") or s.get("created_at") or "")[:19] if isinstance(
            s.get("sale_date") or s.get("created_at"), str) else "",
        "status": s.get("status") or s.get("state") or "",
        "invoice_number": str(s.get("invoice_number") or s.get("invoice_sequence") or ""),
        "total_price": _money(s.get("total_price")),
        "total_tax": _money(s.get("total_tax")),
        "note": (s.get("note") or "").strip() if isinstance(s.get("note"), str) else "",
        "version": s.get("version"),
        "raw_json": _json.dumps(s),
    }
    return {"sale": sale, "lines": lines}


# --- Public list iterators ---------------------------------------------------

def iter_customers(after: str = "") -> Iterator[dict]:
    for c in _paginate("customers", after=after):
        yield parse_customer(c)


def iter_sales(after: str = "") -> Iterator[dict]:
    for s in _paginate("sales", after=after):
        yield parse_sale(s)


def get_product(product_id: str) -> Optional[dict]:
    if not product_id:
        return None
    payload = get(f"products/{product_id}")
    data = payload.get("data") if isinstance(payload, dict) else None
    p = data if isinstance(data, dict) else payload
    if not isinstance(p, dict):
        return None
    return {"id": str(p.get("id") or product_id),
            "name": (p.get("name") or "").strip(),
            "sku": (p.get("sku") or "").strip()}


def ping() -> dict:
    """Phase 0 smoke test — fetch one customer to confirm auth + base URL."""
    return get("customers", {"page_size": 1})
