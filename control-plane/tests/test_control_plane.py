"""End-to-end tests for the control plane, including the device agent's signing.

    cd control-plane && pip install -r app/requirements.txt pytest httpx requests && pytest -q tests
"""

import importlib.util
import json
import socket
import struct
import os
import re
import sys
import tempfile
import time
from datetime import date, timedelta
from html import unescape
from urllib.parse import unquote

import jwt
import pyotp
import pytest

TMP = tempfile.mkdtemp()
os.environ.update(
    SECRET_KEY="test-secret-key-0123456789abcdef0123456789",
    # Set TEST_DATABASE_URL to run against an empty, throwaway Postgres database.
    DATABASE_URL=os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{TMP}/cp.db",
    LICENSE_KEY_PATH=f"{TMP}/license.pem",
    COOKIE_SECURE="0",
    ROOT_DOMAIN="example.test",
    CONTROL_PLANE_URL="http://testserver",
    TLS_DIR=f"{TMP}/tls",
    CERTS_WANTED=f"{TMP}/certs/wanted.txt",
    CF_API_TOKEN="test-token",
    CF_ZONE_ID="test-zone",
)
HERE = os.path.dirname(__file__)
sys.path.insert(0, os.path.join(HERE, "..", "app"))

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402
from db import SessionLocal  # noqa: E402
from models import Base, SuperAdmin  # noqa: E402
from db import engine  # noqa: E402
from security import LICENSE_PUBLIC_PEM, hash_password, new_totp_secret, sha256_hex  # noqa: E402

EMAIL = "root@example.test"
PASSWORD = "correct horse battery"


@pytest.fixture(scope="module")
def totp_secret():
    Base.metadata.create_all(engine)
    secret = new_totp_secret()
    db = SessionLocal()
    db.add(SuperAdmin(email=EMAIL, password_hash=hash_password(PASSWORD), totp_secret=secret))
    db.commit()
    db.close()
    return secret


@pytest.fixture(scope="module")
def client():
    with TestClient(main.app) as c:
        yield c


def csrf_of(html):
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@pytest.fixture(scope="module")
def admin(client, totp_secret):
    code = pyotp.TOTP(totp_secret).now()
    r = client.post("/login", data={"email": EMAIL, "password": PASSWORD, "totp": code}, follow_redirects=False)
    assert r.status_code == 303, r.text
    page = client.get("/")
    assert page.status_code == 200
    return csrf_of(page.text)


