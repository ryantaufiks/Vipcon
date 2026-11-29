"""Device network hardening: firewall rules, LiveKit's media addresses, and the livekit.yaml migration.

    pytest -q device/firewall
"""

import os
import re
import shutil
import subprocess

import pytest

HERE = os.path.dirname(__file__)
DEVICE = os.path.join(HERE, "..")
NFT = open(os.path.join(HERE, "vipcon.nft")).read()


def chain(name):
    m = re.search(r"\n\tchain " + name + r" \{\n(.*?)\n\t\}", NFT, re.S)
    assert m, name
    return m.group(1)


def test_firewall_default_drop_and_per_interface_ports():
    inp = chain("input")
    assert "policy drop;" in inp
    assert 'iif "lo" accept' in inp and "ct state established,related accept" in inp
    # LAN (IPv4 only), tunnel and Tailscale each get their own chain.
    for pat in ("eth*", "end*", "enx*", "wlan*"):
        assert f'iifname "{pat}" meta nfproto ipv4 jump lan' in inp
    assert 'iifname "wg-vipcon" jump relay' in inp and 'iifname "tailscale0" jump support' in inp
    # Nothing is opened by port alone in input, other than Tailscale's and DHCP's own.
    for line in inp.splitlines():
        if "dport" in line and "jump" not in line:
            assert "41641" in line or "dport 68" in line or "dport 546" in line, line

    lan = chain("lan")
    assert "tcp dport { 80, 443, 7881 } accept" in lan and "udp dport { 443, 7882 } accept" in lan
    assert "22" not in lan  # SSH only over Tailscale
    relay = chain("relay")
    assert set(re.findall(r"dport (\d+)", relay)) == {"7881", "7882"}
    support = chain("support")
    assert re.findall(r"dport (\d+)", support) == ["22"]


def test_firewall_replaces_only_its_own_table():
    assert "flush ruleset" not in NFT
    head = [l for l in NFT.splitlines() if l and not l.startswith("#")][:2]
    assert head == ["table inet vipcon", "delete table inet vipcon"]


@pytest.mark.skipif(not shutil.which("nft") or os.geteuid() != 0, reason="needs nft as root")
def test_firewall_parses():
    subprocess.run(["nft", "-c", "-f", os.path.join(HERE, "vipcon.nft")], check=True)


def test_livekit_template_keeps_media_off_tailscale_and_ipv6():
    tpl = open(os.path.join(DEVICE, "livekit", "livekit.yaml.tpl")).read()
    assert "      - docker0\n      - tailscale0\n" in tpl
    assert '  ips:\n    excludes:\n      - "::/0"\n' in tpl


OLD_YAML = """port: 7880
bind_addresses:
  - ""
rtc:
  # >>> internet access: managed by the agent
  advertise_internal_ip: true
  # <<< internet access
  tcp_port: 7881
  udp_port: 7882
  use_external_ip: false
  node_ip: 192.168.1.23
"""


def test_livekit_migration_from_old_config(tmp_path):
    f = tmp_path / "livekit.yaml"
    f.write_text(OLD_YAML)
    script = os.path.join(DEVICE, "provisioning", "migrate-livekit.sh")
    subprocess.run(["bash", script, str(f)], check=True)
    once = f.read_text()
    assert '  - "127.0.0.1"' in once
    assert "  interfaces:\n    excludes:\n      - docker0\n      - tailscale0\n" in once
    assert '  ips:\n    excludes:\n      - "::/0"\n  tcp_port: 7881' in once
    assert "advertise_internal_ip: true" in once and "node_ip: 192.168.1.23" in once
    subprocess.run(["bash", script, str(f)], check=True)
    assert f.read_text() == once  # safe to run again


def test_livekit_migration_leaves_current_template_alone(tmp_path):
    f = tmp_path / "livekit.yaml"
    tpl = open(os.path.join(DEVICE, "livekit", "livekit.yaml.tpl")).read()
    f.write_text(tpl)
    subprocess.run(["bash", os.path.join(DEVICE, "provisioning", "migrate-livekit.sh"), str(f)], check=True)
    assert f.read_text() == tpl


def test_sysctl_buffers():
    conf = open(os.path.join(HERE, "90-vipcon-net.conf")).read()
    vals = dict(re.findall(r"^([\w.]+) = (\d+)$", conf, re.M))
    assert int(vals["net.core.rmem_max"]) >= 5 * 1024 * 1024 and int(vals["net.core.wmem_max"]) >= 5 * 1024 * 1024
