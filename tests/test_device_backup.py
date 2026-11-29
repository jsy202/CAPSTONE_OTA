"""Poster scenario: a read-only backup slot lets the device repair a tampered slot by itself."""
import os
import stat
from pathlib import Path

import pytest

from test_device import serving, device_type, releases, keys, payload, SimulatedPowerLoss  # noqa: F401
from capstone_ota.bundle import tree_hash


def tamper(device, slot="A"):
    target = device.root / "slots" / slot / "bin/app"
    target.write_bytes(target.read_bytes() + b"\n# planted via the debug port\n")


def test_update_keeps_the_previous_release_in_a_write_protected_backup(device_type, releases, keys, tmp_path):
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v1", public_key=keys[1])
        assert not (device.root / "slots/backup").exists()      # nothing to back up before a second release
        device.update(url + "/v2")
    backup = device.root / "slots/backup"
    assert (backup / "bin/app").read_bytes() == (device.root / "slots/A/bin/app").read_bytes()
    assert not os.access(backup / "bin/app", os.W_OK) or os.geteuid() == 0
    assert stat.S_IMODE((backup / "bin/app").stat().st_mode) & 0o222 == 0
    assert device.status()["backup_version"] == "1.0.0"


def test_rollback_repairs_a_tampered_slot_from_the_backup(device_type, releases, keys, tmp_path, monkeypatch):
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v1", public_key=keys[1])
        calls = []

        def hostile_check(slot):
            calls.append(slot)
            if slot == "B":                    # the trial runs; meanwhile the attacker rewrites slot A
                tamper(device, "A")
                return False
            return True
        monkeypatch.setattr(device, "_check", hostile_check)
        result = device.update(url + "/v2")
    assert result["result"] == "rolled_back"
    assert result["version"] == "1.0.0"
    assert result["active_slot"] == "A"
    assert result["restored_from_backup"] is True
    assert b"planted" not in (device.root / "slots/A/bin/app").read_bytes()


def test_a_tampered_backup_is_never_used(device_type, releases, keys, tmp_path, monkeypatch):
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v1", public_key=keys[1])

        def hostile_check(slot):
            if slot == "B":
                tamper(device, "A")
                backup = device.root / "slots/backup/bin/app"
                backup.chmod(0o755)
                backup.write_bytes(backup.read_bytes() + b"\n# also planted\n")
                return False
            return True
        monkeypatch.setattr(device, "_check", hostile_check)
        with pytest.raises(ValueError, match="recovery"):
            device.update(url + "/v2")
    assert device.status()["result"] == "recovery_failed"


def test_commit_notices_a_tampered_old_slot_and_repairs_it_while_keeping_the_new_version(
        device_type, releases, keys, tmp_path, monkeypatch):
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v1", public_key=keys[1])

        def hostile_check(slot):
            if slot == "B":
                tamper(device, "A")
            return True                          # the new version itself is healthy
        monkeypatch.setattr(device, "_check", hostile_check)
        result = device.update(url + "/v2")
        assert result["result"] == "committed"
        assert result["version"] == "1.1.0"
        assert result["active_slot"] == "B"
        assert result["restored_from_backup"] is True
        assert b"planted" not in (device.root / "slots/A/bin/app").read_bytes()
        with pytest.raises(ValueError, match="floor|newer"):
            device.update(url + "/v1")           # signed but older: refused by the version policy
    assert device.status()["version"] == "1.1.0"


def test_a_clean_commit_reports_no_repair(device_type, releases, keys, tmp_path):
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v1", public_key=keys[1])
        result = device.update(url + "/v2")
    assert result["restored_from_backup"] is False


def test_finding_a_tampered_slot_closes_the_debug_port_on_pi2_itself(device_type, releases, keys, tmp_path, monkeypatch):
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v1", public_key=keys[1])
        assert not (device.root / "debug_port.closed").exists()

        def hostile_check(slot):
            if slot == "B":
                tamper(device, "A")
                return False
            return True
        monkeypatch.setattr(device, "_check", hostile_check)
        device.update(url + "/v2")
    assert (device.root / "debug_port.closed").exists()
    assert device.status()["port_blocked"] is True


def test_a_closed_debug_port_refuses_every_push(tmp_path, payload, keys):
    import threading
    from capstone_ota.bundle import pack
    from capstone_ota.debug_port import DebugPortServer, push
    root = tmp_path / "device"
    root.mkdir()
    pack(payload, tmp_path / "rel", "1.0.0", 1, keys[0])
    server = DebugPortServer(("127.0.0.1", 0), root)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        archive = tmp_path / "rel/app.tar.gz"
        assert push("127.0.0.1", server.server_address[1], "A", archive) == "OK"
        (root / "debug_port.closed").write_text("tampered slot found")
        assert push("127.0.0.1", server.server_address[1], "B", archive).startswith("ERROR debug port closed")
        assert not (root / "slots/B").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_the_progress_timeline_carries_the_repair_and_the_port_block(device_type, releases, keys, tmp_path, monkeypatch):
    import json
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v1", public_key=keys[1])
        monkeypatch.setattr(device, "_check", lambda slot: (tamper(device, "A") or False) if slot == "B" else True)
        device.update(url + "/v2")
    rows = json.loads((device.root / "progress.json").read_text())["timeline"]
    flagged = [row["stage"] for row in rows if row.get("restored_from_backup") and row.get("port_blocked")]
    assert flagged and flagged[-1] == "rolled_back"


def test_a_refused_old_release_is_never_announced_as_the_candidate(device_type, releases, keys, tmp_path):
    """The screen shows 'update started' from the candidate version: a release the version policy refuses must not set it."""
    import json
    device = device_type(tmp_path / "device")
    with serving(releases) as url:
        device.update(url + "/v2", public_key=keys[1])
        with pytest.raises(ValueError, match="floor|newer"):
            device.update(url + "/v1")
    progress = json.loads((device.root / "progress.json").read_text())
    assert all(row.get("candidate") is None for row in progress["timeline"]), progress["timeline"]
    assert progress.get("candidate") is None