def load_agent(device_id, secret):
    os.environ["DEVICE_ID"] = device_id
    os.environ["DEVICE_SECRET"] = secret
    os.environ["LICENSE_FILE"] = f"{TMP}/license.jwt"
    spec = importlib.util.spec_from_file_location(
        "agent_main", os.path.join(HERE, "..", "..", "device", "agent", "main.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def signed(client, agent, path, payload):
    body = json.dumps(payload).encode()
    headers = agent.sign("POST", path, body)
    headers["Content-Type"] = "application/json"
    return client.post(path, content=body, headers=headers)


def signed_get(client, agent, path):
    return client.get(path, headers=agent.sign("GET", path, b""))


def test_requires_login(client):
    r = client.get("/devices", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_rejects_bad_totp(client, totp_secret):
    r = client.post("/login", data={"email": EMAIL, "password": PASSWORD, "totp": "000000"})
    assert r.status_code == 401


def test_csrf_required(client, admin):
    r = client.post("/plans", data={"name": "x", "connectivity_mode": "standard"})
    assert r.status_code == 403


def test_full_device_lifecycle(client, admin):
    r = client.post(
        "/plans",
        data={"csrf": admin, "name": "Standard", "connectivity_mode": "standard", "price_monthly": "1,500",
              "max_participants": "10", "max_users": "20", "max_concurrent_meetings": "5", "active": "on"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    r = client.post("/clients", data={"csrf": admin, "name": "PT Contoh"}, follow_redirects=False)
    assert r.status_code == 303
    client_id = int(r.headers["location"].rsplit("/", 1)[1])

    r = client.post("/devices", data={"csrf": admin, "label": "Boardroom", "client_id": str(client_id), "plan_id": "1"})
    assert r.status_code == 200
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    device_id, secret, claim_code = payload["device_id"], payload["device_secret"], payload["claim_code"]
    assert payload["license_public_key"] == LICENSE_PUBLIC_PEM
    auto_name = device_id.replace("_", "-") + ".lan.example.test"  # no '_' in host names
    assert f"https://{auto_name}/claim?c={claim_code}" in unescape(r.text)

    agent = load_agent(device_id, secret)

    # No contract yet: license is issued but not active.
    r = signed(client, agent, "/api/v1/license", {})
    assert r.status_code == 200 and r.json()["status"] == "no_contract"

    today = date.today()
    r = client.post(
        "/contracts",
        data={"csrf": admin, "client_id": str(client_id), "device_id": "1", "plan_id": "1",
              "start_date": str(today - timedelta(days=1)), "end_date": str(today + timedelta(days=365)),
              "price_agreed": "15000000", "status": "active"},
        follow_redirects=False,
    )
    assert r.status_code == 303

    # Heartbeat through the real agent code path.
    r = signed(client, agent, "/api/v1/heartbeat", {"app_version": "0.2.0", "cpu_temp": 51.5, "disk_pct": 20,
                                                      "room": "should-be-ignored"})
    assert r.status_code == 200 and r.json()["license_status"] == "active"

    # License is EdDSA-signed and verifiable with the public key from device.json.
    r = signed(client, agent, "/api/v1/license", {})
    claims = jwt.decode(r.json()["license_token"], LICENSE_PUBLIC_PEM, algorithms=["EdDSA"])
    assert claims["sub"] == device_id and claims["status"] == "active"
    assert claims["limits"]["max_participants"] == 10

    page = client.get(f"/devices/{device_id}")
    assert "0.2.0" in page.text and "°C" in page.text

    # Claim is one-time.
    r = client.post("/api/v1/claim/verify", json={"device_id": device_id, "claim_code": "wrong"})
    assert r.status_code == 401
    r = client.post("/api/v1/claim/verify", json={"device_id": device_id, "claim_code": claim_code})
    assert r.status_code == 200
    r = client.post("/api/v1/claim/verify", json={"device_id": device_id, "claim_code": claim_code})
    assert r.status_code == 401

    # Suspend -> license says suspended; reactivate -> active again.
    client.post(f"/devices/{device_id}/status", data={"csrf": admin, "action": "suspend"})
    assert signed(client, agent, "/api/v1/license", {}).json()["status"] == "suspended"
    client.post(f"/devices/{device_id}/status", data={"csrf": admin, "action": "reactivate"})
    assert signed(client, agent, "/api/v1/license", {}).json()["status"] == "active"

    # Regenerate QR invalidates nothing already used but issues a fresh one-time code.
    r = client.post(f"/devices/{device_id}/regenerate-claim", data={"csrf": admin})
    new_code = re.search(r"claim\?c=([A-Za-z0-9_-]+)", r.text).group(1)
    assert new_code != claim_code
    assert client.post("/api/v1/claim/verify", json={"device_id": device_id, "claim_code": new_code}).status_code == 200

    # Revoke needs the typed confirmation, then blocks the device entirely.
    client.post(f"/devices/{device_id}/status", data={"csrf": admin, "action": "revoke", "confirm_id": "nope"})
    assert signed(client, agent, "/api/v1/heartbeat", {}).status_code == 200
    client.post(f"/devices/{device_id}/status", data={"csrf": admin, "action": "revoke", "confirm_id": device_id})
    assert signed(client, agent, "/api/v1/heartbeat", {}).status_code == 403

    audit = client.get("/audit").text
    for action in ("device.created", "contract.created", "device.claimed", "device.suspend", "device.revoke"):
        assert action in audit


def test_bad_and_stale_signatures(client, admin):
    r = client.post("/devices", data={"csrf": admin})
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    agent = load_agent(payload["device_id"], "not-the-secret")
    assert signed(client, agent, "/api/v1/heartbeat", {}).status_code == 401

    agent = load_agent(payload["device_id"], payload["device_secret"])
    body = b"{}"
    headers = agent.sign("POST", "/api/v1/heartbeat", body)
    # Signature over a different body must fail (tampering).
    assert client.post("/api/v1/heartbeat", content=b'{"x":1}', headers=headers).status_code == 401
    # Replay of an old request must fail.
    real_time = time.time
    try:
        agent.time.time = lambda: real_time() - 3600
        old = agent.sign("POST", "/api/v1/heartbeat", body)
    finally:
        agent.time.time = real_time
    assert client.post("/api/v1/heartbeat", content=body, headers=old).status_code == 401


def test_every_form_carries_the_csrf_token(client, admin):
    pages = ["/", "/account", "/plans/new", "/clients/new", "/devices/new", "/contracts/new", "/devices/dev_missing",
             "/branding"]
    pages += [f"/clients/{c}" for c in set(re.findall(r'href="/clients/(\d+)"', client.get("/clients").text))]
    pages += [f"/devices/{d}" for d in set(re.findall(r'href="/devices/(dev_[0-9a-f]+)"', client.get("/devices").text))]
    for path in pages:
        html = client.get(path).text
        forms = html.count("<form")
        tokens = re.findall(r'name="csrf" value="([^"]*)"', html)
        assert len(tokens) == forms, path
        assert all(t == admin for t in tokens), path


def test_security_headers(client):
    r = client.get("/login")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def png_bytes(color, size=(800, 200)):
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_branding_logo_reaches_the_device(client, admin, tmp_path):
    import hashlib

    up = lambda files, **data: client.post(  # noqa: E731
        "/branding/logo", data={"csrf": admin, "action": "upload", **data}, files=files, follow_redirects=False
    )
    # Not an image -> rejected, nothing stored.
    assert up({"logo": ("x.png", b"<svg onload=alert(1)>", "image/png")}).status_code == 303
    assert "No logo yet" in client.get("/branding").text
    # CSRF still enforced on multipart.
    r = client.post("/branding/logo", data={"action": "upload"}, files={"logo": ("a.png", png_bytes("red"), "image/png")})
    assert r.status_code == 403

    assert up({"logo": ("global.png", png_bytes((255, 0, 0, 255)), "image/png")}).status_code == 303
    page = client.get("/branding").text
    src = re.search(r'src="(/branding/logo/\d+\.png)', page).group(1)
    img = client.get(src)
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    global_sha = hashlib.sha256(img.content).hexdigest()

    r = client.post("/clients", data={"csrf": admin, "name": "PT Logo"}, follow_redirects=False)
    client_id = int(r.headers["location"].rsplit("/", 1)[1])
    r = client.post("/devices", data={"csrf": admin, "client_id": str(client_id)})
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    agent = load_agent(payload["device_id"], payload["device_secret"])
    agent.KIOSK_DIR = str(tmp_path)
    agent.get = lambda path: client.get(path, headers=agent.sign("GET", path, b""))

    hb = signed(client, agent, "/api/v1/heartbeat", {}).json()
    assert hb["logo_sha256"] == global_sha and hb["client_name"] == "PT Logo" and hb["claimed"] is False
    assert hb["tagline"] is None

    # Tagline: global default, client override, empty override falls back to the default.
    tag = lambda text, **data: client.post(  # noqa: E731
        "/branding/tagline", data={"csrf": admin, "tagline": text, **data}, follow_redirects=False)
    assert tag("  Secure   Video Conferencing ").status_code == 303
    assert signed(client, agent, "/api/v1/heartbeat", {}).json()["tagline"] == "Secure Video Conferencing"
    tag("Private Meetings", client_id=str(client_id))
    assert signed(client, agent, "/api/v1/heartbeat", {}).json()["tagline"] == "Private Meetings"
    tag("", client_id=str(client_id))
    hb = signed(client, agent, "/api/v1/heartbeat", {}).json()
    assert hb["tagline"] == "Secure Video Conferencing"
    assert client.post("/branding/tagline", data={"tagline": "x"}).status_code == 403  # CSRF
    agent.update_kiosk(hb)
    assert hashlib.sha256((tmp_path / "logo.png").read_bytes()).hexdigest() == global_sha
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["client_name"] == "PT Logo" and state["claimed"] is False
    assert state["tagline"] == "Secure Video Conferencing"

    # A client logo overrides the default, and is resized for the 480 px panel.
    assert up({"logo": ("c.png", png_bytes((0, 0, 255, 255), (2000, 1000)), "image/png")},
              client_id=str(client_id)).status_code == 303
    hb = signed(client, agent, "/api/v1/heartbeat", {}).json()
    assert hb["logo_sha256"] != global_sha
    agent.update_kiosk(hb)
    from PIL import Image

    with Image.open(tmp_path / "logo.png") as im:
        assert max(im.size) <= 480 and im.getpixel((0, 0))[:3] == (0, 0, 255)

    # Logo endpoint is for signed devices only.
    assert client.get("/api/v1/branding/logo").status_code == 401

    # Removing both logos removes the file on the device.
    client.post("/branding/logo", data={"csrf": admin, "action": "delete", "client_id": str(client_id)})
    client.post("/branding/logo", data={"csrf": admin, "action": "delete"})
    hb = signed(client, agent, "/api/v1/heartbeat", {}).json()
    assert hb["logo_sha256"] is None
    agent.update_kiosk(hb)
    assert not (tmp_path / "logo.png").exists()
    audit = client.get("/audit").text
    assert "branding.logo_set" in audit and "branding.logo_removed" in audit and "branding.tagline_set" in audit


def self_signed(name):
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now_ = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(1).not_valid_before(now_).not_valid_after(now_ + timedelta(days=90)).sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


def test_site_id_dns_and_certificate(client, admin, monkeypatch):
    import cloudflare

    calls = []
    monkeypatch.setattr(cloudflare, "upsert_a", lambda name, ip: calls.append(("upsert", name, ip)) or True)
    monkeypatch.setattr(cloudflare, "delete_a", lambda name: calls.append(("delete", name)))

    r = client.post("/devices", data={"csrf": admin, "label": "Site test"})
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    dev = payload["device_id"]
    agent = load_agent(dev, payload["device_secret"])
    update = lambda **f: client.post(f"/devices/{dev}", data={"csrf": admin, "connectivity_mode": "standard", **f},  # noqa: E731
                                     follow_redirects=False)

    # Before any Site ID the device has its automatic name, and it's in the certificate list.
    auto = dev.replace("_", "-") + ".lan.example.test"
    hb = signed(client, agent, "/api/v1/heartbeat", {"lan_ip": "192.168.10.42"}).json()
    assert hb["site_fqdn"] == auto and hb["tls_sha256"] is None
    assert calls == [("upsert", auto, "192.168.10.42")]
    assert auto in open(os.environ["CERTS_WANTED"]).read()
    calls.clear()

    # Invalid and reserved names (including another device's automatic one) are refused.
    for bad in ("Ab", "-acme", "acme-", "a--b", "x" * 31, "www", "acme_1", "dev-0123abcd"):
        update(site_id=bad)
        assert signed(client, agent, "/api/v1/heartbeat", {}).json()["site_fqdn"] == auto, bad

    assert update(site_id="Acme-HQ").status_code == 303  # normalised to lowercase
    hb = signed(client, agent, "/api/v1/heartbeat", {"lan_ip": "192.168.10.42"}).json()
    assert hb["site_fqdn"] == "acme-hq.lan.example.test" and hb["tls_sha256"] is None
    # The automatic name's record goes, the Site ID's record takes over.
    assert calls == [("delete", auto), ("upsert", "acme-hq.lan.example.test", "192.168.10.42")]
    wanted = open(os.environ["CERTS_WANTED"]).read()
    assert "acme-hq.lan.example.test" in wanted and auto not in wanted
    calls.clear()

    # Same IP again: no DNS call. A public IP is never published.
    signed(client, agent, "/api/v1/heartbeat", {"lan_ip": "192.168.10.42"})
    signed(client, agent, "/api/v1/heartbeat", {"lan_ip": "8.8.8.8"})
    assert calls == []

    # Another device cannot take the same name.
    r2 = client.post("/devices", data={"csrf": admin})
    other = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r2.text, re.S).group(1)))
    client.post(f"/devices/{other['device_id']}", data={"csrf": admin, "connectivity_mode": "standard",
                                                        "site_id": "acme-hq"})
    other_agent = load_agent(other["device_id"], other["device_secret"])
    assert signed(client, other_agent, "/api/v1/heartbeat", {}).json()["site_fqdn"] == \
        other["device_id"].replace("_", "-") + ".lan.example.test"
    agent = load_agent(dev, payload["device_secret"])  # load_agent re-reads env; switch back

    # No certificate yet -> 404; once the worker publishes one, the device gets it.
    assert signed_get(client, agent, "/api/v1/tls").status_code == 404
    chain, key = self_signed("acme-hq.lan.example.test")
    d = os.path.join(os.environ["TLS_DIR"], "acme-hq.lan.example.test")
    os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "fullchain.pem"), "w").write(chain)
    open(os.path.join(d, "privkey.pem"), "w").write(key)
    hb = signed(client, agent, "/api/v1/heartbeat", {"lan_ip": "192.168.10.42"}).json()
    assert hb["tls_sha256"]
    tls = signed_get(client, agent, "/api/v1/tls").json()
    assert tls["fqdn"] == "acme-hq.lan.example.test" and tls["privkey"] == key and tls["sha256"] == hb["tls_sha256"]
    assert "valid until" in client.get(f"/devices/{dev}").text

    # The agent installs it and adds the Caddy site block, then reloads Caddy once.
    etc = os.path.join(TMP, "etc-appliance")
    os.makedirs(etc, exist_ok=True)
    agent.TLS_DIR, agent.SITE_FILE = os.path.join(etc, "tls"), os.path.join(etc, "site_fqdn")
    agent.CADDY_SITE = os.path.join(etc, "caddy-site.caddy")
    agent.get = lambda path: signed_get(client, agent, path)
    reloads = []
    agent.reload_caddy = lambda: reloads.append(1) or True
    agent.update_site(hb)
    assert open(agent.SITE_FILE).read() == "acme-hq.lan.example.test"
    assert open(os.path.join(agent.TLS_DIR, "privkey.pem")).read() == key
    assert oct(os.stat(os.path.join(agent.TLS_DIR, "privkey.pem")).st_mode & 0o777) == "0o600"
    assert "acme-hq.lan.example.test {" in open(agent.CADDY_SITE).read() and reloads == [1]
    agent.update_site(hb)  # nothing changed: no second reload
    assert reloads == [1]
    # The real reload forces Caddy to re-read certificate files even if its config is unchanged.
    sent = {}

    class Resp:
        status_code, text = 200, ""

    real_reload = load_agent(dev, payload["device_secret"]).reload_caddy
    real_reload.__globals__["CADDYFILE"] = os.path.join(etc, "Caddyfile")
    open(os.path.join(etc, "Caddyfile"), "w").write("example")
    real_reload.__globals__["requests"].post, saved = (lambda url, **kw: sent.update(url=url, **kw) or Resp()), \
        real_reload.__globals__["requests"].post
    try:
        assert real_reload() and sent["headers"]["Cache-Control"] == "must-revalidate"
        assert sent["url"].endswith("/load") and sent["data"] == b"example"
    finally:
        real_reload.__globals__["requests"].post = saved

    # Renaming removes the old DNS record and the old name from the certificate list.
    update(site_id="acme")
    assert ("delete", "acme-hq.lan.example.test") in calls
    wanted = open(os.environ["CERTS_WANTED"]).read()
    assert "acme.lan.example.test" in wanted and "acme-hq" not in wanted
    hb = signed(client, agent, "/api/v1/heartbeat", {"lan_ip": "192.168.10.42"}).json()
    assert hb["site_fqdn"] == "acme.lan.example.test" and hb["tls_sha256"] is None
    agent.update_site(hb)  # no certificate for the new name yet: stop serving the old block
    # ...and links fall back to the LAN IP until the new name has its certificate.
    assert not os.path.exists(agent.CADDY_SITE) and open(agent.SITE_FILE).read() == ""
    # Revoked devices drop off the list.
    client.post(f"/devices/{dev}/status", data={"csrf": admin, "action": "revoke", "confirm_id": dev})
    assert "acme.lan.example.test" not in open(os.environ["CERTS_WANTED"]).read()


