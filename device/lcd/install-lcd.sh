#!/usr/bin/env bash
# Waveshare 3.5" (B) SPI touch screen: install the overlay and enable it in config.txt.
# Prints "reboot" when a reboot is needed for the change to take effect. Idempotent. Run as root.
#   The .dtbo files come from Waveshare's LCD-show package (waveshare35b-v2 is the one in use).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
BOOT=/boot/firmware
[ -d "$BOOT/overlays" ] || BOOT=/boot
CONFIG="$BOOT/config.txt"
changed=0

for f in waveshare35b.dtbo waveshare35b-v2.dtbo; do
    if ! cmp -s "$HERE/$f" "$BOOT/overlays/$f"; then
        install -m 755 "$HERE/$f" "$BOOT/overlays/$f"
        changed=1
    fi
done

# The overlay lines go in the [all] section at the end, after any model-specific sections.
if ! grep -qE '^dtoverlay=waveshare35b(-v2)?$' "$CONFIG"; then
    cp -n "$CONFIG" "$CONFIG.vipcon-orig"
    printf '\n[all]\n# Vipcon: Waveshare 3.5" (B) LCD\ndtparam=spi=on\ndtoverlay=waveshare35b-v2\n' >> "$CONFIG"
    changed=1
fi
grep -q '^dtparam=spi=on' "$CONFIG" || { printf 'dtparam=spi=on\n' >> "$CONFIG"; changed=1; }

if [ "$changed" = 1 ]; then echo "reboot"; else echo "ok"; fi
