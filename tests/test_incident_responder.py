"""Pi1's reaction to Pi2's answer: a tampered slot (rebuilt by itself or not) closes the diagnostic gate at once."""
import threading

import pytest

from capstone_ota.debug_port import DebugPortServer
from capstone_ota.gateway import DiagnosticGateway
from capstone_ota.incident_responder import IncidentResponder


@pytest.fixture
def gateway(tmp_path):
    root = tmp_path / "device"
    root.mkdir()
    upstream = DebugPortServer(("127.0.0.1", 0), root)
    gate = DiagnosticGateway(("127.0.0.1", 0), upstream.server_address, tmp_path / "gateway.jsonl")
    for server in (upstream, gate):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield gate
    for server in (gate, upstream):
        server.shutdown()
        server.server_close()


def test_a_slot_rebuilt_from_the_backup_closes_the_port_and_needs_no_one(gateway):
    answer = IncidentResponder(gateway).handle({"result": "rolled_back", "version": "2.0.0", "restored_from_backup": True})
    assert answer["action"] == "port_closed"
    assert answer["restored"] is True
    assert gateway.is_open is False
    assert [e["event"] for e in gateway.log_tail() if e["event"].startswith("tamper")] == ["tamper_detected"]


def test_an_unrepairable_slot_closes_the_port_and_asks_for_maintenance(gateway):
    answer = IncidentResponder(gateway).handle({"result": "recovery_failed", "version": "2.0.0"})
    assert answer["action"] == "maintenance_required"
    assert answer["restored"] is False
    assert gateway.is_open is False


def test_a_committed_update_with_a_repaired_old_slot_closes_the_port_too(gateway):
    answer = IncidentResponder(gateway).handle({"result": "committed", "version": "3.0.0", "restored_from_backup": True})
    assert answer["action"] == "port_closed"
    assert gateway.is_open is False


def test_a_normal_result_leaves_the_port_alone(gateway):
    for result in ({"result": "committed", "version": "3.0.0"},
                   {"result": "rolled_back", "version": "2.0.0", "restored_from_backup": False}):
        assert IncidentResponder(gateway).handle(result) == {"action": "none"}
    assert gateway.is_open is True
