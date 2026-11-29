"""Pi1's reaction to Pi2's answer: close the diagnostic gate as soon as a slot was found tampered with.

Pi2 repairs itself (it rebuilds the slot from its write-protected backup), so there is nobody to ask and
nothing to restore from here. Pi1 only shuts the attacker's door and notes what happened.
"""
from __future__ import annotations


class IncidentResponder:
    def __init__(self, gateway):
        self.gateway = gateway

    def handle(self, result: dict) -> dict:
        """`restored_from_backup` (any outcome) or `recovery_failed` means a slot no longer matched its recorded hash."""
        restored = result.get("restored_from_backup") is True
        if not restored and result.get("result") != "recovery_failed":
            return {"action": "none"}
        self._note("tamper_detected", result=result.get("result"), restored=restored)
        self.gateway.close("a slot did not match its recorded hash; the diagnostic port is closed")
        return {"action": "port_closed" if restored else "maintenance_required", "restored": restored}

    def _note(self, event: str, **fields) -> None:
        try:
            self.gateway.record({"event": event, **fields})
        except OSError:
            pass  # display telemetry only
