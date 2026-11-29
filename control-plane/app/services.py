import base64
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone

import qrcode

from config import CONTROL_PLANE_URL, LICENSE_TTL_DAYS, ONLINE_WINDOW_SECONDS, ROOT_DOMAIN
from models import AuditLog, Contract, Device, LicenseToken, Release, aware, now
from security import LICENSE_PUBLIC_PEM, encrypt_secret, sha256_hex, sign_license


def audit(db, actor, action, target="", ip="", **detail):
    db.add(AuditLog(actor=actor, action=action, target=str(target), ip=ip, detail=detail or None))


def new_device_id():
    return "dev_" + uuid.uuid4().hex[:12]


def new_claim_code():
    return secrets.token_urlsafe(24)


def claim_url(device, claim_code):
    return f"https://{device_fqdn(device)}/claim?c={claim_code}"


def local_url(device):
    return f"https://{device_fqdn(device)}"


def qr_data_uri(text):
    img = qrcode.make(text, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def create_device(db, label, client_id, plan_id, connectivity_mode):
    device_secret = secrets.token_hex(32)
    claim_code = new_claim_code()
    device = Device(
        device_id=new_device_id(),
        label=label or None,
        client_id=client_id,
        plan_id=plan_id,
        secret_encrypted=encrypt_secret(device_secret),
        claim_code_hash=sha256_hex(claim_code),
        connectivity_mode=connectivity_mode,
        status="provisioned",
    )
    db.add(device)
    db.flush()
    return device, device_secret, claim_code


def device_json(device, device_secret, claim_code):
    """The file written to the Pi boot partition; read once by first-boot.sh, then shredded."""
    return json.dumps(
        {
            "device_id": device.device_id,
            "device_secret": device_secret,
            "claim_code": claim_code,
            "connectivity_mode": device.connectivity_mode,
            "root_domain": ROOT_DOMAIN,
            "control_plane_url": CONTROL_PLANE_URL,
            "license_public_key": LICENSE_PUBLIC_PEM,
        },
        indent=2,
    )


def provisioning_bundle(device, device_secret, claim_code):
    url = claim_url(device, claim_code)
    content = device_json(device, device_secret, claim_code) if device_secret else None
    return {
        "device": device,
        "claim_code": claim_code,
        "claim_url": url,
        "qr": qr_data_uri(url),
        "local_url": local_url(device),
        "device_json": content,
        "device_json_href": (
            "data:application/json;base64," + base64.b64encode(content.encode()).decode() if content else None
        ),
    }


def is_online(device, at=None):
    seen = aware(device.last_seen_at)
    if not seen:
        return False
    return ((at or now()) - seen).total_seconds() <= ONLINE_WINDOW_SECONDS


def current_contract(db, device, today=None):
    today = today or date.today()
    return (
        db.query(Contract)
        .filter(
            Contract.device_id == device.id,
            Contract.status == "active",
            Contract.start_date <= today,
            Contract.end_date >= today,
        )
        .order_by(Contract.end_date.desc())
        .first()
    )


def license_status(db, device, today=None):
    """Return (status, contract). Only "active" lets a device start new meetings."""
    if device.status == "revoked":
        return "revoked", None
    if device.status == "suspended":
        return "suspended", None
    contract = current_contract(db, device, today)
    if contract:
        return "active", contract
    has_any = db.query(Contract).filter(Contract.device_id == device.id).first() is not None
    return ("expired" if has_any else "no_contract"), None


def issue_license(db, device):
    status, contract = license_status(db, device)
    plan = contract.plan if contract else device.plan
    issued = now()
    ttl = timedelta(days=LICENSE_TTL_DAYS)
    expires = issued + ttl
    if contract:
        # Never license past the contract; the grace window is the device's own decision.
        contract_end = datetime.combine(contract.end_date, datetime.max.time(), tzinfo=timezone.utc)
        expires = min(expires, contract_end)
    jti = uuid.uuid4().hex
    payload = {
        "iss": "vipcon-control-plane",
        "sub": device.device_id,
        "iat": int(issued.timestamp()),
        "nbf": int(issued.timestamp()),
        "exp": int(expires.timestamp()),
        "jti": jti,
        "status": status,
        "connectivity_mode": device.connectivity_mode,
        "contract_end": contract.end_date.isoformat() if contract else None,
        "limits": {
            "max_participants": plan.max_participants,
            "max_users": plan.max_users,
            "max_concurrent_meetings": plan.max_concurrent_meetings,
        }
        if plan
        else None,
        "features": (plan.features or {}) if plan else {},
    }
    db.add(LicenseToken(device_id=device.device_id, jti=jti, issued_at=issued, expires_at=expires, status=status))
    return sign_license(payload), payload


# ---------------------------------------------------------------- branding

LOGO_MAX_UPLOAD = 2 * 1024 * 1024
LOGO_MAX_SIDE = 480  # the LCD is 480x320; anything bigger is wasted bytes on the device


class LogoError(ValueError):
    pass


def normalize_logo(data):
    """Validate an uploaded image and re-encode it as a bounded RGBA PNG.

    Re-encoding drops metadata and anything that is not pixels, so the device
    only ever receives a plain PNG produced here.
    """
    from PIL import Image, UnidentifiedImageError

    if not data:
        raise LogoError("The file is empty.")
    if len(data) > LOGO_MAX_UPLOAD:
        raise LogoError("The file is too large (max 2 MB).")
    Image.MAX_IMAGE_PIXELS = 25_000_000
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format not in ("PNG", "JPEG", "WEBP"):
                raise LogoError("The image must be PNG, JPG or WEBP.")
            probe.verify()
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            img = img.convert("RGBA")
    except LogoError:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, SyntaxError):
        raise LogoError("The file is not a valid image.")
    bbox = img.getbbox()  # trim fully transparent borders
    if bbox:
        img = img.crop(bbox)
    img.thumbnail((LOGO_MAX_SIDE, LOGO_MAX_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue(), img.width, img.height


def set_logo(db, client_id, data):
    from models import BrandingLogo

    png, width, height = normalize_logo(data)
    logo = db.query(BrandingLogo).filter(BrandingLogo.client_id.is_(None) if client_id is None
                                          else BrandingLogo.client_id == client_id).first()
    if logo is None:
        logo = BrandingLogo(client_id=client_id)
        db.add(logo)
    logo.png, logo.width, logo.height = png, width, height
    logo.sha256 = hashlib.sha256(png).hexdigest()
    logo.updated_at = now()
    db.flush()
    return logo


def get_logo(db, client_id):
    from models import BrandingLogo

    q = db.query(BrandingLogo)
    return (q.filter(BrandingLogo.client_id.is_(None)) if client_id is None
            else q.filter(BrandingLogo.client_id == client_id)).first()


def logo_for_device(db, device):
    """The client's own logo wins; otherwise the global default; otherwise None."""
    return (device.client_id and get_logo(db, device.client_id)) or get_logo(db, None)


TAGLINE_MAX = 40  # fits one line under the logo on a 480 px panel


def get_tagline(db, client_id):
    from models import BrandingText

    q = db.query(BrandingText)
    return (q.filter(BrandingText.client_id.is_(None)) if client_id is None
            else q.filter(BrandingText.client_id == client_id)).first()


def set_tagline(db, client_id, text):
    """Empty text removes the row: a client then falls back to the default tagline."""
    from models import BrandingText

    text = " ".join((text or "").split())[:TAGLINE_MAX]
    row = get_tagline(db, client_id)
    if not text:
        if row:
            db.delete(row)
        return None
    if row is None:
        row = BrandingText(client_id=client_id)
        db.add(row)
    row.tagline = text
    row.updated_at = now()
    return row


def tagline_for_device(db, device):
    row = (device.client_id and get_tagline(db, device.client_id)) or get_tagline(db, None)
    return row.tagline if row else None


# ---------------------------------------------------------------- site id (office-network name)

SITE_ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,28}[a-z0-9])$")
# A Site ID is also the device's public name (<site>.<root>) when it has internet access, so the
# labels the product itself uses on the root domain are reserved too.
RESERVED_SITE_IDS = {"www", "api", "app", "admin", "console", "control", "lan", "local", "mail", "status",
                     "vipcon", "test", "docs", "help", "support", "blog", "shop", "turn", "stun", "relay"}
