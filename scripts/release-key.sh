#!/usr/bin/env bash
# Make the release signing key (Ed25519), once. The private key stays on the machine that builds
# releases (never on the server or a device); devices and the control plane get the public key.
#
#     scripts/release-key.sh            -> ~/.config/vipcon/release-key.pem (+ public key in the repo)
#
# Back the private key up somewhere safe and offline: without it no new release can be signed, and
# a new key means re-installing the public key on every device (by USB or SSH).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KEY="${VIPCON_RELEASE_KEY:-$HOME/.config/vipcon/release-key.pem}"
if [ -e "$KEY" ]; then
    echo "release key already exists: $KEY (not replaced)"
else
    install -d -m 700 "$(dirname "$KEY")"
    (umask 077 && openssl genpkey -algorithm ed25519 -out "$KEY")
    echo "made $KEY: back it up offline"
fi
for pub in "$ROOT/device/provisioning/release_pub.pem" "$ROOT/control-plane/app/release_pub.pem"; do
    openssl pkey -in "$KEY" -pubout -out "$pub"
done
echo "public key written to device/provisioning/ and control-plane/app/ (commit both)"
