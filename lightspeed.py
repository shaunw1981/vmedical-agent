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
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Iterator, Optional

import httpx

import config


class LightspeedError(RuntimeError):
    pass


class NotConfigured(LightspeedError):
    pass


# --- Auth (personal token OR OAuth) ------------------------------------------

def _domain_prefix() -> str:
    """The retailer subdomain — from env for a personal token, or from the
    stored OAuth record (set during the connect callback)."""
    if config.LIGHTSPEED_PERSONAL_TOKEN and config.LIGHTSPEED_DOMAIN_PREFIX:
        return config.LIGHTSPEED_DOMAIN_PREFIX
    import db
    auth = db.get_lightspeed_auth() or {}
    return (auth.get("domain_prefix") or config.LIGHTSPEED_DOMAIN_PREFIX or "").strip()


def _base_url() -> str:
    prefix = _domain_prefix()
    if not prefix:
        raise NotConfigured("No Lightspeed domain prefix (connect the account first).")
    return f"https://{prefix}.retail.lightspeed.app"


def _token_endpoint(prefix: str) -> str:
    return f"https://{prefix}.retail.lightspeed.app/api/1.0/token"


def _access_token() -> str:
    """A usable bearer token. Personal token if configured; otherwise the stored
    OAuth access token, refreshed when it's within 60s of expiry."""
    if config.LIGHTSPEED_PERSONAL_TOKEN:
        return config.LIGHTSPEED_PERSONAL_TOKEN
    import db
    auth = db.get_lightspeed_auth()
    if not auth or not auth.get("refresh_token"):
        raise NotConfigured("Lightspeed isn't connected yet — run the connect flow.")
    if _expired(auth.get("expires_at")):
        auth = refresh()
    return auth.get("access_token") or ""


def _expired(expires_at: Optional[str]) -> bool:
    if not expires_at:
        return True
    try:
        exp = datetime.fromisoformat(expires_at)
    except ValueError:
        return True
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= exp


def _store_token_response(prefix: str, data: dict, prev_refresh: str = "") -> dict:
    """Persist a token response. Keeps the previous refresh token if the
    response doesn't include a new one."""
    import db
    access = data.get("access_token") or ""
    refresh_tok = data.get("refresh_token") or prev_refresh
    expires_in = data.get("expires_in")
    try:
        secs = int(expires_in) if expires_in is not None else 3600
    except (TypeError, ValueError):
        secs = 3600
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=max(60, secs) - 60)).isoformat()
    dp = data.get("domain_prefix") or prefix
    db.save_lightspeed_auth(dp, access, refresh_tok, expires_at)
    return db.get_lightspeed_auth() or {}


def authorize_url(state: str) -> str:
    """The URL to send the retailer to, to approve the connection."""
    if not config.lightspeed_oauth_configured():
        raise NotConfigured("Set LIGHTSPEED_CLIENT_ID and LIGHTSPEED_CLIENT_SECRET.")
    params = {
        "response_type": "code",
        "client_id": config.LIGHTSPEED_CLIENT_ID,
        "redirect_uri": config.LIGHTSPEED_REDIRECT_URI,
        "state": state,
    }
    if config.LIGHTSPEED_SCOPES:
        params["scope"] = config.LIGHTSPEED_SCOPES
    from urllib.parse import urlencode
    return f"{config.LIGHTSPEED_AUTH_URL}?{urlencode(params)}"


def exchange_code(code: str, domain_prefix: str) -> dict:
    """Exchange the authorization code for tokens and store them."""
    if not (code and domain_prefix):
        raise LightspeedError("Missing code or domain_prefix on the callback.")
    body = {
        "code": code,
        "client_id": config.LIGHTSPEED_CLIENT_ID,
        "client_secret": config.LIGHTSPEED_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "redirect_uri": config.LIGHTSPEED_REDIRECT_URI,
    }
    with httpx.Client(timeout=30) as client:
        r = client.post(_token_endpoint(domain_prefix), data=body)
    if r.status_code >= 400:
        raise LightspeedError(f"Token exchange failed: {r.status_code} {(r.text or '')[:300]}")
    return _store_token_response(domain_prefix, r.json())


def refresh() -> dict:
    """Refresh the OAuth access token using the stored refresh token."""
    import db
    auth = db.get_lightspeed_auth()
    if not auth or not auth.get("refresh_token"):
        raise NotConfigured("No refresh token stored.")
    prefix = auth.get("domain_prefix") or config.LIGHTSPEED_DOMAIN_PREFIX
    body = {
        "refresh_token": auth["refresh_token"],
        "client_id": config.LIGHTSPEED_CLIENT_ID,
        "client_secret": config.LIGHTSPEED_CLIENT_SECRET,
        "grant_type": "refresh_token",
    }
    with httpx.Client(timeout=30) as client:
        r = client.post(_token_endpoint(prefix), data=body)
    if r.status_code >= 400:
        raise LightspeedError(f"Token refresh failed: {r.status_code} {(r.text or '')[:300]}")
    return _store_token_response(prefix, r.json(), prev_refresh=auth["refresh_token"])


# --- Low-level HTTP ----------------------------------------------------------

def _headers() -> dict:
    return {
        "Authorization": f"Bearer {_access_token()}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


def _api_url(path: str) -> str:
    ver = config.LIGHTSPEED_API_VERSION
    path = path.lstrip("/")
    return f"{_base_url()}/api/{ver}/{path}"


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