DEFAULT_LABEL_RE = re.compile(r"^dev-[0-9a-f]+$")  # every device's automatic name, see device_label()


def normalize_site_id(raw):
    """'' -> None (no site name); otherwise a valid lowercase DNS label or ValueError."""
    value = (raw or "").strip().lower()
    if not value:
        return None
    if not SITE_ID_RE.match(value) or "--" in value:
        raise ValueError("Site ID: 3-30 characters, lowercase letters, digits and single hyphens; "
                         "must start and end with a letter or digit.")
    if value in RESERVED_SITE_IDS or DEFAULT_LABEL_RE.match(value):
        raise ValueError(f"Site ID '{value}' is reserved.")
    return value


def default_label(device_id):
    """The automatic name every device gets before (or without) a Site ID: dev_7edad6 -> dev-7edad6.

    Device ids use '_', which is not allowed in host names or certificates."""
    return re.sub(r"[^a-z0-9-]", "-", (device_id or "").lower()).strip("-")[:63]


def device_label(device):
    return device.site_id or default_label(device.device_id)


def device_fqdn(device):
    """The device's name on the office network, e.g. securistate.lan.<root> or dev-7edad6….lan.<root>."""
    return site_fqdn(device_label(device))


def public_fqdn(device):
    """The device's public name for internet access, one level under the root (covered by
    Cloudflare's Universal SSL): client1.<root> or dev-7edad6….<root>."""
    return f"{device_label(device)}.{ROOT_DOMAIN}"