def test_internet_access_tunnel(client, admin, monkeypatch):
    import cloudflare
    from models import Client, Device, Plan

    calls = []
    monkeypatch.setattr(cloudflare, "upsert_a", lambda name, ip: True)
    monkeypatch.setattr(cloudflare, "ensure_tunnel",
                        lambda name: calls.append(("ensure", name)) or ("tun-1", "tunnel-token-1"))
    monkeypatch.setattr(cloudflare, "route_tunnel",
                        lambda tid, host, service: calls.append(("route", tid, host, service)) or True)
    monkeypatch.setattr(cloudflare, "delete_name", lambda name: calls.append(("delete_name", name)))
    monkeypatch.setattr(cloudflare, "delete_tunnel", lambda tid: calls.append(("delete_tunnel", tid)))
    monkeypatch.setattr(cloudflare, "foreign_records", lambda name: [])

    plan_form = {"csrf": admin, "name": "Internet", "connectivity_mode": "standard", "max_participants": "10",
                 "max_users": "20", "max_concurrent_meetings": "5", "active": "on", "internet_access": "on"}
    assert client.post("/plans", data=plan_form, follow_redirects=False).status_code == 303
    client.post("/clients", data={"csrf": admin, "name": "Remote Co"}, follow_redirects=False)
    db = SessionLocal()
    plan_id = db.query(Plan).filter_by(name="Internet").one().id
    client_id = db.query(Client).filter_by(name="Remote Co").one().id
    db.close()
    r = client.post("/devices", data={"csrf": admin, "label": "Remote", "client_id": str(client_id),
                                      "plan_id": str(plan_id)})
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    dev = payload["device_id"]
    agent = load_agent(dev, payload["device_secret"])
    client.post(f"/devices/{dev}", data={"csrf": admin, "connectivity_mode": "standard", "site_id": "remote1",
                                         "client_id": str(client_id), "plan_id": str(plan_id)})
    hb = lambda: signed(client, agent, "/api/v1/heartbeat", {"lan_ip": "192.168.5.5"}).json()  # noqa: E731

    # Off by default; switching it on without an active contract does nothing yet.
    assert hb()["public_fqdn"] is None and calls == []
    r = client.post(f"/devices/{dev}/internet", data={"csrf": admin, "enabled": "on"}, follow_redirects=False)
    assert r.status_code == 303 and calls == []
    assert "needs an active contract" in client.get(f"/devices/{dev}").text
    assert signed_get(client, agent, "/api/v1/tunnel").status_code == 404

    db = SessionLocal()
    device_pk = db.query(Device).filter_by(device_id=dev).one().id
    db.close()
    today = date.today()
    client.post("/contracts", data={"csrf": admin, "client_id": str(client_id), "device_id": str(device_pk),
                                    "plan_id": str(plan_id), "start_date": str(today - timedelta(days=1)),
                                    "end_date": str(today + timedelta(days=30)), "status": "active"},
                follow_redirects=False)

    # Active contract on a plan with internet access: the next heartbeat sets the tunnel up once.
    info = hb()
    assert info["public_fqdn"] == "remote1.example.test"
    assert info["tunnel_sha256"] == sha256_hex("tunnel-token-1")
    assert calls == [("ensure", f"vipcon-{dev}"), ("route", "tun-1", "remote1.example.test", "http://127.0.0.1:8081")]
    calls.clear()
    assert hb()["public_fqdn"] == "remote1.example.test" and calls == []  # nothing changed: no API calls
    t = signed_get(client, agent, "/api/v1/tunnel").json()
    assert t == {"public_fqdn": "remote1.example.test", "token": "tunnel-token-1"}
    db = SessionLocal()
    assert "tunnel-token-1" not in (db.query(Device).filter_by(device_id=dev).one().tunnel_token_encrypted or "")
    db.close()
    assert "https://remote1.example.test" in client.get(f"/devices/{dev}").text

    # The agent fetches the token, starts cloudflared and publishes the name once it's connected.
    etc = os.path.join(TMP, "etc-tunnel")
    os.makedirs(etc, exist_ok=True)
    agent.TUNNEL_TOKEN_FILE, agent.PUBLIC_FILE = os.path.join(etc, "tunnel_token"), os.path.join(etc, "public_fqdn")
    agent.get = lambda path: signed_get(client, agent, path)

    class FakeTunnel:
        def __init__(self):
            self.started, self.connected, self.up, self.ok = [], False, False, None

        def start(self, token):
            self.started.append(token)
            self.up = True

        def stop(self):
            self.up = False

        def running(self):
            return self.up

        def ready(self):
            return self.connected

    fake = agent.tunnel = FakeTunnel()
    agent.update_tunnel(info)
    assert fake.started == ["tunnel-token-1"] and agent.read_text(agent.PUBLIC_FILE) == ""  # not connected yet
    assert oct(os.stat(agent.TUNNEL_TOKEN_FILE).st_mode & 0o777) == "0o600"
    fake.connected = True
    agent.update_tunnel(info)
    assert fake.started == ["tunnel-token-1"] and agent.read_text(agent.PUBLIC_FILE) == "remote1.example.test"
    assert fake.ok is True
    fake.up = False  # cloudflared died: restarted with the stored token
    agent.update_tunnel(info)
    assert fake.started == ["tunnel-token-1"] * 2
    agent.update_tunnel(dict(info, tunnel_sha256="0" * 64))  # token mismatch: ignored
    assert fake.started == ["tunnel-token-1"] * 2

    # No answer from the control plane: the public name stays only while cloudflared is connected,
    # so when the site loses its internet, links and the room QR fall back to the office network.
    def offline(path, payload):
        raise agent.requests.ConnectionError("no route to host")

    real_post, agent.post = agent.post, offline
    try:
        agent.update_tunnel(info)
        assert agent.read_text(agent.PUBLIC_FILE) == "remote1.example.test"
        agent.heartbeat()  # still connected (the control plane alone is down): keep the public link
        assert agent.read_text(agent.PUBLIC_FILE) == "remote1.example.test" and fake.ok is True
        fake.connected = False
        agent.heartbeat()  # internet gone
        assert agent.read_text(agent.PUBLIC_FILE) == "" and fake.ok is False
        fake.connected = True
        agent.heartbeat()  # back
        assert agent.read_text(agent.PUBLIC_FILE) == "remote1.example.test"
        agent.post = lambda path, payload: type("R", (), {"status_code": 502, "text": ""})()
        fake.connected = False
        agent.heartbeat()  # an error page from a proxy counts as no answer too
        assert agent.read_text(agent.PUBLIC_FILE) == ""
    finally:
        agent.post = real_post
    fake.connected = True
    agent.update_tunnel(info)
    assert agent.read_text(agent.PUBLIC_FILE) == "remote1.example.test"

    # Media relay for guests outside the office: once TURN is set up, the heartbeat carries its hash,
    # the agent fetches it and puts it in livekit.yaml, restarting LiveKit only between meetings.
    import config

    assert info["turn_sha256"] is None and signed_get(client, agent, "/api/v1/turn").status_code == 404
    monkeypatch.setattr(config, "TURN_SECRET", "a1" * 16)
    info = hb()
    turn = signed_get(client, agent, "/api/v1/turn").json()
    assert turn["secret"] == "a1" * 16 and turn["ttl"] == 14400
    assert [(s["host"], s["port"], s["protocol"]) for s in turn["servers"]] == [
        ("turn.example.test", 3478, "udp"), ("turn.example.test", 3478, "tcp")]
    lk, restart = os.path.join(etc, "livekit.yaml"), os.path.join(etc, "livekit.restart")
    base = ("port: 7880\nrtc:\n  tcp_port: 7881\n  udp_port: 7882\n  use_external_ip: false\n"
            "  node_ip: 192.168.5.5\nroom:\n  empty_timeout: 300\n")
    with open(lk, "w") as f:
        f.write(base)
    with open(os.path.join(etc, "lan_ip"), "w") as f:
        f.write("192.168.5.5")
    agent.LIVEKIT_YAML, agent.LIVEKIT_RESTART, agent.LAN_IP_FILE = lk, restart, os.path.join(etc, "lan_ip")
    busy = [True]
    agent.livekit_busy = lambda: busy[0]
    agent.stun_public_ipv4 = lambda: "203.0.113.7"
    agent.update_media(info)
    assert open(lk).read() == base and not os.path.exists(restart)  # a meeting is running: wait
    busy[0] = False
    agent.update_media(info)
    text = open(lk).read()
    assert "node_ip: 203.0.113.7" in text and "advertise_internal_ip: true" in text and "empty_timeout: 300" in text
    assert text.count(f"secret: {'a1' * 16}") == 2 and "protocol: tcp" in text
    assert os.path.exists(restart) and oct(os.stat(lk).st_mode & 0o777) == "0o600"
    try:
        import yaml
    except ImportError:
        yaml = None
    if yaml:
        rtc = yaml.safe_load(text)["rtc"]
        assert rtc["node_ip"] == "203.0.113.7" and rtc["advertise_internal_ip"] is True
        assert [s["protocol"] for s in rtc["turn_servers"]] == ["udp", "tcp"] and rtc["udp_port"] == 7882
    os.remove(restart)
    agent.update_media(info)  # nothing changed: no restart
    assert not os.path.exists(restart) and open(lk).read() == text

    # Without an answer from the control plane livekit.yaml is left alone.
    real_post, agent.post = agent.post, offline
    try:
        agent.heartbeat()
    finally:
        agent.post = real_post
    assert open(lk).read() == text and not os.path.exists(restart)

    # WireGuard: once wg-sync has made the server key and an endpoint is set, the heartbeat carries
    # the tunnel settings; the device registers its own public key and becomes a peer.
    import base64 as b64
    import services

    wgdir = os.path.join(TMP, "wg")
    os.makedirs(wgdir, exist_ok=True)
    monkeypatch.setattr(config, "WG_DIR", wgdir)
    assert hb()["wireguard"] is None  # no endpoint configured
    monkeypatch.setattr(config, "WG_ENDPOINT", "203.0.113.9:51820")
    assert hb()["wireguard"] is None  # no server key yet
    server_pub = b64.b64encode(bytes(range(32))).decode()
    with open(os.path.join(wgdir, "server.pub"), "w") as f:
        f.write(server_pub + "\n")
    wg = hb()["wireguard"]
    db = SessionLocal()
    expected_ip = services.wg_address(db.query(Device).filter_by(device_id=dev).one())
    db.close()
    assert wg == {"address": expected_ip + "/32", "network": "10.88.0.0/16", "server_public_key": server_pub,
                  "endpoint": "203.0.113.9:51820", "keepalive": 25, "peer_public_key": ""}
    assert signed(client, agent, "/api/v1/wireguard", {"public_key": "not-a-key"}).status_code == 422
    assert signed(client, agent, "/api/v1/wireguard", {"public_key": server_pub[:-2] + "x="}).status_code == 422
    device_pub = b64.b64encode(bytes(range(100, 132))).decode()
    r = signed(client, agent, "/api/v1/wireguard", {"public_key": device_pub})
    assert r.status_code == 200 and r.json()["peer_public_key"] == device_pub
    assert hb()["wireguard"]["peer_public_key"] == device_pub
    with open(os.path.join(wgdir, "peers", "peers.json")) as f:
        peers = json.load(f)["peers"]
    assert peers == [{"device_id": dev, "public_key": device_pub, "allowed_ip": expected_ip + "/32"}]

    # Relay switched off: back to the installer's config.
    monkeypatch.setattr(config, "TURN_SECRET", None)
    info = hb()
    assert info["turn_sha256"] is None
    agent.update_media(info)
    assert open(lk).read() == base and os.path.exists(restart)
    os.remove(restart)
    agent.update_media(info)
    assert not os.path.exists(restart)
    # Without the relay there is no tunnel either, and the server drops the peer.
    assert info["wireguard"] is None
    db = SessionLocal()
    assert services.sync_wg_peers(db) == []
    db.close()
    with open(os.path.join(wgdir, "peers", "peers.json")) as f:
        assert json.load(f)["peers"] == []

    # A new Site ID moves the public name.
    client.post(f"/devices/{dev}", data={"csrf": admin, "connectivity_mode": "standard", "site_id": "remote2",
                                         "client_id": str(client_id), "plan_id": str(plan_id)})
    assert calls == [("route", "tun-1", "remote2.example.test", "http://127.0.0.1:8081"),
                     ("delete_name", "remote1.example.test")]
    calls.clear()
    assert hb()["public_fqdn"] == "remote2.example.test" and calls == []

    # A Site ID whose public name already has someone else's DNS record (a website, mail): nothing is
    # touched, the device keeps its current public name and the admin is told why.
    taken = {"taken1.example.test"}

    def route(tid, host, service):
        if host in taken:
            raise cloudflare.NameTaken(f"{host} is taken")
        calls.append(("route", tid, host, service))
        return True

    monkeypatch.setattr(cloudflare, "route_tunnel", route)
    monkeypatch.setattr(cloudflare, "foreign_records", lambda name: [{"id": "site"}] if name in taken else [])
    form = {"csrf": admin, "connectivity_mode": "standard", "client_id": str(client_id), "plan_id": str(plan_id)}
    r = client.post(f"/devices/{dev}", data=dict(form, site_id="taken1"))
    assert calls == [] and "https://taken1.example.test is already used by another DNS record" in r.text
    assert "still on" in r.text and "https://remote2.example.test" in r.text
    assert hb()["public_fqdn"] == "remote2.example.test" and calls == []
    client.post(f"/devices/{dev}", data=dict(form, site_id="remote2"))
    assert calls == [] and hb()["public_fqdn"] == "remote2.example.test"

    # Switching it off removes the name and the tunnel; the agent stops cloudflared.
    client.post(f"/devices/{dev}/internet", data={"csrf": admin}, follow_redirects=False)
    assert calls == [("delete_name", "remote2.example.test"), ("delete_tunnel", "tun-1")]
    info = hb()
    assert info["public_fqdn"] is None and info["tunnel_sha256"] is None
    assert signed_get(client, agent, "/api/v1/tunnel").status_code == 404
    agent.update_tunnel(info)
    assert not fake.up and fake.ok is None and agent.read_text(agent.PUBLIC_FILE) == ""
    assert not os.path.exists(agent.TUNNEL_TOKEN_FILE)

    # On again, then suspending the device takes it down too.
    calls.clear()
    client.post(f"/devices/{dev}/internet", data={"csrf": admin, "enabled": "on"}, follow_redirects=False)
    assert ("route", "tun-1", "remote2.example.test", "http://127.0.0.1:8081") in calls
    calls.clear()
    client.post(f"/devices/{dev}/status", data={"csrf": admin, "action": "suspend"}, follow_redirects=False)
    assert calls == [("delete_name", "remote2.example.test"), ("delete_tunnel", "tun-1")]

    # "console" is reserved: it's the product's own host.
    client.post(f"/devices/{dev}", data={"csrf": admin, "connectivity_mode": "standard", "site_id": "console"})
    db = SessionLocal()
    assert db.query(Device).filter_by(device_id=dev).one().site_id == "remote2"
    db.close()


