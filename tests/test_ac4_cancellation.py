"""AC4: a voided contract cancels its handover and keeps the record intact."""

from __future__ import annotations

import uuid

from helpers import (
    ADMIN,
    COMPLETE_INTAKE,
    CONTRACT_A,
    MANAGER_A,
    create_handover,
    headers,
    post_event,
    void_event,
)


def load(client, handover_id, actor_headers=None):
    response = client.get(
        f"/api/v1/handovers/{handover_id}",
        headers=actor_headers or headers(),
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_void_after_signing_cancels_the_handover(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    before = load(client, handover_id)

    response = post_event(client, void_event(reason="客户撤销签署"))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "cancelled"
    assert body["handover_id"] == handover_id

    after = load(client, handover_id)
    assert after["status"] == "cancelled"
    assert after["cancel_reason"].startswith("contract_voided")
    assert "客户撤销签署" in after["cancel_reason"]
    assert after["cancelled_at"] is not None
    assert after["is_complete"] is False
    # the package snapshot itself is preserved for the audit trail
    assert after["package"]["generated_at"] == before["package"]["generated_at"]
    assert after["package"]["company"]["company_name"] == "示例智造（虚构）有限公司"


def test_void_before_signature_is_a_no_op(client):
    response = post_event(client, void_event())
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "no_handover"
    assert response.json()["handover_id"] is None


def test_repeated_void_is_idempotent(client):
    handover_id = create_handover(client)
    assert post_event(client, void_event()).json()["outcome"] == "cancelled"

    again = post_event(client, void_event())
    assert again.status_code == 200
    assert again.json()["outcome"] == "already_cancelled"
    assert load(client, handover_id)["status"] == "cancelled"


def test_cancelled_handover_cannot_be_claimed_or_supplemented(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    post_event(client, void_event())

    claim = client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json={},
        headers=headers(MANAGER_A, "member_manager"),
    )
    assert claim.status_code == 409, claim.text
    assert claim.json()["error"]["code"] == "invalid_transition"

    intake = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"headcount": 20},
        headers=headers(),
    )
    assert intake.status_code == 409, intake.text


def test_manual_cancel_requires_a_sales_admin(client):
    handover_id = create_handover(client)

    denied = client.post(
        f"/api/v1/handovers/{handover_id}/cancel",
        json={"reason": "重复建档"},
        headers=headers(MANAGER_A, "member_manager"),
    )
    assert denied.status_code == 403, denied.text

    allowed = client.post(
        f"/api/v1/handovers/{handover_id}/cancel",
        json={"reason": "重复建档"},
        headers=headers(ADMIN, "sales_admin"),
    )
    assert allowed.status_code == 200, allowed.text
    body = allowed.json()
    assert body["status"] == "cancelled"
    assert body["cancel_reason"] == "manual_cancel: 重复建档"


def test_cancelled_handover_still_appears_in_the_list(client):
    handover_id = create_handover(client)
    post_event(client, void_event())

    listing = client.get(
        "/api/v1/handovers?status=cancelled", headers=headers()
    )
    assert listing.status_code == 200, listing.text
    ids = [item["id"] for item in listing.json()["items"]]
    assert handover_id in ids


def test_void_event_for_a_different_contract_leaves_this_one_alone(client):
    handover_id = create_handover(client)
    other = void_event(contract_id=uuid.UUID("44444444-4444-4444-8444-444444444499"))
    assert post_event(client, other).json()["outcome"] == "no_handover"
    assert load(client, handover_id)["status"] == "pending_claim"