def site_fqdn(site_id):
    from config import LAN_LABEL

    return f"{site_id}.{LAN_LABEL}.{ROOT_DOMAIN}" if site_id else None


def is_private_ipv4(value):
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return ip.version == 4 and ip.is_private and not ip.is_loopback and not ip.is_link_local


def sync_cert_wanted(db):
    """Tell the certs worker which names need a certificate: every device that has reported in
    (so its automatic name works for the claim link) and is not revoked, and the TURN relay."""
    from config import CERTS_WANTED

    from config import TURN_SECRET, TURN_TLS_HOST

    names = sorted(device_fqdn(d) for d in db.query(Device).filter(Device.last_seen_at.isnot(None))
                   if d.status != "revoked")
    if TURN_SECRET and TURN_TLS_HOST:
        names.append(TURN_TLS_HOST)  # the relay's TLS listener (see the turn service)
    try:
        os.makedirs(os.path.dirname(CERTS_WANTED), exist_ok=True)
        tmp = CERTS_WANTED + ".tmp"
        with open(tmp, "w") as f:
            f.write("".join(n + "\n" for n in names))
        os.replace(tmp, CERTS_WANTED)
    except OSError:
        pass  # e.g. tests or a read-only checkout; the worker keeps its last list
    return names


def tls_bundle(fqdn):
    """(fullchain_pem, privkey_pem, sha256_of_fullchain, not_after) or None if not issued yet."""
    from config import TLS_DIR

    if not fqdn:
        return None
    base = os.path.join(TLS_DIR, fqdn)
    try:
        with open(os.path.join(base, "fullchain.pem")) as f:
            chain = f.read()
        with open(os.path.join(base, "privkey.pem")) as f:
            key = f.read()
    except OSError:
        return None
    from cryptography import x509

    try:
        not_after = x509.load_pem_x509_certificate(chain.encode()).not_valid_after_utc
    except ValueError:
        return None
    return chain, key, hashlib.sha256(chain.encode()).hexdigest(), not_after


# ---------------------------------------------------------------- internet access (tunnel)


def device_plan(db, device):
    _, contract = license_status(db, device)
    return contract.plan if contract else device.plan


def plan_has_internet(plan):
    return bool(plan and (plan.features or {}).get("internet_access"))


def internet_allowed(db, device):
    """Internet access needs the admin's switch, a plan that includes it and an active licence."""
    status, _ = license_status(db, device)
    return bool(device.internet_enabled) and status == "active" and plan_has_internet(device_plan(db, device))


