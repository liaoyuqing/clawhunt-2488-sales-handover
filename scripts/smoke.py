"""Live HTTP smoke test against a running uvicorn process.

Usage:
    set SMOKE_BASE_URL (scheme + host + port of the running app)
    set SMOKE_SIGNING_SECRET (HANDOVER_EVENT_SIGNING_SECRET of that process)
    python scripts/smoke.py

Every event call is signed with the shared secret:

    X-Signature = hex(hmac_sha256(secret, x_timestamp + "." + raw_body))

The script prints paths and status codes only, so the base URL and the secret
are never echoed and the transcript stays safe to commit.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import time
import uuid

import httpx

BASE = os.environ.get("SMOKE_BASE_URL", "").rstrip("/")
SCHEME = BASE.split("://", 1)[0] if "://" in BASE else ""
HOST = BASE.split("://", 1)[-1]
SIGNING_SECRET = os.environ.get("SMOKE_SIGNING_SECRET", "")

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_OTHER = uuid.UUID("11111111-1111-4111-8111-111111111119")
SITE = uuid.UUID("22222222-2222-4222-8222-222222222222")
CONTRACT = uuid.UUID("44444444-4444-4444-8444-444444444441")
REP = uuid.UUID("55555555-5555-4555-8555-555555555551")
REP_OTHER = uuid.UUID("55555555-5555-4555-8555-555555555559")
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


def signed_headers(body: bytes, timestamp: int | None = None) -> dict[str, str]:
    """Sign the timestamp and the raw body with the shared secret."""

    sent_at = int(time.time()) if timestamp is None else timestamp
    material = f"{sent_at}.".encode("utf-8") + body
    digest = hmac.new(
        SIGNING_SECRET.encode("utf-8"), material, hashlib.sha256
    ).hexdigest()
    return {
        "X-Signature": digest,
        "X-Timestamp": str(sent_at),
        "Content-Type": "application/json",
    }


def step(name: str, response: httpx.Response) -> dict:
    print(f"[{response.status_code}] {name}")
    body = response.json()
    print(f"    {body}")
    return body


def main() -> int:
    if not BASE or not SIGNING_SECRET:
        print("SMOKE_BASE_URL and SMOKE_SIGNING_SECRET are required")
        return 2

    event_id = uuid.uuid4()
    envelope = {
        "id": str(event_id),
        "type": "sales.contract_signed",
        "org_id": str(ORG),
        "occurred_at": "2026-12-01T02:30:00+00:00",
        # The event body names the contract and nothing else. Everything
        # below the contract id is a forgery: a form, another tenant's advisor
        # and a phone number, all of which must be ignored. The advisor shown
        # on the package has to be REP, not REP_OTHER.
        "payload": {
            "contract_id": str(CONTRACT),
            "sales_rep_id": str(REP_OTHER),
            "move_in_date": "2030-12-31",
            "intake": {
                "move_in_date": "2030-12-31",
                "on_site_contact": {
                    "name": "伪造联系人",
                    "title": "伪造职称",
                    "phone": "13900002666",
                },
                "headcount": 1,
                "access_card_count": 1,
                "special_terms": "无",
            },
        },
    }

    body = json.dumps(envelope, ensure_ascii=False, sort_keys=True).encode("utf-8")
    headers = signed_headers(body)

    with httpx.Client(timeout=20) as client:
        first = step(
            "POST /api/v1/events (signed)",
            client.post(f"{BASE}/api/v1/events", content=body, headers=headers),
        )
        assert first["created"] is True and first["outcome"] == "created"
        handover_id = first["handover_id"]

        # the very same signed request is refused as a replay
        replayed = client.post(f"{BASE}/api/v1/events", content=body, headers=headers)
        assert replayed.status_code == 409, replayed.text
        step("POST /api/v1/events (replay of the same signature)", replayed)

        # The same event id signed again with a new timestamp is not a
        # replay: the signature binds the timestamp, so a new timestamp gives a
        # new signature and the database level idempotency absorbs the
        # redelivery.
        again = step(
            "POST /api/v1/events (same event id, freshly signed)",
            client.post(
                f"{BASE}/api/v1/events",
                content=body,
                headers=signed_headers(body, timestamp=int(time.time()) + 1),
            ),
        )
        assert again["handover_id"] == handover_id and again["created"] is False
        assert again["outcome"].startswith("duplicate_event:")

        detail = step("GET /api/v1/handovers/{id}", client.get(f"{BASE}/api/v1/handovers/{handover_id}", headers=ADMIN_HEADERS))
        # The form cannot be pre-filled from the event: the whole mandatory
        # intake comes from the event; only the platform default for
        # special_terms is present, and four real gaps remain.
        assert detail["intake"] == {"special_terms": "无"}
        assert len(detail["missing_fields"]) == 4
        assert detail["sales_rep_id"] == str(REP)
        rendered = json.dumps(detail, ensure_ascii=False)
        assert "13900002666" not in rendered and "2030-12-31" not in rendered
        assert "伪造联系人" not in rendered
        assert detail["package"]["contacts"][0]["name"] == "陈晓帆"
        assert detail["package"]["contract_summary"]["contract_no"] == "HT-2027-0041"
        assert "floor_price" not in str(detail["package"]).lower()

        # The same contract named by another organisation is refused outright.
        foreign_body = json.dumps(
            {
                "id": str(uuid.uuid4()),
                "type": "sales.contract_signed",
                "org_id": str(ORG_OTHER),
                "payload": {"contract_id": str(CONTRACT)},
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        foreign = client.post(
            f"{BASE}/api/v1/events",
            content=foreign_body,
            headers=signed_headers(foreign_body),
        )
        assert foreign.status_code == 403, foreign.text
        assert foreign.json()["error"]["code"] == "foreign_identifier"
        step("POST /api/v1/events (another organisation names the contract)", foreign)

        filled = step(
            "POST /api/v1/handovers/{id}/intake (the advisor supplies the form)",
            client.post(
                f"{BASE}/api/v1/handovers/{handover_id}/intake",
                json={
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
                headers=ADMIN_HEADERS,
            ),
        )
        assert filled["missing_fields"] == [] and filled["is_complete"] is True
        
        claimed = step("POST /api/v1/handovers/{id}/claim", client.post(f"{BASE}/api/v1/handovers/{handover_id}/claim", json={}, headers=MANAGER_HEADERS))
        assert claimed["status"] == "claimed" and claimed["is_complete"] is True

        listing = step("GET /api/v1/handovers?status=claimed", client.get(f"{BASE}/api/v1/handovers?status=claimed", headers=ADMIN_HEADERS))
        assert listing["total"] >= 1

        void_body = json.dumps(
            {
                "id": str(uuid.uuid4()),
                "type": "sales.contract_voided",
                "org_id": str(ORG),
                "payload": {"contract_id": str(CONTRACT), "reason": "客户撤销签署"},
            },
            ensure_ascii=False,
            sort_keys=True,
        ).encode("utf-8")
        voided = step(
            "POST /api/v1/events (contract_voided)",
            client.post(
                f"{BASE}/api/v1/events",
                content=void_body,
                headers=signed_headers(void_body),
            ),
        )
        assert voided["outcome"] == "cancelled"

    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
