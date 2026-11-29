#!/usr/bin/env bash
# Install the Vipcon appliance stack on a Raspberry Pi and, if a device.json is given,
# provision it as that device. Run as root from an unpacked bundle of the repo's device/ dir
# (with web/dist already built):
#
#     sudo device/provisioning/install-appliance.sh [path/to/device.json]
#
# Re-running is safe: code and templates are refreshed; an already-provisioned device keeps
# its identity unless a new device.json is passed.
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"   # the device/ directory
JSON="${1:-}"
BOOT_JSON=/boot/firmware/device.json
OPT=/opt/appliance
ETC=/etc/appliance

[ -f "$SRC/web/dist/index.html" ] || { echo "web/dist missing: run 'npm ci && npm run build' in device/web first" >&2; exit 1; }
command -v docker >/dev/null && docker compose version >/dev/null || { echo "docker + compose plugin required" >&2; exit 1; }

echo "== trim services"
"$SRC/kiosk/trim-services.sh" >/dev/null

echo "== OS hardening (bounded logs, watchdog, weekly clean-up)"
"$SRC/provisioning/harden-os.sh" >/dev/null

echo "== tools: vipcon-selftest, vipcon-handover, vipcon-update"
install -m 755 "$SRC/tools/vipcon-selftest" /usr/local/sbin/vipcon-selftest
install -m 755 "$SRC/tools/vipcon-handover" /usr/local/sbin/vipcon-handover
install -m 755 "$SRC/tools/vipcon-update" /usr/local/sbin/vipcon-update
# Over-the-air updates: the release key's public half (the private key never leaves the build
# machine), the folder the agent stages releases in, and the timer that installs them.
install -d -m 755 "$ETC" "$ETC/update" /var/lib/vipcon/releases
install -m 644 "$SRC/provisioning/release_pub.pem" "$ETC/release_pub.pem"
install -m 644 "$SRC/update/vipcon-update.service" "$SRC/update/vipcon-update.timer" /etc/systemd/system/

echo "== code and templates -> $OPT"
install -d -m 755 "$OPT" "$OPT/templates" "$OPT/web" "$ETC"
# The release this device runs (reported in every heartbeat, shown in the console).
install -m 644 "$SRC/VERSION" "$ETC/version" 2>/dev/null || echo "dev" > "$ETC/version"
install -m 644 "$SRC/docker-compose.yml" "$OPT/docker-compose.yml"
for dir in app agent; do
    rm -rf "${OPT:?}/$dir"
    cp -a "$SRC/$dir" "$OPT/$dir"
    find "$OPT/$dir" -name __pycache__ -prune -exec rm -rf {} +
done
install -m 644 "$SRC/livekit/livekit.yaml.tpl" "$SRC/caddy/Caddyfile.local.tpl" "$OPT/templates/"
install -m 755 "$SRC/provisioning/gen-local-ca.sh" "$SRC/provisioning/gen-ca-artifacts.sh" \
    "$SRC/provisioning/render-config.sh" "$OPT/templates/"
install -m 755 "$SRC/provisioning/first-boot.sh" "$SRC/provisioning/factory-reset.sh" "$OPT/"
rm -rf "${OPT:?}/web/"*
cp -a "$SRC/web/dist/." "$OPT/web/"
install -m 644 "$SRC/systemd/appliance.service" /etc/systemd/system/appliance.service
# The agent edits livekit.yaml for the internet-access media relay and touches livekit.restart.
install -m 644 "$SRC/systemd/vipcon-livekit-restart.path" "$SRC/systemd/vipcon-livekit-restart.service" \
    /etc/systemd/system/

echo "== network setup (Wi-Fi hotspot when offline, LAN IP follow-up)"
install -d -m 755 "$OPT/netsetup" /etc/NetworkManager/dnsmasq-shared.d /etc/NetworkManager/dispatcher.d
install -m 644 "$SRC/netsetup/netsetup.py" "$OPT/netsetup/netsetup.py"
install -m 644 "$SRC/netsetup/vipcon-netsetup.service" /etc/systemd/system/vipcon-netsetup.service
install -m 644 "$SRC/netsetup/vipcon-captive.conf" /etc/NetworkManager/dnsmasq-shared.d/vipcon-captive.conf
install -m 755 "$SRC/netsetup/90-vipcon-lan-ip" /etc/NetworkManager/dispatcher.d/90-vipcon-lan-ip
install -m 755 "$SRC/provisioning/apply-lan-ip.sh" "$OPT/apply-lan-ip.sh"
systemctl daemon-reload
systemctl enable vipcon-netsetup.service >/dev/null
systemctl enable --now vipcon-livekit-restart.path >/dev/null
systemctl enable --now vipcon-update.timer >/dev/null