def tunnel_name(device):
    return f"vipcon-{device.device_id}"


def reconcile_tunnel(db, device, log=None, problems=None):
    """Make Cloudflare match what the device is allowed: a tunnel routed from its public name, or
    nothing. Idempotent and cheap when nothing changed; errors leave the state for the next try.
    Returns True when the device's tunnel is ready (token stored, name routed). A public name that
    already has someone else's DNS records is left alone (and the old name, if any, keeps working);
    the reason goes to problems, a list, when given."""
    import cloudflare
    from config import TUNNEL_SERVICE
    from security import encrypt_secret

    if not cloudflare.enabled():
        return False
    want = public_fqdn(device) if internet_allowed(db, device) else None
    try:
        if want:
            if not device.tunnel_id or not device.tunnel_token_encrypted:
                tunnel_id, token = cloudflare.ensure_tunnel(tunnel_name(device))
                device.tunnel_id, device.tunnel_token_encrypted = tunnel_id, encrypt_secret(token)
            if device.public_dns != want:
                cloudflare.route_tunnel(device.tunnel_id, want, TUNNEL_SERVICE)
                if device.public_dns:
                    cloudflare.delete_name(device.public_dns)
                device.public_dns = want
            return True
        if device.public_dns:
            cloudflare.delete_name(device.public_dns)
            device.public_dns = None
        if device.tunnel_id:
            cloudflare.delete_tunnel(device.tunnel_id)
            device.tunnel_id = device.tunnel_token_encrypted = None
    except cloudflare.NameTaken as e:
        if log:
            log.warning("tunnel update for %s: %s", device.device_id, e)
        if problems is not None:
            problems.append(f"https://{want} is already used by another DNS record in Cloudflare (a website, "
                            "mail or a manual entry), so it was left alone. Choose another Site ID, or remove "
                            "that record if it is no longer needed.")
    except cloudflare.CloudflareError as e:
        if log:
            log.warning("tunnel update for %s failed: %s", device.device_id, e)
    # A failed move to a new name leaves the current one routed: the device keeps serving it.
    return bool(want and device.public_dns and device.tunnel_token_encrypted)


# ---------------------------------------------------------------- WireGuard (media path to devices)

WG_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw480]=$")  # base64 of exactly 32 bytes


def wg_server_public_key():
    from config import WG_DIR

    try:
        with open(os.path.join(WG_DIR, "server.pub")) as f:
            key = f.read().strip()
    except OSError:
        return None
    return key if WG_KEY_RE.match(key) else None


def wg_address(device):
    """Fixed per device (from its primary key), never reused: 10.88.0.2 for device 1."""
    import ipaddress

    from config import WG_NETWORK

    net = ipaddress.ip_network(WG_NETWORK)
    ip = net.network_address + 1 + device.id
    if ip not in net or ip == net.broadcast_address:
        raise ValueError("WireGuard network is full")
    return str(ip)


def wireguard_config(db, device):
    """The tunnel a device should keep open, or None (no internet access, or WireGuard is off).
    Public keys and addresses only: the device makes and keeps its own private key."""
    from config import TURN_SECRET, WG_ENDPOINT, WG_NETWORK

    server_key = wg_server_public_key()
    if not (WG_ENDPOINT and server_key and TURN_SECRET and device.public_dns and internet_allowed(db, device)):
        return None
    return {
        "address": wg_address(device) + "/32",
        "network": WG_NETWORK,
        "server_public_key": server_key,
        "endpoint": WG_ENDPOINT,
        "keepalive": 25,
        "peer_public_key": device.wg_public_key or "",
    }


