"""Status machine: claim, return, supplement and list scoping."""

from __future__ import annotations

from helpers import (
    ADMIN,
    COMPLETE_INTAKE,
    CONTRACT_B,
    LEAD_B,
    MANAGER_A,
    MANAGER_B,
    ORG_OTHER,
    REP_A,
    REP_B,
    SITE_A,
    SITE_B,
    create_handover,
    headers,
    signed_event,
    post_event,
)


def claim(client, handover_id, actor=MANAGER_A, target=None):
    body = {} if target is None else {"target_member_manager_id": str(target)}
    return client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json=body,
        headers=headers(actor, "member_manager", sites=(SITE_A,)),
    )


def test_claim_completes_the_handover_exactly_once(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)

    first = claim(client, handover_id)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["status"] == "claimed"
    assert body["claimed_by"] == str(MANAGER_A)
    assert body["claimed_at"] is not None
    assert body["completed_at"] is not None
    assert body["target_member_manager_id"] == str(MANAGER_A)
    assert body["is_complete"] is True

    again = claim(client, handover_id)
    assert again.status_code == 200, again.text
    assert again.json()["status"] == "claimed"


def test_second_manager_cannot_steal_a_claim(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    assert claim(client, handover_id).status_code == 200

    # the same actor claiming again is idempotent; another manager is a conflict
    again = claim(client, handover_id)
    assert again.status_code == 200

    stolen = client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json={},
        headers=headers(MANAGER_B, "member_manager", sites=(SITE_A,)),
    )
    assert stolen.status_code == 409, stolen.text
    assert stolen.json()["error"]["code"] == "invalid_transition"


def test_claim_assigns_a_different_target_manager(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    body = claim(client, handover_id, target=MANAGER_A).json()
    assert body["target_member_manager_id"] == str(MANAGER_A)


def test_sales_admin_cannot_claim(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json={},
        headers=headers(ADMIN, "sales_admin"),
    )
    assert response.status_code == 403, response.text


def test_manager_without_a_site_grant_is_refused(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json={},
        headers=headers(MANAGER_B, "member_manager", sites=(SITE_B,)),
    )
    assert response.status_code == 403, response.text


def test_claimed_handover_rejects_return_and_intake(client):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)
    assert claim(client, handover_id).status_code == 200

    returned = client.post(
        f"/api/v1/handovers/{handover_id}/return",
        json={"reason": "交接信息有误"},
        headers=headers(MANAGER_A, "member_manager", sites=(SITE_A,)),
    )
    assert returned.status_code == 409, returned.text

    intake = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"headcount": 30},
        headers=headers(),
    )
    assert intake.status_code == 409, intake.text


def test_list_rejects_an_unknown_status(client):
    response = client.get("/api/v1/handovers?status=archived", headers=headers())
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "intake_invalid"


def test_sales_rep_only_sees_their_own_handovers(client):
    create_handover(client, contract_id=CONTRACT_B, lead_id=LEAD_B, sales_rep_id=REP_B)
    create_handover(client)

    mine = client.get(
        "/api/v1/handovers", headers=headers(REP_A, "sales_rep", sites=(SITE_A,))
    )
    assert mine.status_code == 200, mine.text
    assert mine.json()["total"] == 1
    assert mine.json()["items"][0]["sales_rep_id"] == str(REP_A)

    other_rep = client.get(
        "/api/v1/handovers", headers=headers(REP_B, "sales_rep", sites=(SITE_A,))
    )
    assert other_rep.json()["total"] == 1
    assert other_rep.json()["items"][0]["contract_id"] == str(CONTRACT_B)


def test_manager_list_is_scoped_to_granted_sites(client):
    create_handover(client)
    allowed = client.get(
        "/api/v1/handovers",
        headers=headers(MANAGER_A, "member_manager", sites=(SITE_A,)),
    )
    assert allowed.json()["total"] == 1

    denied = client.get(
        "/api/v1/handovers",
        headers=headers(MANAGER_B, "member_manager", sites=(SITE_B,)),
    )
    assert denied.status_code == 200
    assert denied.json()["total"] == 0


def test_list_pagination_is_capped(client, settings):
    create_handover(client)
    response = client.get("/api/v1/handovers?limit=500", headers=headers())
    assert response.status_code == 200, response.text
    assert response.json()["limit"] == settings.max_page_size


def test_cross_org_read_is_not_found(client):
    handover_id = create_handover(client)
    response = client.get(
        f"/api/v1/handovers/{handover_id}", headers=headers(org=ORG_OTHER)
    )
    assert response.status_code == 404, response.text
