"""Fixed synthetic identifiers and request builders shared by the tests."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from handover.signing import sign_body

ORG = uuid.UUID("11111111-1111-4111-8111-111111111111")
ORG_OTHER = uuid.UUID("11111111-1111-4111-8111-111111111119")
SITE_A = uuid.UUID("22222222-2222-4222-8222-222222222222")
SITE_B = uuid.UUID("22222222-2222-4222-8222-222222222223")
LEAD_A = uuid.UUID("33333333-3333-4333-8333-333333333331")
LEAD_B = uuid.UUID("33333333-3333-4333-8333-333333333332")
CONTRACT_A = uuid.UUID("44444444-4444-4444-8444-444444444441")
CONTRACT_B = uuid.UUID("44444444-4444-4444-8444-444444444442")
REP_A = uuid.UUID("55555555-5555-4555-8555-555555555551")
REP_B = uuid.UUID("55555555-5555-4555-8555-555555555552")
MANAGER_A = uuid.UUID("66666666-6666-4666-8666-666666666661")
MANAGER_B = uuid.UUID("66666666-6666-4666-8666-666666666662")
#: Owned by ORG_OTHER: a valid manager and a valid advisor, one tenant over.
MANAGER_OTHER = uuid.UUID("66666666-6666-4666-8666-666666666669")
REP_OTHER = uuid.UUID("55555555-5555-4555-8555-555555555559")
ADMIN = uuid.UUID("77777777-7777-4777-8777-777777777771")

# The event entry point is authenticated with an HMAC signature over the raw
# body. The secret below is the test-only value of HANDOVER_EVENT_SIGNING_SECRET.
SIGNING_SECRET = "test-event-signing-secret"
REPLAY_WINDOW_SECONDS = 300

COMPLETE_INTAKE: dict[str, Any] = {
    "move_in_date": "2027-01-05",
    "on_site_contact": {"name": "陈晓帆", "title": "行政经理", "phone": "13900001001"},
    "headcount": 36,
    "access_card_count": 30,
    "special_terms": "无",
}


def headers(
    actor_id: uuid.UUID = ADMIN,
    role: str = "sales_admin",
    *,
    org: uuid.UUID = ORG,
    sites: tuple[uuid.UUID, ...] = (SITE_A,),
) -> dict[str, str]:
    return {
        "X-Actor-Id": str(actor_id),
        "X-Actor-Role": role,
        "X-Org-Id": str(org),
        "X-Site-Ids": ",".join(str(site) for site in sites),
    }


def service_headers(
    raw_body: bytes,
    signing_key: str = SIGNING_SECRET,
    timestamp: int | None = None,
    signature: str | None = None,
) -> dict[str, str]:
    """Build the signed headers of an event ingestion call.

    The signature covers the exact bytes that are sent, so the body must be
    serialised once and the very same bytes are posted.
    """

    sent_at = int(time.time()) if timestamp is None else timestamp
    digest = (
        sign_body(signing_key, raw_body, sent_at) if signature is None else signature
    )
    return {
        "X-Signature": digest,
        "X-Timestamp": str(sent_at),
        "Content-Type": "application/json",
    }


def event_body(envelope: dict[str, Any]) -> bytes:
    """Serialise an event envelope exactly the way the client will send it."""

    return json.dumps(envelope, ensure_ascii=False, sort_keys=True).encode("utf-8")


def signed_event(
    *,
    event_id: uuid.UUID | None = None,
    contract_id: uuid.UUID = CONTRACT_A,
    org: uuid.UUID = ORG,
    occurred_at: str = "2026-12-01T02:30:00+00:00",
    payload_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """A signed-contract event: the contract id, and nothing else.

    ``payload_extra`` is only used by the tests that prove an extra field is
    ignored or refused; production traffic sends the contract id alone, and
    every business field of the package comes from the module data instead.
    """

    payload: dict[str, Any] = {"contract_id": str(contract_id)}
    if payload_extra:
        payload.update(payload_extra)
    return {
        "id": str(event_id or uuid.uuid4()),
        "type": "sales.contract_signed",
        "org_id": str(org),
        "occurred_at": occurred_at,
        "payload": payload,
    }


def void_event(
    *,
    event_id: uuid.UUID | None = None,
    contract_id: uuid.UUID = CONTRACT_A,
    reason: str = "客户在签署后 24 小时内撤销",
    org: uuid.UUID = ORG,
    event_type: str = "sales.contract_voided",
) -> dict[str, Any]:
    return {
        "id": str(event_id or uuid.uuid4()),
        "type": event_type,
        "org_id": str(org),
        "occurred_at": "2026-12-03T02:00:00+00:00",
        "payload": {
            "contract_id": str(contract_id),
            "reason": reason,
        },
    }


def post_event(
    client,
    envelope: dict[str, Any],
    signing_key: str = SIGNING_SECRET,
    timestamp: int | None = None,
    signature: str | None = None,
):
    body = event_body(envelope)
    return client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signing_key, timestamp, signature),
    )


def supplement(
    client,
    handover_id,
    intake: dict[str, Any],
    *,
    actor: uuid.UUID = ADMIN,
    role: str = "sales_admin",
):
    """Fill in the move-in form; the advisor (or an admin) does this, not the event."""

    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json=intake,
        headers=headers(actor, role),
    )
    assert response.status_code == 200, response.text
    return response.json()


def create_handover(
    client,
    *,
    contract_id: uuid.UUID = CONTRACT_A,
    intake: dict[str, Any] | None = None,
    org: uuid.UUID = ORG,
):
    """Trigger the handover from a signed event, then optionally supplement it."""

    response = post_event(client, signed_event(contract_id=contract_id, org=org))
    assert response.status_code == 201, response.text
    handover_id = response.json()["handover_id"]
    if intake is not None:
        supplement(client, handover_id, intake)
    return handover_id