def sync_wg_peers(db):
    """Write the peer list wg-sync applies to the server's interface: devices that have registered
    a key and currently have internet access. Atomic; unchanged lists are not rewritten."""
    from config import WG_DIR, WG_ENDPOINT

    if not WG_ENDPOINT:
        return None
    peers = []
    for d in db.query(Device).filter(Device.wg_public_key.isnot(None)).order_by(Device.id):
        if WG_KEY_RE.match(d.wg_public_key or "") and wireguard_config(db, d):
            peers.append({"device_id": d.device_id, "public_key": d.wg_public_key,
                          "allowed_ip": wg_address(d) + "/32"})
    body = json.dumps({"peers": peers}, indent=1, sort_keys=True)
    # /wg/peers belongs to this app; /wg itself (with the server's private key) stays wg-sync's.
    path = os.path.join(WG_DIR, "peers", "peers.json")
    try:
        with open(path) as f:
            if f.read() == body:
                return peers
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w") as f:
            f.write(body)
        os.replace(path + ".tmp", path)
    except OSError as e:
        import logging

        logging.getLogger("control-plane.wireguard").warning("cannot write %s: %s", path, e)
        return None  # retried on the next pass
    return peers


def turn_config(device):
    """The TURN relay a device with internet access hands to browsers, or None (no relay set up).
    The secret is shared by all devices: whoever holds it can mint relay credentials."""
    from config import TURN_HOST, TURN_PORT, TURN_SECRET, TURN_TLS_HOST, TURN_TLS_PORT, TURN_TTL

    if not TURN_SECRET or not device.public_dns:
        return None
    servers = [{"host": TURN_HOST, "port": TURN_PORT, "protocol": proto} for proto in ("udp", "tcp")]
    if TURN_TLS_HOST and tls_bundle(TURN_TLS_HOST):
        servers.append({"host": TURN_TLS_HOST, "port": TURN_TLS_PORT, "protocol": "tls"})
    return {"servers": servers, "secret": TURN_SECRET, "ttl": TURN_TTL}


def turn_sha256(config):
    import hashlib
    import json

    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def tunnel_token(device):
    from security import decrypt_secret

    return decrypt_secret(device.tunnel_token_encrypted) if device.tunnel_token_encrypted else None


def wg_status():
    """{public_key: {"handshake": unix, "rx": bytes, "tx": bytes}} as wg-sync last saw it, plus "at"."""
    from config import WG_DIR

    try:
        with open(os.path.join(WG_DIR, "status.json")) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}, None
    peers = data.get("peers") if isinstance(data, dict) else None
    return (peers if isinstance(peers, dict) else {}), data.get("at")


def wg_handshake_age(device, status=None):
    """Seconds since this device's tunnel last completed a handshake; None if it never has (or the
    status is more than 2 minutes old, so wg-sync isn't running)."""
    peers, at = status or wg_status()
    entry = peers.get(device.wg_public_key or "") if device.wg_public_key else None
    try:
        handshake, at = int(entry["handshake"]), int(at)
    except (TypeError, KeyError, ValueError):
        return None
    current = int(now().timestamp())
    if not handshake or current - at > 120:
        return None
    return max(current - handshake, 0)


# ---------------------------------------------------------------- fleet alerts

TEMP_WARN, TEMP_BAD = 75, 80
DISK_WARN, DISK_BAD = 85, 95
LOSS_WARN = 10
WG_STALE = 180  # a keepalive every 25 s: no handshake for 3 minutes means the tunnel is down


def device_alerts(db, device, hb, online, wg_age=None, wg_expected=False):
    """What needs attention on a device, worst first: [{"level": "bad"|"warn", "text": ...}]."""
    alerts = []

    def add(level, text):
        alerts.append({"level": level, "text": text})

    if device.status == "revoked":
        return alerts
    if not online:
        if device.last_seen_at:
            add("bad", "Offline")
        return alerts
    if hb:
        if hb.livekit_ok is False:
            add("bad", "Meeting server not responding")
        if hb.cpu_temp is not None and hb.cpu_temp >= TEMP_WARN:
            add("bad" if hb.cpu_temp >= TEMP_BAD else "warn", f"Hot: {hb.cpu_temp:.0f}°C")
        if hb.disk_pct is not None and hb.disk_pct >= DISK_WARN:
            add("bad" if hb.disk_pct >= DISK_BAD else "warn", f"Disk {hb.disk_pct:.0f}% full")
        if hb.throttled:
            add("warn", "Throttled: " + hb.throttled.replace(",", ", "))
        if hb.tunnel_ok is False and internet_allowed(db, device):
            add("bad", "Internet tunnel down")
        if hb.participants_poor:
            add("warn", f"{hb.participants_poor} on a poor connection")
        elif hb.loss_max_pct is not None and hb.loss_max_pct >= LOSS_WARN:
            add("warn", f"Packet loss up to {hb.loss_max_pct:.0f}%")
    if wg_expected and (wg_age is None or wg_age > WG_STALE):
        add("bad", "Media relay tunnel (WireGuard) down")
    alerts.sort(key=lambda a: a["level"] != "bad")
    return alerts


