"""CRM hand-off port; the shipped stub can be forced to fail for tests."""

from __future__ import annotations

from typing import Any, Protocol

from .errors import CrmSyncError


class CrmClient(Protocol):
    def upsert_handover(self, record: dict[str, Any]) -> str:
        """Push a handover into CRM; return the remote record id."""
        ...


class StubCrmClient:
    """Deterministic stub: records nothing remotely, returns a fake id."""

    def __init__(self, mode: str = "ok") -> None:
        if mode not in ("ok", "fail"):
            raise ValueError("CRM stub mode must be ok or fail")
        self.mode = mode
        self.calls: list[dict[str, Any]] = []

    def upsert_handover(self, record: dict[str, Any]) -> str:
        self.calls.append(record)
        if self.mode == "fail":
            raise CrmSyncError("stub CRM rejected the handover")
        return f"crm-{record.get('contract_id', 'unknown')}"
