"""Live HTTP smoke test against a running uvicorn process.

Usage:
    set SMOKE_BASE_URL (scheme + host + port of the running app)
    set SMOKE_SERVICE_TOKEN (HANDOVER_EVENT_TOKEN of that process)
    python scripts/smoke.py

The script prints paths and status codes only; the base URL is never echoed so
the transcript is safe to commit.
"""

from __future__ import annotations

import os
import sys
import uuid

import httpx

BASE = os.environ.get("SMOKE_BASE_URL", "").rstrip("/")
SCHEME = BASE.split("://", 1)[0] if "://" in BASE else ""
HOST = BASE.split("://", 1)[-1]
SERVICE_TOKEN = os.environ.get("SMOKE_SERVICE_TOKEN", "")

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE = uuid.UUID("22222222-2222-4222-8222-222222222222")
LEAD = uuid.UUID("33333333-3333-4333-8333-333333333331")
CONTRACT = uuid.UUID("44444444-4444-4444-8444-444444444441")
REP = uuid.UUID("55555555-5555-4555-8555-555555555551")
MANAGER = uuid.UUID("66666666-6666-4666-8666-666666666661")

ADMIN_HEADERS = {
    "X-Actor-Id": "77777777-7777-4777-8777-777777777771",
    "X-Actor-Role": "sales_admin",
    "X-Org-Id": str(ORG),
    "X-Site-Ids": str(SITE),
}
MANAGER_HEADERS = {
    "X-Actor-Id": str(MANAGER),
    "X-Actor-Role": "member_manager",
    "X-Org-Id": str(ORG),
    "X-Site-Ids": str(SITE),
}


def step(name: str, response: httpx.Response) -> dict:
    print(f"[{response.status_code}] {name}")
    body = response.json()
    print(f"    {body}")
    return body


def main() -> int:
    if not BASE or not SERVICE_TOKEN:
        print("SMOKE_BASE_URL and SMOKE_SERVICE_TOKEN are required")
        return 2

    headers = {"X-Service-Token": SERVICE_TOKEN}
    event_id = uuid.uuid4()
    envelope = {
        "id": str(event_id),
        "type": "sales.contract_signed",
        "org_id": str(ORG),
        "occurred_at": "2026-12-01T02:30:00+00:00",
        "payload": {
            "contract_id": str(CONTRACT),
            "lead_id": str(LEAD),
            "site_id": str(SITE),
            "sales_rep_id": str(REP),
            "intake": {
                "move_in_date": "2027-01-05",
                "on_site_contact": {
                    "name": "陈晓帆",
                    "title": "行政经理",
                    "phone": "13900001001",
                },
                "headcount": 36,
                "access_card_count": 30,
                "special_terms": "无",
            },
        },
    }

    with httpx.Client(timeout=20) as client:
        first = step("POST /api/v1/events (signed)", client.post(f"{BASE}/api/v1/events", json=envelope, headers=headers))
        assert first["created"] is True and first["outcome"] == "created"
        handover_id = first["handover_id"]

        again = step("POST /api/v1/events (replay)", client.post(f"{BASE}/api/v1/events", json=envelope, headers=headers))
        assert again["handover_id"] == handover_id and again["created"] is False

        detail = step("GET /api/v1/handovers/{id}", client.get(f"{BASE}/api/v1/handovers/{handover_id}", headers=ADMIN_HEADERS))
        assert detail["missing_fields"] == []
        assert detail["package"]["contract_summary"]["contract_no"] == "HT-2027-0041"
        assert "floor_price" not in str(detail["package"]).lower()

        claimed = step("POST /api/v1/handovers/{id}/claim", client.post(f"{BASE}/api/v1/handovers/{handover_id}/claim", json={}, headers=MANAGER_HEADERS))
        assert claimed["status"] == "claimed" and claimed["is_complete"] is True

        listing = step("GET /api/v1/handovers?status=claimed", client.get(f"{BASE}/api/v1/handovers?status=claimed", headers=ADMIN_HEADERS))
        assert listing["total"] >= 1

        voided = step("POST /api/v1/events (contract_voided)", client.post(
            f"{BASE}/api/v1/events",
            json={
                "id": str(uuid.uuid4()),
                "type": "sales.contract_voided",
                "org_id": str(ORG),
                "payload": {"contract_id": str(CONTRACT), "reason": "客户撤销签署"},
            },
            headers=headers,
        ))
        assert voided["outcome"] == "cancelled"

    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
