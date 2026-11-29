"""Device health: the Pi itself, its internet links, and how each meeting is going.

Meeting quality comes from the participants' own browsers (POST /api/v1/stats every ~10 s): LiveKit's
server metrics are totals for the whole server, with nothing per participant. Reports are kept in
memory only, never written to the database, and dropped soon after a participant stops sending.
"""

import json
import os
import shutil
import threading
import time

AGENT_STATUS_FILE = os.environ.get("AGENT_STATUS_FILE", "/etc/appliance/status.json")
THROTTLED_FILE = "/sys/devices/platform/soc/soc:firmware/get_throttled"
STALE_AFTER = 35  # seconds without a report: the participant has gone, or stopped reporting
MAX_PER_ROOM = 200
QUALITIES = ("excellent", "good", "poor", "lost", "unknown")
PATHS = ("direct", "relay", "unknown")

# Thresholds shared by the Health page and the heartbeat summary.
POOR_LOSS_PCT = 5.0
POOR_RTT_MS = 400


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def cpu_temp():
    raw = _read("/sys/class/thermal/thermal_zone0/temp")
    return round(int(raw) / 1000, 1) if raw.isdigit() else None


def throttled():
    """The Pi firmware's throttling flags: now = currently slowed down, since_boot = it happened.
    Bit 0/16: under-voltage, 1/17: frequency capped, 2/18: throttled, 3/19: soft temperature limit."""
    raw = _read(THROTTLED_FILE)
    try:
        flags = int(raw, 16)
    except ValueError:
        return throttled_fallback()
    names = {0: "under-voltage", 1: "frequency capped", 2: "throttled", 3: "temperature limit"}
    return {
        "now": [n for bit, n in names.items() if flags & (1 << bit)],
        "since_boot": [n for bit, n in names.items() if flags & (1 << (bit + 16))],
    }


HWMON_DIR = "/sys/class/hwmon"
SOFT_TEMP_LIMIT = 80.0  # where the Pi 4 firmware starts slowing the CPU down


def throttled_fallback():
    """Newer kernels no longer expose get_throttled: under-voltage from the firmware's voltage sensor,
    the temperature limit from the CPU temperature. Nothing is known about earlier events."""
    now, found = [], False
    try:
        names = os.listdir(HWMON_DIR)
    except OSError:
        names = []
    for name in names:
        if _read(os.path.join(HWMON_DIR, name, "name")) == "rpi_volt":
            found = True
            if _read(os.path.join(HWMON_DIR, name, "in0_lcrit_alarm")) == "1":
                now.append("under-voltage")
    temp = cpu_temp()
    if temp is not None and temp >= SOFT_TEMP_LIMIT:
        now.append("temperature limit")
    if not found and temp is None:
        return None
    return {"now": now, "since_boot": []}


def load_pct():
    """1-minute load average as a share of the CPU cores."""
    try:
        return round(os.getloadavg()[0] * 100 / (os.cpu_count() or 1), 1)
    except OSError:
        return None


def mem_pct():
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        key, _, value = line.partition(":")
        if value.split():
            info[key] = int(value.split()[0])
    total, available = info.get("MemTotal"), info.get("MemAvailable")
    return round((total - available) * 100 / total, 1) if total and available is not None else None


def disk_pct(path="/data"):
    try:
        usage = shutil.disk_usage(path if os.path.exists(path) else "/")
    except OSError:
        return None
    return round(usage.used * 100 / usage.total, 1)


def uptime():
    raw = _read("/proc/uptime").split()
    return int(float(raw[0])) if raw else None


def system():
    return {"cpu_temp": cpu_temp(), "load_pct": load_pct(), "mem_pct": mem_pct(), "disk_pct": disk_pct(),
            "uptime": uptime(), "throttled": throttled()}


def internet():
    """What the agent last saw of the device's links (it writes this file every heartbeat)."""
    try:
        data = json.loads(_read(AGENT_STATUS_FILE) or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _num(value, lo, hi):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return round(min(max(value, lo), hi), 1) if value == value else None  # NaN -> None


class Stats:
    """Latest report per participant, per room."""

    def __init__(self):
        self.lock = threading.Lock()
        self.rooms = {}

    def report(self, room, identity, data, at=None):
        entry = {
            "quality": data.get("quality") if data.get("quality") in QUALITIES else "unknown",
            "path": data.get("path") if data.get("path") in PATHS else "unknown",
            "loss_in_pct": _num(data.get("loss_in_pct"), 0, 100),
            "loss_out_pct": _num(data.get("loss_out_pct"), 0, 100),
            "rtt_ms": _num(data.get("rtt_ms"), 0, 60000),
            "kbps_in": _num(data.get("kbps_in"), 0, 1_000_000),
            "kbps_out": _num(data.get("kbps_out"), 0, 1_000_000),
            "at": at or time.time(),
        }
        with self.lock:
            people = self.rooms.setdefault(room, {})
            if identity not in people and len(people) >= MAX_PER_ROOM:
                return False
            people[identity] = entry
        return True

    def room(self, room, now=None):
        now = now or time.time()
        with self.lock:
            people = self.rooms.get(room, {})
            for identity in [i for i, e in people.items() if now - e["at"] > STALE_AFTER]:
                del people[identity]
            if not people:
                self.rooms.pop(room, None)
            return {i: dict(e) for i, e in people.items()}

    def forget(self, room):
        with self.lock:
            self.rooms.pop(room, None)


def is_poor(entry):
    if not entry:
        return False
    loss = max(entry.get("loss_in_pct") or 0, entry.get("loss_out_pct") or 0)
    return (entry.get("quality") in ("poor", "lost") or loss >= POOR_LOSS_PCT
            or (entry.get("rtt_ms") or 0) >= POOR_RTT_MS)


def summary(meetings):
    """Numbers only, for the heartbeat: no names, rooms or titles leave the device.
    meetings: [{"participants": [{"stats": {...} or None}, ...]}, ...]"""
    people = [p for m in meetings for p in m["participants"]]
    reported = [p["stats"] for p in people if p.get("stats")]
    losses = [max(s.get("loss_in_pct") or 0, s.get("loss_out_pct") or 0) for s in reported]
    rtts = [s["rtt_ms"] for s in reported if s.get("rtt_ms") is not None]
    return {
        "meetings_active": len(meetings),
        "participants": len(people),
        "participants_reporting": len(reported),
        "participants_poor": sum(1 for s in reported if is_poor(s)),
        "participants_relay": sum(1 for s in reported if s.get("path") == "relay"),
        "loss_avg_pct": round(sum(losses) / len(losses), 1) if losses else None,
        "loss_max_pct": round(max(losses), 1) if losses else None,
        "rtt_avg_ms": round(sum(rtts) / len(rtts)) if rtts else None,
    }
