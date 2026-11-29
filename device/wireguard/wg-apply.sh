#!/bin/sh
# Apply the tunnel config the agent wrote (/etc/appliance/wg/wg-vipcon.conf): bring wg-vipcon up
# (and keep it up across reboots, before LiveKit starts), or take it down when the file is empty.
# Run by vipcon-wg.service whenever the agent touches /etc/appliance/wg/apply.
set -eu
SRC=/etc/appliance/wg/wg-vipcon.conf
DST=/etc/wireguard/wg-vipcon.conf
UNIT=wg-quick@wg-vipcon

if [ -s "$SRC" ]; then
    if cmp -s "$SRC" "$DST" && ip link show wg-vipcon >/dev/null 2>&1; then
        exit 0  # nothing changed
    fi
    install -d -m 700 /etc/wireguard
    install -m 600 "$SRC" "$DST"
    if systemctl is-active -q "$UNIT"; then
        systemctl restart "$UNIT"
    else
        wg-quick down wg-vipcon >/dev/null 2>&1 || true  # an interface not started by the unit
        systemctl start "$UNIT"
    fi
    systemctl enable -q "$UNIT"
    echo "wg-vipcon up: $(ip -4 -br addr show wg-vipcon | awk '{print $3}')"
else
    systemctl disable -q --now "$UNIT" 2>/dev/null || true
    wg-quick down wg-vipcon >/dev/null 2>&1 || true
    rm -f "$DST"
    echo "wg-vipcon down"
fi
