#!/usr/bin/env bash
# Build and sign a release for over-the-air updates:
#
#     scripts/make-release.sh                         version = <date>-<git short sha>
#     VERSION=2026.12.1 scripts/make-release.sh
#
# Produces dist/vipcon-device-<version>.tar.gz and .sig (Ed25519 over the whole file, raw 64 bytes).
# Upload both on the console's Releases page; devices verify the signature with the public key
# they were installed with before installing anything. The same two files update an offline
# device from a USB stick:  sudo vipcon-update --from /media/usb/vipcon-device-<version>.tar.gz
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KEY="${VIPCON_RELEASE_KEY:-$HOME/.config/vipcon/release-key.pem}"
[ -s "$KEY" ] || { echo "no release key at $KEY (scripts/release-key.sh makes one)" >&2; exit 1; }
# The key must match the public key devices trust.
want=$(openssl pkey -pubin -in "$ROOT/device/provisioning/release_pub.pem" -outform DER | sha256sum)
have=$(openssl pkey -in "$KEY" -pubout -outform DER | sha256sum)
[ "$want" = "$have" ] || { echo "$KEY does not match device/provisioning/release_pub.pem" >&2; exit 1; }

out=$("$ROOT/scripts/make-device-bundle.sh" | tee /dev/stderr | sed -n 's/^== \(dist\/vipcon-device-.*\.tar\.gz\) .*/\1/p')
[ -n "$out" ] && [ -s "$ROOT/$out" ] || { echo "bundle not found" >&2; exit 1; }
openssl pkeyutl -sign -inkey "$KEY" -rawin -in "$ROOT/$out" -out "$ROOT/$out.sig"
openssl pkeyutl -verify -pubin -inkey "$ROOT/device/provisioning/release_pub.pem" -rawin \
    -in "$ROOT/$out" -sigfile "$ROOT/$out.sig" >/dev/null
echo "== signed: $out.sig"
echo "   upload $out and $out.sig on the console's Releases page"
