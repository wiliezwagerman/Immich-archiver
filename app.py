#!/usr/bin/env python3
"""
Immich-archiver: één webapp om foto's van telefoonaccounts te archiveren
(naar de SMB-share) of te verwijderen, vanuit een fotoraster met meervoudige selectie.

De API-keys blijven op de server; de browser praat alleen met deze app.
"""
import base64
import hashlib
import hmac
import ipaddress
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel

IMMICH_URL = os.environ["IMMICH_URL"].rstrip("/") + "/api"
ARCHIVE_ROOT = Path(os.environ.get("ARCHIVE_ROOT", "/archive"))
SUBFOLDER = os.environ.get("SUBFOLDER", "immich")
# ACCOUNTS="Naam1:key1,Naam2:key2"
ACCOUNTS = []
for part in os.environ["ACCOUNTS"].split(","):
    if ":" in part:
        name, key = part.split(":", 1)
        ACCOUNTS.append({"name": name.strip(), "key": key.strip()})
ADMIN_KEY = os.environ.get("ADMIN_API_KEY", "").strip()
LIBRARY_ID = os.environ.get("EXTERNAL_LIBRARY_ID", "").strip()
FORCE_DELETE = os.environ.get("FORCE_DELETE", "false").lower() == "true"
DRY_RUN = os.environ.get("DRY_RUN", "false").lower() == "true"
# Beveiliging (beide optioneel)
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
ALLOWED_NETWORKS = [ipaddress.ip_network(n.strip(), strict=False)
                    for n in os.environ.get("ALLOWED_NETWORKS", "").split(",") if n.strip()]
ACCESS_LOG = os.environ.get("ACCESS_LOG", "false").lower() == "true"
PAGE_SIZE = 150

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("archiver")
session = requests.Session()
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
STATIC = Path(__file__).parent / "static"


# ---------- Toegang ----------

COOKIE = "ia_session"
SESSION_TOKEN = hmac.new(hashlib.sha256(APP_PASSWORD.encode()).digest(),
                         b"immich-archiver-session", hashlib.sha256).hexdigest()
PUBLIC_PATHS = {"/login", "/manifest.json", "/icon-180.png", "/icon-192.png", "/icon-512.png"}
_failures = {}  # ip -> [tijdstippen van mislukte logins]


def client_ip(request: Request):
    return request.client.host if request.client else ""


def ip_allowed(ip):
    if not ALLOWED_NETWORKS:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return any(addr in net for net in ALLOWED_NETWORKS)


def logged_in(request: Request):
    return not APP_PASSWORD or hmac.compare_digest(request.cookies.get(COOKIE, ""), SESSION_TOKEN)


@app.middleware("http")
async def access_control(request: Request, call_next):
    ip = client_ip(request)
    if not ip_allowed(ip):
        log.warning("Geweigerd: %s niet in ALLOWED_NETWORKS", ip)
        return JSONResponse({"detail": "geen toegang"}, status_code=403)
    if request.url.path not in PUBLIC_PATHS and not logged_in(request):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "niet ingelogd"}, status_code=401)
        return RedirectResponse("/login", status_code=303)
    return await call_next(request)


LOGIN_HTML = """<!DOCTYPE html><html lang="nl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="theme-color" content="#111111">
<link rel="manifest" href="/manifest.json"><link rel="apple-touch-icon" href="/icon-180.png">
<title>Inloggen</title><style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#111;color:#eee;
font:16px -apple-system,system-ui,sans-serif}form{width:min(320px,90vw);display:flex;flex-direction:column;gap:12px}
input,button{font-size:17px;padding:12px;border-radius:10px;border:1px solid #333;background:#1c1c1c;color:#eee}
button{background:#4c8dff;border:0;font-weight:600}p{color:#ff7a7a;margin:0;min-height:1.2em}</style></head>
<body><form method="post" action="/login"><h2 style="margin:0">Foto's sorteren</h2>
<input type="password" name="password" placeholder="Wachtwoord" autocomplete="current-password" autofocus>
<p>__MSG__</p><button>Inloggen</button></form></body></html>"""


def login_page(msg="", status=200):
    return HTMLResponse(LOGIN_HTML.replace("__MSG__", msg), status_code=status)


@app.get("/login")
def login_form(request: Request):
    if not APP_PASSWORD or logged_in(request):
        return RedirectResponse("/", status_code=303)
    return login_page()


