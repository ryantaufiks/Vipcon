#!/usr/bin/env bash
# Keep the appliance healthy for years without anyone logging in: bounded logs, the hardware
# watchdog, automatic recovery from a kernel panic, and a weekly clean-up of old images.
# Idempotent; run as root (setup-pi.sh and install-appliance.sh call it).
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }

echo "== container logs: 3 x 10 MB per container; containers keep running if dockerd restarts"
install -d /etc/docker
python3 - <<'PY'
import json, os
path = "/etc/docker/daemon.json"
try:
    with open(path) as f:
        cfg = json.load(f)
except (OSError, ValueError):
    cfg = {}
want = dict(cfg)
want["log-driver"] = "json-file"
want["log-opts"] = {**cfg.get("log-opts", {}), "max-size": "10m", "max-file": "3"}
want["live-restore"] = True
if want != cfg:
    with open(path + ".tmp", "w") as f:
        json.dump(want, f, indent=2)
    os.replace(path + ".tmp", path)
    open("/run/vipcon-docker-restart", "w").close()
PY
if [ -e /run/vipcon-docker-restart ]; then
    rm -f /run/vipcon-docker-restart
    systemctl restart docker
    echo "  docker restarted (new limits apply to containers created from now on)"
fi

echo "== system journal: at most 100 MB, one month"
install -d /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/vipcon.conf <<'CONF'
[Journal]
SystemMaxUse=100M
MaxRetentionSec=1month
CONF
systemctl restart systemd-journald

echo "== hardware watchdog (reboot if the system hangs) and reboot after a kernel panic"
install -d /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/vipcon-watchdog.conf <<'CONF'
[Manager]
RuntimeWatchdogSec=15s
RebootWatchdogSec=2min
CONF
echo "kernel.panic = 10" > /etc/sysctl.d/90-vipcon-panic.conf
sysctl -q -p /etc/sysctl.d/90-vipcon-panic.conf || true
systemctl daemon-reexec

echo "== weekly clean-up: unused container images and build cache, apt cache"
cat > /etc/systemd/system/vipcon-cleanup.service <<'UNIT'
[Unit]
Description=Vipcon: remove unused container images and caches
After=docker.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=/usr/bin/docker image prune -f
ExecStart=/usr/bin/docker builder prune -f --filter until=168h
ExecStart=/usr/bin/apt-get clean
UNIT
cat > /etc/systemd/system/vipcon-cleanup.timer <<'UNIT'
[Unit]
Description=Vipcon: weekly clean-up

[Timer]
OnCalendar=Sun 03:30
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now vipcon-cleanup.timer >/dev/null
echo "== done"