def test_agent_stun_and_turn_validation():
    agent = load_agent("dev_x", "secret")
    tid = bytes(range(12))
    ip = struct.unpack("!I", socket.inet_aton("198.51.100.20"))[0] ^ 0x2112A442
    attr = struct.pack("!HHBBHI", 0x0020, 8, 0, 1, 40000 ^ 0x2112, ip)
    response = struct.pack("!HHI", 0x0101, len(attr), 0x2112A442) + tid + attr
    assert agent.parse_stun_response(response, tid) == "198.51.100.20"
    assert agent.parse_stun_response(response, bytes(12)) == ""  # not our request
    assert agent.parse_stun_response(response[:10], tid) == ""

    good = {"servers": [{"host": "turn.example.test", "port": 3478, "protocol": "udp"}], "secret": "a1" * 16, "ttl": 600}
    assert agent.valid_turn(good)
    assert not agent.valid_turn(dict(good, secret="a1" * 16 + "\n  use_external_ip: true"))
    assert not agent.valid_turn(dict(good, servers=[{"host": "x\n", "port": 3478, "protocol": "udp"}]))
    assert not agent.valid_turn(dict(good, servers=[{"host": "turn.example.test", "port": 3478, "protocol": "http"}]))
    assert not agent.valid_turn(dict(good, servers=[]))


