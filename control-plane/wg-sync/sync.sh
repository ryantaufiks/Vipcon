#!/bin/sh
# WireGuard hub for Vipcon devices (host network, NET_ADMIN). Owns wg0 (10.88.0.1/16) and the
# server key in /wg, and applies the peer list the control plane writes to /wg/peers/peers.json
# (devices with internet access and a registered key). `wg syncconf` changes only what differs,
# so other devices' tunnels are never interrupted. The TURN relay sends media to devices over wg0.
set -eu
DIR=/wg
IFACE=wg0
ADDR=10.88.0.1/16
PORT="${WG_PORT:-51820}"
umask 077
mkdir -p "$DIR"
chmod 755 "$DIR"
# The control plane (uid APP_UID) writes the peer list here; it cannot touch the server key.
mkdir -p "$DIR/peers"
chown "${APP_UID:-10001}" "$DIR/peers"
chmod 755 "$DIR/peers"
[ -s "$DIR/server.key" ] || wg genkey > "$DIR/server.key"
wg pubkey < "$DIR/server.key" > "$DIR/server.pub.tmp"
chmod 644 "$DIR/server.pub.tmp"
mv "$DIR/server.pub.tmp" "$DIR/server.pub"

ip link show "$IFACE" >/dev/null 2>&1 || ip link add "$IFACE" type wireguard
ip address replace "$ADDR" dev "$IFACE"
ip link set mtu 1420 up dev "$IFACE"
echo "wg-sync: $IFACE $ADDR, port $PORT, key $(cat "$DIR/server.pub")"

render() {
    printf '[Interface]\nPrivateKey = %s\nListenPort = %s\n' "$(cat "$DIR/server.key")" "$PORT"
    [ -s "$DIR/peers/peers.json" ] || return 0
    # Keys and addresses were validated by the control plane; jq still only emits these two fields.
    jq -r '.peers[] | "\n[Peer]\nPublicKey = \(.public_key)\nAllowedIPs = \(.allowed_ip)"' "$DIR/peers/peers.json"
}

# Each peer's latest handshake and traffic, for the console (keys and numbers only).
status() {
    wg show "$IFACE" dump | awk -v now="$(date +%s)" '
        NR == 1 { printf "{\"at\": %s, \"peers\": {", now; next }
        { printf "%s\"%s\": {\"handshake\": %s, \"rx\": %s, \"tx\": %s}", (n++ ? ", " : ""), $1, $5, $6, $7 }
        END { if (NR) print "}}" }' > "$DIR/status.json.tmp" &&
        chmod 644 "$DIR/status.json.tmp" && mv "$DIR/status.json.tmp" "$DIR/status.json"
}

last=""
while true; do
    conf=$(render)
    sum=$(printf '%s' "$conf" | sha256sum)
    if [ "$sum" != "$last" ]; then
        printf '%s\n' "$conf" > /run/wg0.conf
        if wg syncconf "$IFACE" /run/wg0.conf; then
            last=$sum
            echo "wg-sync: $(wg show "$IFACE" peers | wc -l) peer(s)"
        fi
    fi
    status || echo "wg-sync: status write failed"
    sleep 10
done
