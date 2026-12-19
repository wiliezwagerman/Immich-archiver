#!/usr/bin/env python3
"""
Immich Sorteer: één webapp om foto's van telefoonaccounts te archiveren
(naar de SMB-share) of te verwijderen, vanuit een fotoraster met meervoudige selectie.

De API-keys blijven op de server; de browser praat alleen met deze app.
"""
import base64
import hashlib
import logging
import os
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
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
PAGE_SIZE = 150

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("sorteer")
session = requests.Session()
app = FastAPI()
STATIC = Path(__file__).parent / "static"


# ---------- Immich helpers ----------

def acct(i: int):
    if not 0 <= i < len(ACCOUNTS):
        raise HTTPException(404, "onbekend account")
    return ACCOUNTS[i]


def api(key, method, path, **kw):
    headers = kw.pop("headers", {})
    headers["x-api-key"] = key
    headers.setdefault("Accept", "application/json")
    r = session.request(method, IMMICH_URL + path, headers=headers, timeout=120, **kw)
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
    if checksum and sha1_b64(tmp) != checksum:
        tmp.unlink(missing_ok=True)
        raise ValueError("checksum klopt niet")
    os.replace(tmp, dest)


def copy_to_archive(key, asset_id):
    asset = api(key, "GET", f"/assets/{asset_id}").json()
    folder = ARCHIVE_ROOT / year_of(asset) / SUBFOLDER
    name = asset["originalFileName"]
    if DRY_RUN:
        log.info("[DRY RUN] %s -> %s", name, folder)
        return
    folder.mkdir(parents=True, exist_ok=True)
    dest = target_path(folder, name, asset.get("checksum"))
    if dest:
        download(key, asset_id, dest, asset.get("checksum"))
        log.info("Gekopieerd: %s", dest)
    live_id = asset.get("livePhotoVideoId")
    if live_id:  # videodeel van een live photo ernaast zetten
        live = api(key, "GET", f"/assets/{live_id}").json()
        ext = os.path.splitext(live["originalFileName"])[1] or ".mov"
        live_dest = target_path(folder, os.path.splitext(name)[0] + ext, live.get("checksum"))
        if live_dest:
            download(key, live_id, live_dest, live.get("checksum"))


def trash(key, ids, force):
    if DRY_RUN:
        log.info("[DRY RUN] %d item(s) zouden verwijderd worden", len(ids))
        return
    api(key, "DELETE", "/assets", json={"ids": ids, "force": force})


def proxy_media(key, path, request: Request):
    headers = {"Accept": "*/*"}
    if "range" in request.headers:
        headers["Range"] = request.headers["range"]
    r = api(key, "GET", path, stream=True, headers=headers)
    out = {k: v for k, v in r.headers.items()
           if k.lower() in ("content-type", "content-length", "content-range", "accept-ranges", "etag")}
    out["Cache-Control"] = "private, max-age=86400"
    return StreamingResponse(r.iter_content(256 * 1024), status_code=r.status_code, headers=out,
                             background=None)


# ---------- API voor de frontend ----------

@app.get("/api/accounts")
def accounts():
    return [{"id": i, "name": a["name"]} for i, a in enumerate(ACCOUNTS)]


@app.get("/api/assets")
def assets(account: int, page: int = 1):
    key = acct(account)["key"]
    body = {"page": page, "size": PAGE_SIZE, "order": "desc", "visibility": "timeline"}
    try:
        res = api(key, "POST", "/search/metadata", json=body).json()["assets"]
    except requests.HTTPError:
        body.pop("visibility")  # oudere Immich-versies kennen dit veld niet
        res = api(key, "POST", "/search/metadata", json=body).json()["assets"]
    items = [{
        "id": a["id"],
        "video": a.get("type") == "VIDEO",
        "date": (a.get("localDateTime") or a.get("fileCreatedAt") or "")[:10],
        "name": a.get("originalFileName"),
        "duration": a.get("duration"),
    } for a in res["items"] if not a.get("isTrashed") and not a.get("isArchived", False)]
    return {"items": items, "next": int(res["nextPage"]) if res.get("nextPage") else None}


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
    key = acct(a.account)["key"]
    done, failed = [], []
    for asset_id in a.ids:
        try:
            copy_to_archive(key, asset_id)
            done.append(asset_id)
        except Exception as e:
            log.error("Archiveren mislukt voor %s: %s", asset_id, e)
            failed.append(asset_id)
    if done:
        trash(key, done, FORCE_DELETE)  # pas weg na geslaagde kopie
        if ADMIN_KEY and LIBRARY_ID and not DRY_RUN:
            try:
                api(ADMIN_KEY, "POST", f"/libraries/{LIBRARY_ID}/scan")
            except Exception as e:
                log.warning("Scan starten mislukt: %s", e)
    return {"done": done, "failed": failed}


@app.post("/api/delete")
def delete(a: Action):
    key = acct(a.account)["key"]
    trash(key, a.ids, False)  # altijd eerst naar de prullenbak
    return {"done": a.ids, "failed": []}


@app.get("/api/config")
def config():
    return {"dryRun": DRY_RUN}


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