def test_public_site_and_console_are_separate(client):
    site = {"host": "example.test"}
    r = client.get("/", headers=site)
    assert r.status_code == 200 and "never leave the room" in r.text and "Request a demo" in r.text
    assert r.headers["cache-control"].startswith("public") and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert client.get("/", headers={"host": "www.example.test"}).status_code == 200
    # Nothing of the console is reachable on the public site...
    for path in ("/login", "/devices", "/branding", "/audit", "/account"):
        assert client.get(path, headers=site, follow_redirects=False).status_code == 404, path
    assert client.post("/login", headers=site, data={"email": EMAIL}).status_code == 404
    # ...but devices still talk to the API there, and assets load.
    assert client.get("/api/v1/license/pubkey", headers=site).text == LICENSE_PUBLIC_PEM
    assert client.get("/static/site/site.css", headers=site).status_code == 200
    assert "Allow: /" in client.get("/robots.txt", headers=site).text
    # The console host is never indexed and still shows the console.
    assert "Disallow: /" in client.get("/robots.txt").text
    console = client.get("/", follow_redirects=False)
    assert console.status_code in (200, 303) and "never leave the room" not in console.text


def test_cloudflare_only_touches_its_own_records(monkeypatch):
    import cloudflare

    records = {
        "mine.example.test": [{"id": "m1", "type": "CNAME", "content": "old.cfargotunnel.com", "proxied": True,
                               "comment": cloudflare.PUBLIC_COMMENT}],
        "www.example.test": [{"id": "w1", "type": "A", "content": "203.0.113.7", "proxied": True,
                              "comment": "company website"}],
        "mail.example.test": [{"id": "x1", "type": "MX", "content": "mx.example.test"}],
    }
    calls = []

    def fake_call(method, path, body=None):
        calls.append((method, path))
        if method == "GET":
            name = path.split("name=")[1]
            return records.get(name, [])
        return {}

    monkeypatch.setattr(cloudflare, "_call", fake_call)
    monkeypatch.setattr(cloudflare, "_tunnels", lambda path="", method="GET", body=None: calls.append(("tunnel", path)))

    # Someone else's records are never replaced, and the tunnel config isn't changed either.
    for name in ("www.example.test", "mail.example.test"):
        calls.clear()
        with pytest.raises(cloudflare.NameTaken):
            cloudflare.route_tunnel("tun-9", name, "http://127.0.0.1:8081")
        assert [c for c in calls if c[0] != "GET"] == []
        assert cloudflare.foreign_records(name)
    # ...nor deleted when a device lets a name go.
    calls.clear()
    cloudflare.delete_name("www.example.test")
    assert [c for c in calls if c[0] != "GET"] == []

    # The control plane's own record is updated in place, and removed on delete_name.
    calls.clear()
    assert cloudflare.route_tunnel("tun-9", "mine.example.test", "http://127.0.0.1:8081") is True
    assert ("PUT", "/dns_records/m1") in calls and ("tunnel", "/tun-9/configurations") in calls
    calls.clear()
    cloudflare.delete_name("mine.example.test")
    assert ("DELETE", "/dns_records/m1") in calls
    # A free name gets a new record carrying the ownership comment.
    calls.clear()
    assert cloudflare.route_tunnel("tun-9", "free.example.test", "http://127.0.0.1:8081") is True
    assert ("POST", "/dns_records") in calls and not cloudflare.foreign_records("free.example.test")


