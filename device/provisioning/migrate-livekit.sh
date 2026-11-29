#!/usr/bin/env bash
# Bring an older livekit.yaml up to the current template's network settings, in place.
# Safe to run more than once. Called by install-appliance.sh on a refresh.
#   migrate-livekit.sh /etc/appliance/livekit.yaml
set -euo pipefail
f="$1"
# API and signalling on localhost only.
sed -i 's/^  - ""$/  - "127.0.0.1"/' "$f"
# Never offer the Docker bridge to browsers.
grep -q '^  interfaces:' "$f" ||
    sed -i 's/^  tcp_port:/  interfaces:\n    excludes:\n      - docker0\n  tcp_port:/' "$f"
# Nor Tailscale (support access only).
grep -q '^      - tailscale0$' "$f" ||
    sed -i 's/^      - docker0$/      - docker0\n      - tailscale0/' "$f"
# Media on IPv4 only, so a router that forwards IPv6 cannot expose the media port.
grep -q '^  ips:' "$f" ||
    sed -i 's/^  tcp_port:/  ips:\n    excludes:\n      - "::\/0"\n  tcp_port:/' "$f"
