import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from config import HEARTBEAT_RETENTION_DAYS, SITE_CONTACT_EMAIL, SITE_HOSTS
from sqlalchemy import inspect, text

from db import SessionLocal, engine
from models import Base, Heartbeat, now
import admin
import device_api
from services import sync_cert_wanted, sync_wg_peers
from web_common import LoginRequired, render, templates

log = logging.getLogger("control-plane")


def prune_heartbeats():
    db = SessionLocal()
    try:
        cutoff = now() - timedelta(days=HEARTBEAT_RETENTION_DAYS)
        deleted = db.query(Heartbeat).filter(Heartbeat.ts < cutoff).delete()
        db.commit()
        if deleted:
            log.info("pruned %d old heartbeats", deleted)
    finally:
        db.close()


async def wireguard_loop():
    """Keep the server's WireGuard peers in step with who has internet access (licences expire,
    switches are turned off) without waiting for that device to call in."""
    while True:
        try:
            await asyncio.to_thread(sync_peers_once)
        except Exception:
            log.exception("wireguard peer sync failed")
        await asyncio.sleep(30)


def sync_peers_once():
    db = SessionLocal()
    try:
        sync_wg_peers(db)
    finally:
        db.close()


async def maintenance_loop():
    while True:
        try:
            await asyncio.to_thread(prune_heartbeats)
        except Exception:
            log.exception("maintenance failed")
        await asyncio.sleep(3600)


def migrate():
    """Columns added after the first deploy (create_all only creates missing tables)."""
    cols = {c["name"] for c in inspect(engine).get_columns("devices")}
    with engine.begin() as conn:
        if "site_id" not in cols:
            conn.execute(text("ALTER TABLE devices ADD COLUMN site_id VARCHAR(40)"))
            conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_devices_site_id ON devices (site_id)"))
        if "dns_ip" not in cols:
            conn.execute(text("ALTER TABLE devices ADD COLUMN dns_ip VARCHAR(45)"))
        if "internet_enabled" not in cols:
            conn.execute(text("ALTER TABLE devices ADD COLUMN internet_enabled BOOLEAN DEFAULT FALSE"))
        for name, sqltype in (("tunnel_id", "VARCHAR(64)"), ("tunnel_token_encrypted", "TEXT"),
                              ("public_dns", "VARCHAR(255)"), ("wg_public_key", "VARCHAR(64)"),
                              ("release_pin_id", "INTEGER"), ("update_state", "VARCHAR(24)"),
                              ("update_version", "VARCHAR(64)"), ("update_detail", "VARCHAR(300)"),
                              ("update_at", "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME")):
            if name not in cols:
                conn.execute(text(f"ALTER TABLE devices ADD COLUMN {name} {sqltype}"))
        hb_cols = {c["name"] for c in inspect(engine).get_columns("heartbeats")}
        for name, sqltype in (("load_pct", "FLOAT"), ("meetings_active", "INTEGER"), ("participants", "INTEGER"),
                              ("participants_poor", "INTEGER"), ("participants_relay", "INTEGER"),
                              ("loss_avg_pct", "FLOAT"), ("loss_max_pct", "FLOAT"), ("rtt_avg_ms", "INTEGER"),
                              ("livekit_ok", "BOOLEAN"), ("throttled", "VARCHAR(128)")):
            if name not in hb_cols:
                conn.execute(text(f"ALTER TABLE heartbeats ADD COLUMN {name} {sqltype}"))


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    migrate()
    db = SessionLocal()
    try:
        sync_cert_wanted(db)
    finally:
        db.close()
    task = asyncio.create_task(maintenance_loop())
    wg_task = asyncio.create_task(wireguard_loop())
    yield
    task.cancel()
    wg_task.cancel()


app = FastAPI(title="Vipcon Control Plane", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=os.path.join(os.path.dirname(__file__), "static")), name="static")
app.include_router(device_api.router)
app.include_router(admin.router)

SITE_PATHS = ("/api/", "/static/")


def site_page(request, name, status_code=200):
    return templates.TemplateResponse(request, f"site/{name}", {"contact_email": SITE_CONTACT_EMAIL},
                                      status_code=status_code)


@app.middleware("http")
async def split_hosts(request: Request, call_next):
    """The product site and the superadmin console share this app but never each other's pages."""
    host = (request.headers.get("host") or "").split(":")[0].lower()
    path = request.url.path
    if host in SITE_HOSTS:
        if path.startswith(SITE_PATHS) or path == "/healthz":
            return await call_next(request)
        if path == "/" and request.method in ("GET", "HEAD"):
            response = site_page(request, "landing.html")
            response.headers["Cache-Control"] = "public, max-age=300"
            return response
        if path == "/robots.txt":
            return PlainTextResponse("User-agent: *\nAllow: /\nDisallow: /api/\n")
        return site_page(request, "not_found.html", 404)
    if path == "/robots.txt":  # the console is never indexed
        return PlainTextResponse("User-agent: *\nDisallow: /\n")
    return await call_next(request)


CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    if "content-security-policy" not in response.headers:  # the Docs page brings its own, stricter for scripts
        response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    if not request.url.path.startswith("/static/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(LoginRequired)
async def login_required(request: Request, exc: LoginRequired):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return render(request, "error.html", status_code=exc.status_code, code=exc.status_code, detail=exc.detail)


@app.get("/healthz")
def healthz():
    return {"ok": True}