def test_turn_over_tls_is_offered_once_its_certificate_exists(monkeypatch):
    import config
    import services

    class Dev:
        public_dns = "site1.example.test"

    monkeypatch.setattr(config, "TURN_SECRET", "b2" * 16)
    monkeypatch.setattr(config, "TURN_TLS_HOST", "turn.example.test")
    issued = {}
    monkeypatch.setattr(services, "tls_bundle", lambda name: issued.get(name))
    protocols = lambda: [s["protocol"] for s in services.turn_config(Dev())["servers"]]  # noqa: E731
    assert protocols() == ["udp", "tcp"]  # no certificate yet: browsers are not sent to a dead port
    issued["turn.example.test"] = ("chain", "key", "sha", None)
    assert protocols() == ["udp", "tcp", "tls"]
    tls = services.turn_config(Dev())["servers"][2]
    assert tls == {"host": "turn.example.test", "port": 443, "protocol": "tls"}
    # The certs worker is asked for the relay's certificate.
    db = SessionLocal()
    try:
        assert "turn.example.test" in services.sync_cert_wanted(db)
        monkeypatch.setattr(config, "TURN_TLS_HOST", None)
        assert "turn.example.test" not in services.sync_cert_wanted(db)
    finally:
        db.close()


def register_device(client, admin, label):
    r = client.post("/devices", data={"csrf": admin, "label": label, "client_id": "1", "plan_id": "1"})
    assert r.status_code == 200, r.text
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    return load_agent(payload["device_id"], payload["device_secret"])


def test_device_backups_are_stored_as_opaque_sealed_files(client, admin, monkeypatch):
    import config

    monkeypatch.setattr(config, "DEVICE_BACKUP_DIR", f"{TMP}/device-backups")
    monkeypatch.setattr(config, "DEVICE_BACKUP_KEEP", 3)
    one, two = register_device(client, admin, "Backup A"), register_device(client, admin, "Backup B")
    locator = "ab" * 16
    path = f"/api/v1/backup/{locator}"

    def put(agent, body, p=path):
        return client.post(p, content=body, headers=agent.sign("POST", p, body))

    assert client.post(path, content=b"VBK1" + b"x" * 40).status_code == 401  # signed devices only
    assert put(one, b"plain sqlite, not sealed" * 3).status_code == 400
    assert put(one, b"VBK1" + b"x" * 40, "/api/v1/backup/not-a-locator").status_code == 404
    for i in range(5):
        assert put(one, b"VBK1" + bytes([i]) * 40).status_code == 200
        time.sleep(0.002)
    versions = signed_get(client, one, path).json()["versions"]
    assert len(versions) == 3  # only the newest DEVICE_BACKUP_KEEP are kept
    newest = versions[0]["name"]
    # A replacement device that knows the locator can read it (it still needs the client's key).
    r = signed_get(client, two, f"{path}/{newest}")
    assert r.status_code == 200 and r.content == b"VBK1" + bytes([4]) * 40
    assert signed_get(client, two, f"{path}/../../etc").status_code == 404
    assert signed_get(client, two, f"/api/v1/backup/{'cd' * 16}").json()["versions"] == []
    # Switching backups off removes every copy.
    r = client.delete(path, headers=one.sign("DELETE", path, b""))
    assert r.status_code == 200 and r.json()["removed"] >= 3
    assert signed_get(client, one, path).json()["versions"] == []


def test_agent_wireguard_tunnel(tmp_path):
    agent = load_agent("dev_wg", "secret")
    agent.WG_DIR = str(tmp_path / "wg")
    agent.WG_KEY_FILE, agent.WG_CONF, agent.WG_APPLY = (str(tmp_path / "wg" / n) for n in ("private.key", "wg-vipcon.conf", "apply"))
    server_pub = "IKSV7LZXmBdYAkLdvl+RBtVPqlTOFygr+aYkaQf12B8="
    cfg = {"address": "10.88.0.5/32", "network": "10.88.0.0/16", "server_public_key": server_pub,
           "endpoint": "203.0.113.9:51820", "keepalive": 25, "peer_public_key": ""}
    posted = []

    def fake_post(path, payload):
        posted.append((path, payload))
        return type("R", (), {"status_code": 200, "text": "", "json": lambda self: dict(cfg, peer_public_key=payload["public_key"])})()

    agent.post = fake_post
    agent.update_wireguard({"wireguard": cfg})
    private, public = agent.wg_keypair()
    assert agent.WG_KEY_RE.match(private) and agent.WG_KEY_RE.match(public)
    assert oct(os.stat(agent.WG_KEY_FILE).st_mode & 0o777) == "0o600"
    assert posted == [("/api/v1/wireguard", {"public_key": public})]  # only the public key leaves
    conf = open(agent.WG_CONF).read()
    assert "Address = 10.88.0.5/32" in conf and f"PublicKey = {server_pub}" in conf
    assert "Endpoint = 203.0.113.9:51820" in conf and "AllowedIPs = 10.88.0.0/16" in conf
    assert private not in conf and agent.WG_KEY_FILE in conf  # key by path, not inline
    assert os.path.exists(agent.WG_APPLY) and agent.media["wg"] == "10.88.0.5"
    assert agent.wg_keypair() == (private, public)  # made once

    os.remove(agent.WG_APPLY)
    agent.update_wireguard({"wireguard": dict(cfg, peer_public_key=public)})  # registered, unchanged
    assert len(posted) == 1 and not os.path.exists(agent.WG_APPLY)

    bad = dict(cfg, endpoint="evil\nPostUp = rm -rf /:1")
    agent.update_wireguard({"wireguard": bad})  # never written into the config
    assert "evil" not in open(agent.WG_CONF).read()
    assert os.path.exists(agent.WG_APPLY) and open(agent.WG_CONF).read() == ""  # treated as off
    assert agent.media["wg"] is None

    # /proc/net/udp: is LiveKit listening on the tunnel address?
    proc = tmp_path / "udp"
    proc.write_text("  sl  local_address rem_address   st\n"
                    "  12: 0500580A:1ECA 00000000:0000 07 00000000:00000000 00:00000000 00000000 0 0 1 2\n")
    agent.PROC_NET_UDP = str(proc)
    assert agent.udp_bound("10.88.0.5", 7882) and not agent.udp_bound("10.88.0.6", 7882)


