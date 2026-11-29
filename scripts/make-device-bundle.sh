#!/usr/bin/env bash
# Build the Vipcon device bundle: the device/ directory with the web app built and a VERSION,
# packed as dist/vipcon-device-<version>.tar.gz (+ .sha256). The same bundle installs a new Pi
# (setup-pi.sh) and updates one (over the air, or install-appliance.sh).
#
#     scripts/make-device-bundle.sh            version = <date>-<git short sha>[-dirty]
#     VERSION=2026.12.1 scripts/make-device-bundle.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
sha=$(git rev-parse --short HEAD)
dirty=$(git status --porcelain -- device | grep -q . && echo "-dirty" || true)
VERSION="${VERSION:-$(date -u +%Y.%m.%d)-$sha$dirty}"

echo "== web app"
(cd device/web && npm ci --silent && npm run build --silent >/dev/null)

echo "== bundle $VERSION"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/vipcon-device"
tar -C device -cf - \
    --exclude=node_modules --exclude=__pycache__ --exclude=.pytest_cache --exclude='test_*.py' \
    --exclude=web/src --exclude=web/public --exclude='web/*.json' --exclude='web/*.js' --exclude=web/index.html \
    . | tar -C "$STAGE/vipcon-device" -xf -
echo "$VERSION" > "$STAGE/vipcon-device/VERSION"
mkdir -p dist
OUT="dist/vipcon-device-$VERSION.tar.gz"
tar -C "$STAGE" --owner=0 --group=0 -czf "$OUT" vipcon-device
(cd dist && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256")
echo "== $OUT ($(du -h "$OUT" | cut -f1))"
echo "   sha256 $(cut -d' ' -f1 "$OUT.sha256")"