echo "== firewall and UDP buffers"
command -v nft >/dev/null || { apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nftables >/dev/null; }
install -m 644 "$SRC/firewall/vipcon.nft" "$OPT/vipcon.nft"
install -m 644 "$SRC/firewall/vipcon-firewall.service" /etc/systemd/system/vipcon-firewall.service
install -m 755 "$SRC/firewall/vipcon-netcheck" /usr/local/sbin/vipcon-netcheck
install -m 644 "$SRC/firewall/90-vipcon-net.conf" /etc/sysctl.d/90-vipcon-net.conf
sysctl -q -p /etc/sysctl.d/90-vipcon-net.conf
nft -c -f "$OPT/vipcon.nft"
systemctl daemon-reload
systemctl enable vipcon-firewall.service >/dev/null
systemctl reload-or-restart vipcon-firewall.service

echo "== WireGuard tunnel to the media relay (configured by the agent when internet access is on)"
command -v wg-quick >/dev/null || { apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq wireguard-tools >/dev/null; }
install -d -m 700 "$ETC/wg"
install -m 755 "$SRC/wireguard/wg-apply.sh" "$OPT/wg-apply.sh"
install -m 644 "$SRC/wireguard/vipcon-wg.path" "$SRC/wireguard/vipcon-wg.service" /etc/systemd/system/
install -d /etc/systemd/system/wg-quick@wg-vipcon.service.d
install -m 644 "$SRC/wireguard/wg-quick-before-appliance.conf" /etc/systemd/system/wg-quick@wg-vipcon.service.d/10-vipcon.conf
systemctl daemon-reload
systemctl enable --now vipcon-wg.path >/dev/null
systemctl restart vipcon-netsetup.service

if [ -n "$JSON" ]; then
    install -m 600 "$JSON" "$BOOT_JSON"
    shred -u "$JSON" 2>/dev/null || rm -f "$JSON"   # the secret now lives only in $BOOT_JSON
fi

echo "== container images (first run takes several minutes on a Pi)"
# Compose wants the env files to exist even just to build.
for f in app.env agent.env; do [ -f "$ETC/$f" ] || install -m 600 /dev/null "$ETC/$f"; done
[ -f "$ETC/livekit.yaml" ] || install -m 644 /dev/null "$ETC/livekit.yaml"
(cd "$OPT" && docker compose pull --quiet livekit caddy && docker compose build --quiet)

if [ -f "$BOOT_JSON" ]; then
    echo "== provisioning from $BOOT_JSON"
    "$OPT/first-boot.sh"
else
    if [ -s "$ETC/device_id" ]; then
        echo "== refreshing $(cat "$ETC/device_id")"
        chmod 600 "$ETC/device_secret" "$ETC/claim_code" 2>/dev/null || true   # older installs left these 644
        LAN_IP="${LAN_IP:-$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i = 1; i < NF; i++) if ($i == "src") print $(i + 1)}')}"
        "$OPT/templates/render-config.sh" "$(cat "$ETC/device_id")" "$(cat "$ETC/root_domain")" "$(hostname)" "$LAN_IP"
        "$SRC/provisioning/migrate-livekit.sh" "$ETC/livekit.yaml"
        (cd "$OPT" && docker compose up -d --force-recreate)
    else
        echo "== device not provisioned yet; pass a device.json to provision it"
    fi
fi
(cd "$OPT" && docker compose ps --format '{{.Name}}\t{{.Status}}') || true

# Keep this bundle: it is what an update rolls back to if the next release is unhealthy.
if [ -s "$SRC/VERSION" ]; then
    V=$(cat "$SRC/VERSION")
    case "$SRC" in
        /var/lib/vipcon/releases/*) ;;  # installed by vipcon-update: already kept there
        *) rm -rf "/var/lib/vipcon/releases/$V"; cp -a "$SRC" "/var/lib/vipcon/releases/$V"; SRC_KEPT="/var/lib/vipcon/releases/$V" ;;
    esac
    ln -sfn "${SRC_KEPT:-$SRC}" /var/lib/vipcon/current
fi

echo "== LCD kiosk"
"$SRC/kiosk/install.sh" | tail -n 3