def test_agent_media_uses_lan_node_ip_with_wireguard(tmp_path, monkeypatch):
    agent = load_agent("dev_wg2", "secret")
    lk, restart = tmp_path / "livekit.yaml", tmp_path / "livekit.restart"
    lk.write_text("port: 7880\nrtc:\n  tcp_port: 7881\n  udp_port: 7882\n  node_ip: 192.168.5.5\n")
    (tmp_path / "lan_ip").write_text("192.168.5.5")
    agent.LIVEKIT_YAML, agent.LIVEKIT_RESTART, agent.LAN_IP_FILE = str(lk), str(restart), str(tmp_path / "lan_ip")
    turn = {"servers": [{"host": "turn.example.test", "port": 3478, "protocol": "udp"}], "secret": "a1" * 16, "ttl": 600}
    agent.media.update(turn=turn, turn_sha="x", wg="10.88.0.5")
    agent.livekit_busy = lambda: False
    agent.stun_public_ipv4 = lambda: (_ for _ in ()).throw(AssertionError("no STUN with WireGuard"))
    bound = {"v": False}
    agent.udp_bound = lambda ip, port: bound["v"]
    monkeypatch.setattr(agent.os.path, "exists", lambda p: True if p.startswith("/sys/class/net/") else os.path.lexists(p))
    agent.update_media({"turn_sha256": "x"})
    text = lk.read_text()
    assert "node_ip: 192.168.5.5" in text and "advertise_internal_ip: true" in text and restart.exists()
    restart.unlink()
    agent.update_media({"turn_sha256": "x"})  # still not on the tunnel: no second restart within 10 min
    assert not restart.exists()
    bound["v"] = True
    agent.media["wg_restart_at"] = 0
    agent.update_media({"turn_sha256": "x"})  # on the tunnel and unchanged: nothing to do
    assert not restart.exists()


def test_fleet_health_from_heartbeats(client, admin, monkeypatch, tmp_path):
    import services
    from models import Device, Heartbeat
    r = client.post("/devices", data={"csrf": admin, "label": "Health room", "client_id": "", "plan_id": "1"})
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    device_id = payload["device_id"]
    agent = load_agent(device_id, payload["device_secret"])

    # Numbers only are stored; anything else in "health" (names, rooms) is ignored.
    r = signed(client, agent, "/api/v1/heartbeat", {
        "cpu_temp": 81.2, "disk_pct": 40, "tunnel_ok": None,
        "health": {"meetings_active": 1, "participants": 4, "participants_poor": 2, "participants_relay": 1,
                   "loss_avg_pct": 3.5, "loss_max_pct": 12.0, "rtt_avg_ms": 140, "livekit_ok": True, "load_pct": 55.5,
                   "throttled_now": ["under-voltage", "<script>"], "room": "secret-room", "names": ["Ana"]}})
    assert r.status_code == 200 and r.json()["wireguard_handshake_age"] is None
    db = SessionLocal()
    hb = db.query(Heartbeat).filter_by(device_id=device_id).order_by(Heartbeat.id.desc()).first()
    assert (hb.participants, hb.participants_poor, hb.loss_max_pct, hb.rtt_avg_ms, hb.livekit_ok) == (4, 2, 12.0, 140, True)
    assert hb.throttled == "under-voltage,script"
    device = db.query(Device).filter_by(device_id=device_id).one()
    alerts = [a["text"] for a in services.device_alerts(db, device, hb, True)]
    assert alerts[0] == "Hot: 81°C" and "Throttled: under-voltage, script" in alerts and "2 on a poor connection" in alerts
    assert services.device_alerts(db, device, hb, False) == [{"level": "bad", "text": "Offline"}]

    # WireGuard handshake age comes from wg-sync's status file, by the device's public key.
    monkeypatch.setattr("config.WG_DIR", str(tmp_path))
    device.wg_public_key = "A" * 43 + "="
    t = int(time.time())
    (tmp_path / "status.json").write_text(json.dumps({"at": t, "peers": {device.wg_public_key: {"handshake": t - 30, "rx": 1, "tx": 2}}}))
    assert 29 <= services.wg_handshake_age(device) <= 31
    (tmp_path / "status.json").write_text(json.dumps({"at": t - 600, "peers": {device.wg_public_key: {"handshake": t - 30}}}))
    assert services.wg_handshake_age(device) is None  # wg-sync stopped writing: unknown, not "fine"
    assert any("WireGuard" in a["text"] for a in services.device_alerts(db, device, hb, True, None, wg_expected=True))
    db.rollback()
    db.close()

    # The console shows it: dashboard list, device page with its charts. Nothing about who was there.
    signed(client, agent, "/api/v1/heartbeat", {"cpu_temp": 60, "health": {"participants": 3, "participants_poor": 1,
                                                                             "loss_max_pct": 1.0}})
    page = client.get("/").text
    assert "Needs attention" in page and "1 on a poor connection" in page and "people in meetings" in page
    signed(client, agent, "/api/v1/heartbeat", {"cpu_temp": 60, "health": {"participants": 3, "loss_max_pct": 1.0}})
    assert "1 on a poor connection" not in client.get("/").text  # recovered
    detail = client.get(f"/devices/{device_id}").text
    assert "Health" in detail and "<polyline" in detail and "Ana" not in detail and "secret-room" not in detail


def test_agent_health_summary_and_status_file(tmp_path, monkeypatch):
    agent = load_agent("dev_hs", "secret")
    agent.STATUS_FILE = str(tmp_path / "status.json")

    class Resp:
        def json(self):
            return {"meetings_active": 1, "participants": 2, "loss_max_pct": 4.5, "livekit_ok": True,
                    "throttled": {"now": ["under-voltage"], "since_boot": []}, "names": ["Ana"], "rooms": ["x"]}

    monkeypatch.setattr(agent.requests, "get", lambda url, timeout: Resp())
    s = agent.meeting_summary()
    assert s == {"meetings_active": 1, "participants": 2, "loss_max_pct": 4.5, "livekit_ok": True,
                 "throttled_now": ["under-voltage"], "throttled_since_boot": []}
    monkeypatch.setattr(agent.requests, "get", lambda url, timeout: (_ for _ in ()).throw(agent.requests.ConnectionError()))
    assert agent.meeting_summary() == {}

    agent.media["wg"] = "10.88.0.9"
    agent.write_status({"wireguard_handshake_age": 12})
    st = json.loads((tmp_path / "status.json").read_text())
    assert st["wireguard"]["address"] == "10.88.0.9" and st["wireguard"]["handshake_age"] == 12
    assert st["tunnel"] == {"enabled": False, "ok": None, "public_fqdn": None} and st["relay"] == {"enabled": False}
    agent.write_status()  # no answer from the control plane: the last known age stays, with its time
    st2 = json.loads((tmp_path / "status.json").read_text())
    assert st2["wireguard"]["handshake_age"] == 12 and st2["wireguard"]["reported_at"] == st["wireguard"]["reported_at"]


def test_every_console_page_renders(client, admin):
    """The console layout (sidebar, theme, logo) on every page, including ones whose context has names
    like `logo` that the layout must not shadow."""
    pages = ["/", "/devices", "/devices/new", "/clients", "/clients/new", "/contracts", "/contracts/new",
             "/plans", "/plans/new", "/branding", "/audit", "/account"]
    for path in pages:
        r = client.get(path)
        assert r.status_code == 200, (path, r.text[-500:])
        assert 'class="sidebar' in r.text and "/static/theme.js" in r.text, path
    assert client.get("/static/fonts/inter-latin-wght.woff2").status_code == 200
    # Stylesheet and scripts carry a content hash, so a cached old copy is never used with a new page.
    import hashlib
    css = open(os.path.join(HERE, "..", "app", "static", "style.css"), "rb").read()
    page = client.get("/").text
    assert f'/static/style.css?v={hashlib.sha256(css).hexdigest()[:12]}' in page and "/static/theme.js?v=" in page
    assert client.get("/static/img/vipcon-logo-light.png").status_code == 200


