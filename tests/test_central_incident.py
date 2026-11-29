"""Pi1's entry point: gateway + relayed V3 update + closing the port when a slot was found tampered with."""
import json
import sys

import pytest

from capstone_ota import central_incident
from capstone_ota.cluster import ClusterDevice
from test_bundle import keys, payload  # noqa: F401
from test_device import serving
from test_device_repair import VERIFIER, served  # noqa: F401

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]

# Call 1 is V3's trial: it plants a file in slot A (the open maintenance port) and reports failure.
# The write-protected backup is left alone, so Pi2 can rebuild the slot by itself.
TAMPER_SLOT_ONLY = (
    "import sys, json, pathlib\n"
    "counter = pathlib.Path(sys.argv[1])\n"
    "n = int(counter.read_text()) if counter.exists() else 0\n"
    "counter.write_text(str(n + 1))\n"
    "if n == 1:\n"
    "    (pathlib.Path(sys.argv[2]) / 'slots/A/planted.txt').write_text('planted')\n"
    "print(json.dumps({'passed': n != 1}))\n"
)


@pytest.fixture(autouse=True)
def local_ssh(tmp_path, monkeypatch):
    """'ssh' runs the remote command locally."""
    shim_dir = tmp_path / "local-transport"
    shim_dir.mkdir()
    shim = shim_dir / "ssh"
    shim.write_text('#!/usr/bin/env python3\nimport os,sys\nos.execv("/bin/sh",["sh","-c",sys.argv[-1]])\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim_dir}:{__import__('os').environ['PATH']}")


def _argv(tmp_path, url, keys, device, check):
    target = {"host": "local-pi2", "checkout": str(ROOT), "python": sys.executable, "root": str(device.root),
              "public_key": str(keys[1]), "check_command": check, "application": "ivi"}
    (tmp_path / "target.json").write_text(json.dumps(target))
    return ["--target", str(tmp_path / "target.json"), "--release-url", url + "/v3",
            "--release-public-key", str(keys[1]), "--listen", "127.0.0.1:0", "--upstream", "127.0.0.1:9",
            "--gateway-log", str(tmp_path / "gateway.jsonl"), "--result-out", str(tmp_path / "result.json"),
            "--linger", "0"]


def _run(tmp_path, served, keys, script):
    root, counter = tmp_path / "device", tmp_path / "calls"
    verifier = [sys.executable, "-c", script, str(counter), str(root)]
    device = ClusterDevice(root, verifier_command=verifier)
    with serving(served) as url:
        device.update(url + "/v2", public_key=keys[1])
        code = central_incident.main(_argv(tmp_path, url, keys, device, verifier))
    return code, json.loads((tmp_path / "result.json").read_text())


def test_a_tampered_slot_is_rebuilt_by_pi2_and_pi1_closes_the_port(tmp_path, served, keys):
    code, result = _run(tmp_path, served, keys, TAMPER_SLOT_ONLY)
    assert code == 0
    assert result["update"]["result"] == "rolled_back" and result["update"]["restored_from_backup"] is True
    assert result["response"] == {"action": "port_closed", "restored": True}
    assert result["gateway"]["open"] is False


def test_with_the_backup_ruined_too_pi1_closes_the_port_and_asks_for_maintenance(tmp_path, served, keys):
    code, result = _run(tmp_path, served, keys, VERIFIER)
    assert result["update"]["result"] == "recovery_failed"
    assert result["response"]["action"] == "maintenance_required"
    assert result["gateway"]["open"] is False


def test_healthy_update_leaves_the_port_open(tmp_path, served, keys):
    root = tmp_path / "device"
    device = ClusterDevice(root)
    with serving(served) as url:
        device.update(url + "/v2", public_key=keys[1])
        code = central_incident.main(_argv(tmp_path, url, keys, device, [sys.executable, "-c", "print('{\"passed\": true}')"]))
    assert code == 0
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["response"] == {"action": "none"} and result["gateway"]["open"] is True