@app.post("/login")
async def login(request: Request):
    if not APP_PASSWORD:
        return RedirectResponse("/", status_code=303)
    ip, now = client_ip(request), time.time()
    recent = [t for t in _failures.get(ip, []) if now - t < 600]
    if len(recent) >= 5:
        return login_page("Te veel pogingen, probeer het over 10 minuten opnieuw.", 429)
    form = parse_qs((await request.body()).decode(errors="replace"))
    given = form.get("password", [""])[0]
    if not hmac.compare_digest(given.encode(), APP_PASSWORD.encode()):
        _failures[ip] = recent + [now]
        log.warning("Mislukte login vanaf %s", ip)
        return login_page("Onjuist wachtwoord.", 401)
    _failures.pop(ip, None)
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie(COOKIE, SESSION_TOKEN, max_age=365 * 86400, httponly=True, samesite="lax", secure=secure)
    log.info("Ingelogd vanaf %s", ip)
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(COOKIE)
    return resp


# ---------- Foutafhandeling ----------

@app.exception_handler(requests.HTTPError)
async def upstream_http_error(request: Request, exc: requests.HTTPError):
    status = exc.response.status_code if exc.response is not None else 0
    if status == 404:
        log.debug("Immich 404 voor %s", request.url.path)
        return JSONResponse({"detail": "niet gevonden"}, status_code=404)
    detail = ""
    if exc.response is not None:
        try:
            msg = exc.response.json().get("message", "")
            detail = "; ".join(msg) if isinstance(msg, list) else str(msg)
        except ValueError:
            detail = exc.response.text
    detail = detail.strip()[:300]
    log.warning("Immich gaf %s voor %s: %s", status, request.url.path, detail or "(geen melding)")
    return JSONResponse({"detail": f"Immich gaf {status}" + (f": {detail}" if detail else "")}, status_code=502)


@app.exception_handler(requests.RequestException)
async def upstream_unreachable(request: Request, exc: requests.RequestException):
    log.warning("Immich niet bereikbaar voor %s: %s", request.url.path, type(exc).__name__)
    return JSONResponse({"detail": "Immich niet bereikbaar"}, status_code=502)


# ---------- Immich helpers ----------

def acct(i: int):
    if not 0 <= i < len(ACCOUNTS):
        raise HTTPException(404, "onbekend account")
    return ACCOUNTS[i]


def api(key, method, path, **kw):
    headers = kw.pop("headers", {})
    headers["x-api-key"] = key
    headers.setdefault("Accept", "application/json")
    r = session.request(method, IMMICH_URL + path, headers=headers, timeout=kw.pop("timeout", 120), **kw)
    if not r.ok:
        r.close()
    r.raise_for_status()
    return r