def test_over_the_air_releases(client, admin, monkeypatch, tmp_path):
    import base64
    import hashlib
    import io
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import config
    from models import Device

    key = Ed25519PrivateKey.generate()
    pub = tmp_path / "release_pub.pem"
    pub.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setattr(config, "RELEASE_PUBLIC_KEY", str(pub))
    monkeypatch.setattr(config, "RELEASE_DIR", str(tmp_path / "releases"))
    bundle = b"\x1f\x8b" + os.urandom(4000)

    def upload(name, data, sig):
        return client.post("/releases", data={"csrf": admin, "notes": "test"}, follow_redirects=False,
                           files={"bundle": (name, io.BytesIO(data), "application/gzip"), "signature": ("x.sig", io.BytesIO(sig))})

    # Only bundles signed with the release key, named as make-release.sh names them.
    assert "rejected" in unquote(upload("vipcon-device-1.2.0.tar.gz", bundle, os.urandom(64)).headers.get("set-cookie", ""))
    assert "rejected" in unquote(upload("evil.tar.gz", bundle, key.sign(bundle)).headers.get("set-cookie", ""))
    assert "rejected" in unquote(upload("vipcon-device-1.2.0.tar.gz", bundle + b"x", key.sign(bundle)).headers.get("set-cookie", ""))
    r = upload("vipcon-device-1.2.0.tar.gz", bundle, key.sign(bundle))
    assert r.status_code == 303 and "verified" in unquote(r.headers.get("set-cookie", ""))
    assert "already exists" in unquote(upload("vipcon-device-1.2.0.tar.gz", bundle, key.sign(bundle)).headers.get("set-cookie", ""))
    page = client.get("/releases").text
    assert "1.2.0" in page and "not rolled out" in page

    r = client.post("/devices", data={"csrf": admin, "label": "OTA", "client_id": "", "plan_id": "1"})
    payload = json.loads(unescape(re.search(r"<pre>(.*?)</pre>", r.text, re.S).group(1)))
    device_id = payload["device_id"]
    agent = load_agent(device_id, payload["device_secret"])

    card = client.get(f"/devices/{device_id}/card")
    assert card.status_code == 200 and "Recovery Kit" in card.text and device_id in card.text
    assert payload["claim_code"] not in card.text and payload["device_secret"] not in card.text  # no secrets on paper

    # Not rolled out yet: nothing offered, nothing downloadable.
    assert signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.1.0"}).json()["release"] is None
    assert signed_get(client, agent, "/api/v1/release/1.2.0").status_code == 404
    rid = re.search(r'action="/releases/(\d+)"', page).group(1)
    client.post(f"/releases/{rid}", data={"csrf": admin, "action": "rollout"})
    client.post(f"/releases/{rid}", data={"csrf": admin, "action": "urgent"})
    offer = signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.1.0"}).json()["release"]
    assert offer == {"version": "1.2.0", "sha256": hashlib.sha256(bundle).hexdigest(), "size": len(bundle),
                     "signature": base64.b64encode(key.sign(bundle)).decode(), "urgent": True, "attempt": 1}
    got = signed_get(client, agent, "/api/v1/release/1.2.0")
    assert got.status_code == 200 and got.content == bundle
    assert client.get("/api/v1/release/1.2.0").status_code in (401, 403)  # devices only
    assert signed_get(client, agent, "/api/v1/release/9.9.9").status_code == 404

    # The device reports progress; running the release ends the offer.
    signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.1.0", "update": {"state": "rolled_back", "version": "1.2.0",
                                                                                 "detail": "meeting server not answering"}})
    detail = client.get(f"/devices/{device_id}").text
    assert "rolled back 1.2.0" in detail and "meeting server not answering" in detail
    client.post(f"/releases/{rid}", data={"csrf": admin, "action": "retry"})
    assert signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.1.0"}).json()["release"]["attempt"] == 2
    assert signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.2.0", "update": {"state": "installed", "version": "1.2.0"}}).json()["release"] is None

    # A pin overrides the rollout; stopping the rollout stops offering it.
    client.post(f"/releases/{rid}", data={"csrf": admin, "action": "stop"})
    assert signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.1.0"}).json()["release"] is None
    client.post(f"/devices/{device_id}/release", data={"csrf": admin, "release_id": rid})
    assert signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.1.0"}).json()["release"]["version"] == "1.2.0"
    client.post(f"/releases/{rid}", data={"csrf": admin, "action": "delete"})
    db = SessionLocal()
    assert db.query(Device).filter_by(device_id=device_id).one().release_pin_id is None
    db.close()
    assert not (tmp_path / "releases" / "vipcon-device-1.2.0.tar.gz").exists()
    assert signed(client, agent, "/api/v1/heartbeat", {"app_version": "1.1.0"}).json()["release"] is None


def test_release_public_keys_match():
    """The control plane and the devices must trust the same release key."""
    a = open(os.path.join(HERE, "..", "app", "release_pub.pem")).read()
    b = open(os.path.join(HERE, "..", "..", "device", "provisioning", "release_pub.pem")).read()
    assert a == b and "BEGIN PUBLIC KEY" in a


def test_agent_stages_only_verified_releases(tmp_path, monkeypatch):
    import base64
    import hashlib
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    agent = load_agent("dev_ota", "secret")
    key = Ed25519PrivateKey.generate()
    (tmp_path / "pub.pem").write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    agent.RELEASE_PUB, agent.UPDATE_DIR = str(tmp_path / "pub.pem"), str(tmp_path / "update")
    data = b"\x1f\x8b release bytes"
    offer = {"version": "2.0.0", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
             "signature": base64.b64encode(key.sign(data)).decode(), "urgent": False, "attempt": 1}

    class Resp:
        status_code = 200
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def iter_content(self, n): yield self.body

    served = {"body": data}
    monkeypatch.setattr(agent.requests, "get", lambda url, headers, stream, timeout: Resp(served["body"]))
    agent.update_release(offer)
    staged = json.loads((tmp_path / "update" / "staged.json").read_text())
    assert staged["version"] == "2.0.0" and (tmp_path / "update" / "vipcon-device-2.0.0.tar.gz").read_bytes() == data
    assert agent.update_report()["state"] == "waiting"

    # Tampered download: not staged.
    (tmp_path / "update" / "staged.json").unlink()
    served["body"] = data + b"!"
    agent.update_release({**offer, "version": "2.0.1"})
    assert not (tmp_path / "update" / "staged.json").exists() and not (tmp_path / "update" / "vipcon-device-2.0.1.tar.gz").exists()

    # A rolled-back version is left alone until the console's Retry bumps the attempt.
    (tmp_path / "update" / "result.json").write_text(json.dumps({"version": "2.0.0", "attempt": 1, "state": "rolled_back", "detail": "x"}))
    served["body"] = data
    agent.update_release(offer)
    assert not (tmp_path / "update" / "staged.json").exists()
    assert agent.update_report() == {"state": "rolled_back", "version": "2.0.0", "detail": "x"}
    agent.update_release({**offer, "attempt": 2})
    assert json.loads((tmp_path / "update" / "staged.json").read_text())["attempt"] == 2
    agent.update_release(None)  # rollout stopped
    assert not (tmp_path / "update" / "staged.json").exists()


def test_docs_pages(client, admin, monkeypatch):
    import docs
    monkeypatch.setattr(docs, "DOCS_DIR", os.path.join(HERE, "..", "..", "docs"))
    page = client.get("/docs")
    assert page.status_code == 200
    assert "How VIPCON works" in page.text and "/docs/device-onboarding" in page.text and "/docs/plan-v2" in page.text
    assert page.text.index("How VIPCON works") < page.text.index("/docs/device-onboarding")  # the overview first

    sop = client.get("/docs/device-onboarding")
    assert sop.status_code == 200 and "<table>" in sop.text and 'class="doc-toc"' in sop.text
    assert "Content-Security-Policy" in sop.headers and "unsafe-inline" not in sop.headers["Content-Security-Policy"]

    # The standalone diagram page: its own CSP, its inline script allowed by hash only.
    d = client.get("/docs/how-vipcon-works")
    csp = d.headers["Content-Security-Policy"]
    assert d.status_code == 200 and "<svg" in d.text and "sha256-" in csp and "script-src 'unsafe-inline'" not in csp
    assert "frame-ancestors 'none'" in csp

    for bad in ("../config", "nope", "Plan-V2", "plan-v2.md"):
        assert client.get(f"/docs/{bad}").status_code == 404
    anon = TestClient(main.app)
    assert anon.get("/docs/device-onboarding", follow_redirects=False).status_code in (302, 303, 401)
