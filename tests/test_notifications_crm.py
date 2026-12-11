"""Notification ledger and CRM sync port behaviour."""

from __future__ import annotations

from sqlalchemy import select

from helpers import (
    COMPLETE_INTAKE,
    MANAGER_A,
    SITE_A,
    create_handover,
    headers,
    post_event,
    signed_event,
    supplement,
)
from handover.models import HandoverNotification, SalesHandover


def templates(session):
    rows = session.execute(select(HandoverNotification)).scalars().all()
    return [(row.audience, row.template) for row in rows]


def test_incomplete_creation_notifies_advisor_and_manager_group(client, session):
    create_handover(client)
    assert templates(session) == [
        ("sales_rep", "handover.missing_fields"),
        ("member_manager_group", "handover.created"),
    ]


def test_creation_always_notifies_the_advisor_the_event_carries_no_form(client, session):
    """The event cannot prefill the form, so creation always has a gap to report."""

    handover_id = create_handover(client)
    assert templates(session) == [
        ("sales_rep", "handover.missing_fields"),
        ("member_manager_group", "handover.created"),
    ]

    supplement(client, handover_id, COMPLETE_INTAKE)
    # The gap is closed, but nothing new is announced: the handover itself is
    # not complete until a member manager claims it.
    assert templates(session) == [
        ("sales_rep", "handover.missing_fields"),
        ("member_manager_group", "handover.created"),
    ]


def test_returning_notifies_the_advisor_and_reopening_notifies_the_group(client, session):
    handover_id = create_handover(client, intake=COMPLETE_INTAKE)

    returned = client.post(
        f"/api/v1/handovers/{handover_id}/return",
        json={"reason": "门禁卡数量与花名册不一致"},
        headers=headers(MANAGER_A, "member_manager", sites=(SITE_A,)),
    )
    assert returned.status_code == 200, returned.text
    assert templates(session)[-1] == ("sales_rep", "handover.returned_for_info")

    reopened = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"access_card_count": 32},
        headers=headers(),
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["status"] == "pending_claim"
    assert templates(session)[-1] == ("member_manager_group", "handover.ready_to_claim")


def test_crm_is_synced_on_creation(client, session, crm_client):
    create_handover(client)
    row = session.execute(select(SalesHandover)).scalar_one()
    assert row.crm_sync_status == "synced"
    assert row.crm_synced_at is not None
    assert crm_client.calls and crm_client.calls[0]["contract_id"] == str(row.contract_id)


def test_crm_failure_is_recorded_without_blocking_the_handover(client, session, crm_client):
    crm_client.mode = "fail"
    response = post_event(client, signed_event())
    assert response.status_code == 201, response.text

    row = session.execute(select(SalesHandover)).scalar_one()
    assert row.crm_sync_status == "failed"
    assert row.crm_sync_error
    assert row.status == "pending_claim"


def test_crm_retry_can_flip_a_failed_handover_to_synced(client, session, crm_client):
    crm_client.mode = "fail"
    crm_client.calls.clear()
    handover_id = create_handover(client)
    assert session.execute(select(SalesHandover)).scalar_one().crm_sync_status == "failed"

    crm_client.mode = "ok"
    retry = client.post(
        f"/api/v1/handovers/{handover_id}/crm-sync",
        headers=headers(),
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["crm_sync_status"] == "synced"
    assert retry.json()["crm_synced_at"] is not None


def test_crm_retry_requires_an_authorised_role(client):
    handover_id = create_handover(client)
    denied = client.post(
        f"/api/v1/handovers/{handover_id}/crm-sync",
        headers=headers(role="sales_rep"),
    )
    assert denied.status_code == 403, denied.text