# ---------------------------------------------------------------- over-the-air releases

RELEASE_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,62}$")
RELEASE_NAME_RE = re.compile(r"^vipcon-device-(?P<version>[0-9A-Za-z][0-9A-Za-z._-]{0,62})\.tar\.gz$")


class ReleaseError(ValueError):
    pass


def release_public_key():
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    from config import RELEASE_PUBLIC_KEY

    with open(RELEASE_PUBLIC_KEY, "rb") as f:
        return load_pem_public_key(f.read())


def release_path(version):
    from config import RELEASE_DIR

    if not RELEASE_VERSION_RE.match(version or ""):
        raise ReleaseError("invalid version")
    return os.path.join(RELEASE_DIR, f"vipcon-device-{version}.tar.gz")


def add_release(db, filename, data, signature, notes, uploaded_by):
    """Store an uploaded bundle once its Ed25519 signature checks out against the release key.
    The version comes from the file name scripts/make-release.sh gives it; the device checks it
    again against the VERSION inside before installing."""
    import base64

    from cryptography.exceptions import InvalidSignature

    m = RELEASE_NAME_RE.match(os.path.basename(filename or ""))
    if not m:
        raise ReleaseError("the file must be named vipcon-device-<version>.tar.gz (as make-release.sh names it)")
    version = m.group("version")
    if len(signature) != 64:
        raise ReleaseError("the signature must be the 64-byte .sig file from make-release.sh")
    if data[:2] != b"\x1f\x8b":
        raise ReleaseError("not a .tar.gz file")
    try:
        release_public_key().verify(signature, data)
    except InvalidSignature:
        raise ReleaseError("the signature does not match this file and the release key")
    if db.query(Release).filter_by(version=version).first():
        raise ReleaseError(f"release {version} already exists")
    path = release_path(version)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "wb") as f:
        f.write(data)
    os.replace(path + ".tmp", path)
    release = Release(version=version, sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                      signature=base64.b64encode(signature).decode(), notes=(notes or "").strip()[:2000] or None,
                      uploaded_by=uploaded_by)
    db.add(release)
    db.flush()
    return release


def delete_release(db, release):
    try:
        os.remove(release_path(release.version))
    except OSError:
        pass
    db.query(Device).filter_by(release_pin_id=release.id).update({"release_pin_id": None})
    db.delete(release)


def wanted_release(db, device):
    """The release this device should run: its pin, else the newest one rolled out to all."""
    if device.release_pin_id:
        return db.get(Release, device.release_pin_id)
    return db.query(Release).filter_by(rollout_all=True).order_by(Release.id.desc()).first()


def release_offer(db, device, running_version):
    """What the heartbeat tells a device to fetch, or None when it already runs what it should."""
    r = wanted_release(db, device)
    if not r or r.version == running_version:
        return None
    return {"version": r.version, "sha256": r.sha256, "size": r.size, "signature": r.signature,
            "urgent": bool(r.urgent), "attempt": r.attempt or 1}


UPDATE_STATES = ("staged", "waiting", "installing", "installed", "rolled_back", "failed")


def record_update(device, report):
    """The agent's report on the last update (numbers and short text only)."""
    if not isinstance(report, dict) or report.get("state") not in UPDATE_STATES:
        return
    version = str(report.get("version") or "")[:64]
    detail = str(report.get("detail") or "")[:300] or None
    if (device.update_state, device.update_version, device.update_detail) != (report["state"], version, detail):
        device.update_state, device.update_version, device.update_detail = report["state"], version, detail
        device.update_at = now()
