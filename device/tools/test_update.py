"""vipcon-update: signature, install, health check, rollback (with fake bundles and openssl keys).

    pytest -q device/tools
"""

import base64
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import tarfile
import time

import pytest

HERE = os.path.dirname(__file__)


@pytest.fixture
def upd(tmp_path, monkeypatch):
    etc = tmp_path / "etc"
    etc.mkdir()
    env = {"VIPCON_ETC": str(etc), "VIPCON_UPDATE_DIR": str(etc / "update"), "VIPCON_RELEASES": str(tmp_path / "releases"),
           "VIPCON_CURRENT": str(tmp_path / "current"), "VIPCON_RELEASE_PUB": str(tmp_path / "pub.pem"),
           "VIPCON_UPDATE_LOG": str(tmp_path / "update.log"), "VIPCON_UPDATE_LOCK": str(tmp_path / "lock"),
           "VIPCON_SUMMARY_URL": "http://127.0.0.1:9/none"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(tmp_path / "key.pem")], check=True)
    subprocess.run(["openssl", "pkey", "-in", str(tmp_path / "key.pem"), "-pubout", "-out", str(tmp_path / "pub.pem")], check=True)
    loader = importlib.machinery.SourceFileLoader("vipcon_update", os.path.join(HERE, "vipcon-update"))
    spec = importlib.util.spec_from_loader("vipcon_update", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.tmp = tmp_path
    # Healthy when the installer wrote the version and no "broken" marker is set.
    mod.wait_healthy = lambda version, since, timeout=None: (
        "meeting server not answering" if (etc / "broken").exists() else
        (None if mod.running_version() == version else "wrong version"))
    return mod


def make_bundle(upd, version, inside=None, installer_ok=True, breaks=False):
    """A bundle whose installer records its version (and can fail, or leave the device broken)."""
    script = "#!/bin/sh\n"
    script += f'echo "{version}" > "$VIPCON_ETC/version"\n'
    script += f'mkdir -p "$(dirname "$VIPCON_CURRENT")"; ln -sfn "$(cd "$(dirname "$0")/.." && pwd)" "$VIPCON_CURRENT"\n'
    script += ('touch "$VIPCON_ETC/broken"\n' if breaks else 'rm -f "$VIPCON_ETC/broken"\n')
    script += "exit 0\n" if installer_ok else 'echo "Error response from daemon: manifest for x not found"\nexit 3\n'
    path = upd.tmp / f"vipcon-device-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as t:
        for name, data, mode in (("vipcon-device/VERSION", (inside or version) + "\n", 0o644),
                                 ("vipcon-device/provisioning/install-appliance.sh", script, 0o755)):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data.encode()), mode
            t.addfile(info, io.BytesIO(data.encode()))
    subprocess.run(["openssl", "pkeyutl", "-sign", "-inkey", str(upd.tmp / "key.pem"), "-rawin",
                    "-in", str(path), "-out", str(path) + ".sig"], check=True)
    return path


def installed(upd, version):
    """Like a device installed by hand from a bundle: that bundle is the one to roll back to."""
    path = make_bundle(upd, version)
    assert upd.apply(str(path), str(path) + ".sig", version, 0) == "installed"


def test_installs_a_signed_release(upd):
    installed(upd, "1.0.0")
    path = make_bundle(upd, "1.1.0")
    assert upd.apply(str(path), str(path) + ".sig", "1.1.0", 1) == "installed"
    assert upd.running_version() == "1.1.0"
    assert json.loads(open(os.path.join(upd.UPDATE_DIR, "result.json")).read())["state"] == "installed"
    assert sorted(os.listdir(upd.RELEASES)) == ["1.0.0", "1.1.0"]  # the previous one is kept for rollback


def test_rolls_back_when_unhealthy_or_install_fails(upd):
    installed(upd, "1.0.0")
    bad = make_bundle(upd, "1.1.0", breaks=True)
    assert upd.apply(str(bad), str(bad) + ".sig", "1.1.0", 1) == "rolled_back"
    assert upd.running_version() == "1.0.0"
    r = json.loads(open(os.path.join(upd.UPDATE_DIR, "result.json")).read())
    assert r["state"] == "rolled_back" and "meeting server not answering" in r["detail"] and "1.0.0" in r["detail"]
    failing = make_bundle(upd, "1.2.0", installer_ok=False)
    assert upd.apply(str(failing), str(failing) + ".sig", "1.2.0", 1) == "rolled_back"
    assert upd.running_version() == "1.0.0"
    detail = json.loads(open(os.path.join(upd.UPDATE_DIR, "result.json")).read())["detail"]
    assert "manifest for x not found" in detail and "back on 1.0.0" in detail  # the reason reaches the console


def test_refuses_wrong_signature_or_version(upd):
    installed(upd, "1.0.0")
    path = make_bundle(upd, "1.1.0")
    with open(path, "ab") as f:
        f.write(b"tampered")
    assert upd.apply(str(path), str(path) + ".sig", "1.1.0", 1) == "failed"
    liar = make_bundle(upd, "1.3.0", inside="9.9.9")
    assert upd.apply(str(liar), str(liar) + ".sig", "1.3.0", 1) == "failed"
    assert upd.running_version() == "1.0.0"


def test_auto_waits_for_the_window_and_meetings(upd, monkeypatch):
    installed(upd, "1.0.0")
    path = make_bundle(upd, "1.1.0")
    os.makedirs(upd.UPDATE_DIR, exist_ok=True)
    os.replace(path, os.path.join(upd.UPDATE_DIR, path.name))
    sig = base64.b64encode(open(str(path) + ".sig", "rb").read()).decode()
    staged = {"version": "1.1.0", "attempt": 1, "file": path.name, "signature": sig, "urgent": False}
    with open(os.path.join(upd.UPDATE_DIR, "staged.json"), "w") as f:
        json.dump(staged, f)
    noon = time.mktime(time.strptime("2026-12-01 12:00", "%Y-%m-%d %H:%M"))
    night = time.mktime(time.strptime("2026-12-01 02:30", "%Y-%m-%d %H:%M"))
    assert upd.auto(noon) == "outside window"
    monkeypatch.setattr(upd, "meeting_running", lambda: True)
    assert upd.auto(night) == "meeting running"
    monkeypatch.setattr(upd, "meeting_running", lambda: False)
    assert upd.auto(night) == "installed"
    assert upd.running_version() == "1.1.0" and not os.path.exists(os.path.join(upd.UPDATE_DIR, "staged.json"))


def test_urgent_installs_outside_the_window(upd):
    installed(upd, "1.0.0")
    path = make_bundle(upd, "1.1.0")
    os.makedirs(upd.UPDATE_DIR, exist_ok=True)
    os.replace(path, os.path.join(upd.UPDATE_DIR, path.name))
    sig = base64.b64encode(open(str(path) + ".sig", "rb").read()).decode()
    with open(os.path.join(upd.UPDATE_DIR, "staged.json"), "w") as f:
        json.dump({"version": "1.1.0", "attempt": 1, "file": path.name, "signature": sig, "urgent": True}, f)
    noon = time.mktime(time.strptime("2026-12-01 12:00", "%Y-%m-%d %H:%M"))
    assert upd.auto(noon) == "installed"