def sha1_b64(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return base64.b64encode(h.digest()).decode()


def year_of(asset):
    for field in ("localDateTime", "fileCreatedAt", "createdAt"):
        if asset.get(field):
            return asset[field][:4]
    return "onbekend"


def target_path(folder, filename, checksum):
    """Vrij pad in de map; None als exact dezelfde foto er al staat."""
    stem, ext = os.path.splitext(filename)
    candidate, n = folder / filename, 1
    while candidate.exists():
        if checksum and sha1_b64(candidate) == checksum:
            return None
        candidate = folder / f"{stem}_{n}{ext}"
        n += 1
    return candidate


def download(key, asset_id, dest, checksum):
    tmp = dest.with_name(dest.name + ".part")
    with api(key, "GET", f"/assets/{asset_id}/original", stream=True,
             headers={"Accept": "application/octet-stream"}) as r, open(tmp, "wb") as f:
        for chunk in r.iter_content(1024 * 1024):
            f.write(chunk)
    if checksum:
        actual = sha1_b64(tmp)
        if actual != checksum:
            tmp.unlink(missing_ok=True)
            raise ValueError(f"checksum klopt niet (Immich {checksum}, bestand {actual})")
        log.info("Checksum OK: %s (SHA-1 %s)", dest.name, actual)
    else:
        log.warning("Geen checksum van Immich voor %s, niet gecontroleerd", dest.name)
    os.replace(tmp, dest)


def copy_to_archive(key, asset_id):
    """Kopieert het origineel naar het archief en geeft de bestandsnaam terug."""
    asset = api(key, "GET", f"/assets/{asset_id}").json()
    folder = ARCHIVE_ROOT / year_of(asset) / SUBFOLDER
    name = asset["originalFileName"]
    if DRY_RUN:
        log.info("[DRY RUN] %s -> %s", name, folder)
        return name
    folder.mkdir(parents=True, exist_ok=True)
    dest = target_path(folder, name, asset.get("checksum"))
    if dest:
        download(key, asset_id, dest, asset.get("checksum"))
        log.info("Gekopieerd: %s", dest)
    else:
        log.info("Staat al in archief met dezelfde checksum: %s", name)
    live_id = asset.get("livePhotoVideoId")
    if live_id:  # videodeel van een live photo ernaast zetten
        live = api(key, "GET", f"/assets/{live_id}").json()
        ext = os.path.splitext(live["originalFileName"])[1] or ".mov"
        live_dest = target_path(folder, os.path.splitext(name)[0] + ext, live.get("checksum"))
        if live_dest:
            download(key, live_id, live_dest, live.get("checksum"))
    return name


def asset_names(key, ids):
    """Bestandsnamen voor de log; bij een fout het asset-id."""
    names = {}
    for asset_id in ids:
        try:
            names[asset_id] = api(key, "GET", f"/assets/{asset_id}", timeout=15).json().get("originalFileName", asset_id)
        except requests.RequestException:
            names[asset_id] = asset_id
    return names


def trash(key, ids, force, names, account_name):
    what = "definitief verwijderd" if force else "naar prullenbak"
    prefix = "[DRY RUN] zou " if DRY_RUN else ""
    for asset_id in ids:
        log.info("%s%s: %s (%s) %s", prefix, account_name, names.get(asset_id, asset_id), asset_id, what)
    if not DRY_RUN:
        api(key, "DELETE", "/assets", json={"ids": ids, "force": force})


def proxy_media(key, path, request: Request):
    headers = {"Accept": "*/*"}
    if "range" in request.headers:
        headers["Range"] = request.headers["range"]
    r = api(key, "GET", path, stream=True, headers=headers, timeout=30)
    out = {k: v for k, v in r.headers.items()
           if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges", "etag")}
    out["Cache-Control"] = "private, max-age=86400"

    def body():
        try:
            yield from r.iter_content(256 * 1024)
        except requests.RequestException:
            log.warning("Stream afgebroken: %s", path.split("?")[0])
        finally:
            r.close()

    return StreamingResponse(body(), status_code=r.status_code, headers=out)


# ---------- API voor de frontend ----------

@app.get("/api/accounts")
def accounts():
    return [{"id": i, "name": a["name"]} for i, a in enumerate(ACCOUNTS)]


def duration_seconds(d):
    """Duur in seconden. Immich v3+ geeft milliseconden (getal), oudere versies "H:MM:SS.ffffff"."""
    if d is None or d == "":
        return None
    if isinstance(d, (int, float)):
        return round(d / 1000)
    try:
        h, m, sec = str(d).split(":")
        return round(int(h) * 3600 + int(m) * 60 + float(sec))
    except ValueError:
        return None


_my_ids = {}


def my_id(account):
    """Gebruikers-id van het account, om gedeelde foto's van partners eruit te filteren."""
    if account not in _my_ids:
        name = acct(account)["name"]
        try:
            _my_ids[account] = api(acct(account)["key"], "GET", "/users/me", timeout=15).json()["id"]
        except requests.HTTPError as e:
            status = e.response.status_code if e.response is not None else 0
            log.warning("%s: eigen gebruikers-id ophalen mislukt (Immich %s). Geef de API-key het recht user.read.",
                        name, status)
            # Liever niets tonen dan foto's van anderen die je dan per ongeluk archiveert
            raise HTTPException(502, f"API-key van {name} mist het recht user.read (Immich {status})")
    return _my_ids[account]


def fetch_page(account, before, page):
    """Eén pagina van één account (nieuwste eerst), vanaf de tijdcursor before (inclusief, +1 ms)."""
    key = acct(account)["key"]
    body = {"page": page, "size": PAGE_SIZE, "order": "desc", "visibility": "timeline"}
    if before:
        body["takenBefore"] = before
    try:
        res = api(key, "POST", "/search/metadata", json=body).json()["assets"]
    except requests.HTTPError as e:
        if e.response is None or e.response.status_code != 400 or "visibility" not in e.response.text:
            raise
        body.pop("visibility")  # oudere Immich-versies kennen dit veld niet
        res = api(key, "POST", "/search/metadata", json=body).json()["assets"]
    return res["items"], bool(res.get("nextPage"))


@app.get("/api/assets")
def assets(accounts: str = "", account: int | None = None, before: str = "", page: int = 1):
    """Foto's van één of meer accounts samen in één tijdlijn, nieuwste eerst.

    Pagineren met een tijdcursor (before) in plaats van alleen paginanummers, zodat nieuwe uploads
    of net verwijderde foto's de lijst niet laten verschuiven; dubbele foto's filtert de frontend.
    Bij meerdere accounts haalt de server van elk account een pagina op en voegt die samen. Alleen
    foto's tot het punt waarop álle accounts volledig zijn opgehaald gaan mee; de rest komt bij de
    volgende aanvraag, zodat er nooit een gat in de tijdlijn valt."""
    ids = [int(x) for x in accounts.split(",") if x.strip().isdigit()] if accounts else []
    if account is not None and not ids:
        ids = [account]
    ids = sorted(set(ids)) or [0]
    for i in ids:
        acct(i)
    started = time.time()
    taken_before = ""
    if before:
        try:
            t = datetime.fromisoformat(before.replace("Z", "+00:00")) + timedelta(milliseconds=1)
            taken_before = t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + \
                f"{t.microsecond // 1000:03d}Z"  # bijv. 2026-11-16T10:00:00.001Z
        except ValueError:
            raise HTTPException(400, "ongeldige cursor")

    merged, cutoff, more = [], "", False
    for i in ids:
        me = my_id(i)
        raw, has_more = fetch_page(i, taken_before, page)
        for a in raw:
            merged.append((a.get("fileCreatedAt") or "", i, me, a))
        if has_more and raw:
            more = True
            last = raw[-1].get("fileCreatedAt") or ""
            cutoff = max(cutoff, last)  # tot hier zijn álle accounts compleet
    merged.sort(key=lambda m: m[0], reverse=True)
    if more:
        merged = [m for m in merged if m[0] >= cutoff]

    items = [{
        "id": a["id"],
        "acc": i,
        "video": a.get("type") == "VIDEO",
        "date": (a.get("localDateTime") or a.get("fileCreatedAt") or "")[:10],
        "name": a.get("originalFileName"),
        "duration": duration_seconds(a.get("duration")),
    } for _, i, me, a in merged if not a.get("isTrashed") and not a.get("isArchived", False)
        and a.get("ownerId") == me]  # alleen eigen foto's, geen gedeelde van partners
    cursor = next((m[0] for m in reversed(merged) if m[0]), None)
    log.info("Laden %s: vanaf %s pagina %d -> %d van Immich, %d getoond, volgende cursor %s, %s, %.1f s",
             "+".join(acct(i)["name"] for i in ids), taken_before or "begin", page, len(merged), len(items),
             cursor, "meer" if more else "einde", time.time() - started)
    return {"items": items, "cursor": cursor, "hasMore": more}


@app.get("/api/thumb/{account}/{asset_id}")
def thumb(account: int, asset_id: str, request: Request):
    return proxy_media(acct(account)["key"], f"/assets/{asset_id}/thumbnail?size=thumbnail", request)


@app.get("/api/preview/{account}/{asset_id}")
def preview(account: int, asset_id: str, request: Request):
    return proxy_media(acct(account)["key"], f"/assets/{asset_id}/thumbnail?size=preview", request)


@app.get("/api/video/{account}/{asset_id}")
def video(account: int, asset_id: str, request: Request):
    return proxy_media(acct(account)["key"], f"/assets/{asset_id}/video/playback", request)


class Action(BaseModel):
    account: int
    ids: list[str]


@app.post("/api/archive")
def archive(a: Action):
    account = acct(a.account)
    key = account["key"]
    done, failed, names = [], [], {}
    for asset_id in a.ids:
        try:
            names[asset_id] = copy_to_archive(key, asset_id)
            done.append(asset_id)
        except Exception as e:
            log.error("Archiveren mislukt voor %s: %s", asset_id, e)
            failed.append(asset_id)
    if done:
        trash(key, done, FORCE_DELETE, names, account["name"])  # pas weg na geslaagde kopie
        if ADMIN_KEY and LIBRARY_ID and not DRY_RUN:
            try:
                api(ADMIN_KEY, "POST", f"/libraries/{LIBRARY_ID}/scan")
            except requests.RequestException as e:
                log.warning("Scan starten mislukt: %s", e)
    return {"done": done, "failed": failed}


@app.post("/api/delete")
def delete(a: Action):
    account = acct(a.account)
    trash(account["key"], a.ids, False, asset_names(account["key"], a.ids), account["name"])  # altijd prullenbak
    return {"done": a.ids, "failed": []}


@app.get("/api/config")
def config():
    return {"dryRun": DRY_RUN, "login": bool(APP_PASSWORD)}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.json")
def manifest():
    return {"name": "Foto's sorteren", "short_name": "Sorteren", "start_url": "/", "scope": "/",
            "display": "standalone", "background_color": "#111111", "theme_color": "#111111",
            "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                      {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"}]}


@app.get("/icon-{size}.png")
def icon(size: int):
    path = STATIC / f"icon-{size}.png"
    if size not in (180, 192, 512) or not path.exists():
        raise HTTPException(404)
    return FileResponse(path)


if __name__ == "__main__":
    import uvicorn
    if not APP_PASSWORD and not ALLOWED_NETWORKS:
        log.warning("Geen APP_PASSWORD of ALLOWED_NETWORKS ingesteld: iedereen in het netwerk heeft toegang")
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=ACCESS_LOG)
