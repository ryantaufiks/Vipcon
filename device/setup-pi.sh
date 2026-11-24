#!/usr/bin/env bash
# One-shot setup of a Vipcon appliance, from a fresh Raspberry Pi OS (64-bit) to ready for
# handover. Run as root on the Pi, from an unpacked Vipcon device bundle:
#
#     sudo ./setup-pi.sh --device-json ~/device.json --tailscale-authkey-file ~/ts.key
#
# Steps: base packages (Docker, Compose) -> Tailscale (joined to our tailnet) -> LCD driver ->
# the Vipcon stack, OS hardening and provisioning (install-appliance.sh) -> self-test. Cloudflare (the tunnel for the device's public link) comes with the stack: the
# agent runs cloudflared once internet access is enabled in the console.
# Safe to re-run; without --device-json an already-provisioned device keeps its identity.
# After a "reboot needed" message, reboot and run it again (or run vipcon-selftest).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root: sudo $0 $*" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"   # the bundle's device/ directory

JSON=""
TS_KEY_FILE=""
TS_HOSTNAME=""
WIFI_COUNTRY="${WIFI_COUNTRY:-ID}"
SKIP_TEST=0
usage() {
    sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
    echo "Options: --device-json FILE  --tailscale-authkey-file FILE  --tailscale-hostname NAME"
    echo "         --wifi-country CC (default ID)  --skip-selftest"
}
while [ $# -gt 0 ]; do
    case "$1" in
        --device-json) JSON="$2"; shift 2 ;;
        --tailscale-authkey-file) TS_KEY_FILE="$2"; shift 2 ;;
        --tailscale-hostname) TS_HOSTNAME="$2"; shift 2 ;;
        --wifi-country) WIFI_COUNTRY="$2"; shift 2 ;;
        --skip-selftest) SKIP_TEST=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
    esac
done

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
die() { echo "setup: $*" >&2; exit 1; }

step "Checks"
[ "$(uname -m)" = aarch64 ] || die "needs 64-bit Raspberry Pi OS (aarch64), found $(uname -m)"
. /etc/os-release
case "${VERSION_CODENAME:-}" in bookworm|trixie) ;; *) die "needs Debian bookworm or trixie based Raspberry Pi OS, found ${PRETTY_NAME:-?}" ;; esac
[ -f "$HERE/web/dist/index.html" ] || die "this bundle has no built web app (make it with scripts/make-device-bundle.sh)"
[ -z "$JSON" ] || [ -s "$JSON" ] || die "device.json not found: $JSON"
[ -z "$TS_KEY_FILE" ] || [ -s "$TS_KEY_FILE" ] || die "Tailscale auth key file not found: $TS_KEY_FILE"
curl -fsS -m 10 -o /dev/null https://deb.debian.org/ || die "no internet access (needed to install packages)"
free_mb=$(df -Pm / | awk 'NR==2 {print $4}')
[ "$free_mb" -ge 3000 ] || die "only ${free_mb} MB free on the SD card; 3 GB needed"
echo "  $(cat "$HERE/VERSION" 2>/dev/null || echo 'dev build') on ${PRETTY_NAME}, ${free_mb} MB free"

step "Base packages: Docker, Compose, tools"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq docker.io docker-compose docker-buildx curl ca-certificates gnupg nftables jq >/dev/null
systemctl enable --now docker >/dev/null
docker compose version >/dev/null || die "docker compose plugin missing after install"
echo "  $(docker --version)"

step "Tailscale (remote support)"
if ! command -v tailscale >/dev/null; then
    install -d -m 755 /usr/share/keyrings
    curl -fsSL "https://pkgs.tailscale.com/stable/debian/${VERSION_CODENAME}.noarmor.gpg" \
        -o /usr/share/keyrings/tailscale-archive-keyring.gpg
    echo "deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/debian ${VERSION_CODENAME} main" \
        > /etc/apt/sources.list.d/tailscale.list
    apt-get update -qq
    apt-get install -y -qq tailscale >/dev/null
fi
systemctl enable --now tailscaled >/dev/null
if tailscale status >/dev/null 2>&1; then
    echo "  already connected: $(tailscale ip -4 2>/dev/null | head -1)"
elif [ -n "$TS_KEY_FILE" ]; then
    if [ -z "$TS_HOSTNAME" ]; then
        id=""
        [ -n "$JSON" ] && id=$(jq -r '.device_id // empty' "$JSON")
        [ -z "$id" ] && id=$(cat /etc/appliance/device_id 2>/dev/null || hostname)
        TS_HOSTNAME="vipcon-${id//_/-}"
    fi
    # The key is read from a file, never from the command line (it would show in ps and history).
    tailscale up --auth-key="file:$TS_KEY_FILE" --hostname="$TS_HOSTNAME" --accept-dns=false
    echo "  connected as $TS_HOSTNAME: $(tailscale ip -4 | head -1)"
else
    echo "  WARNING: not connected. Pass --tailscale-authkey-file (a pre-approved, tagged key)."
fi

step "LCD driver (Waveshare 3.5\" B)"
LCD=$("$HERE/lcd/install-lcd.sh")
echo "  $LCD"

step "Wi-Fi country"
if command -v raspi-config >/dev/null; then
    raspi-config nonint do_wifi_country "$WIFI_COUNTRY" >/dev/null 2>&1 || true
fi
echo "  $WIFI_COUNTRY"

step "Vipcon stack and provisioning"
if [ -n "$JSON" ]; then
    "$HERE/provisioning/install-appliance.sh" "$JSON"
else
    "$HERE/provisioning/install-appliance.sh"
fi

if [ "$LCD" = reboot ]; then
    step "Reboot needed"
    echo "  The LCD driver changed. Reboot (sudo reboot), then run: sudo vipcon-selftest --wait"
    exit 0
fi
if [ "$SKIP_TEST" = 0 ]; then
    step "Self-test (waits up to 5 minutes for the first heartbeat and certificate)"
    vipcon-selftest --wait || true
fi
echo
echo "Next: fix anything marked FAIL, then lock the device for handover: sudo vipcon-handover"
