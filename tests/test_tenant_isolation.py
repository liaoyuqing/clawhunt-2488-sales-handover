"""r8: an event is a trigger, and every identifier it touches is tenant-checked.

The payload is read exactly once, by `_identifiers`, which projects only
`contract_id`; a `sales_rep_id` written on the payload has no reader at all.
The handover's `sales_rep_id` comes only from the contract snapshot, and the
directory must confirm it belongs to the event's organisation. These tests pin
both halves down: the payload value is ignored, and a snapshot value that fails
the directory check refuses the event before anything is written.
"""

from __future__ import annotations

import dataclasses
import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from helpers import (
    COMPLETE_INTAKE,
    CONTRACT_A,
    LEAD_A,
    LEAD_B,
    MANAGER_A,
    MANAGER_OTHER,
    ORG_OTHER,
    REP_A,
    REP_B,
    REP_OTHER,
    SITE_A,
    SITE_B,
    create_handover,
    headers,
    post_event,
    signed_event,
    supplement,
)
from handover.main import create_app
from handover.models import HandoverEvent, SalesHandover
from handover.ports import FixtureDirectory

REQUIRED = [
    "move_in_date",
    "on_site_contact",
    "headcount",
    "access_card_count",
]


def rows(session, model) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


def fetch(client, handover_id):
    response = client.get(f"/api/v1/handovers/{handover_id}", headers=headers())
    assert response.status_code == 200, response.text
    return response.json()


def scoped_client(settings, crm_client, directory) -> TestClient:
    return TestClient(create_app(settings, directory=directory, crm_client=crm_client))


class ForeignAdvisorDirectory(FixtureDirectory):
    """The contract record points at an advisor another tenant owns."""

    def get_contract(self, org_id, contract_id):
        snapshot = super().get_contract(org_id, contract_id)
        if snapshot is None or contract_id != CONTRACT_A:
            return snapshot
        return dataclasses.replace(snapshot, sales_rep_id=REP_OTHER)


class UnknownContractDirectory(FixtureDirectory):
    """A contract service that does not know the id at all."""

    def get_contract(self, org_id, contract_id):
        return None


class UnknownAdvisorDirectory(FixtureDirectory):
    """The contract names an advisor that is missing from the directory."""

    def get_contract(self, org_id, contract_id):
        snapshot = super().get_contract(org_id, contract_id)
        if snapshot is None or contract_id != CONTRACT_A:
            return snapshot
        return dataclasses.replace(snapshot, sales_rep_id=uuid.uuid4())


def test_business_fields_on_the_event_never_reach_the_package(client, session):
    """The payload may say anything; only the contract id is read.

    A sender that puts the move-in form, a phone number, a company profile or
    even another lead/site/advisor on the event must not be able to prefill the
    handover: those values come from the directory, keyed by the contract. The
    forged `sales_rep_id` has no reader, so the stored column must still be the
    contract's advisor.
    """

    forged = {
        "lead_id": str(LEAD_B),
        "site_id": str(SITE_B),
        "sales_rep_id": str(REP_B),
        "intake": COMPLETE_INTAKE,
        "move_in_date": "2030-12-31",
        "on_site_contact": {"name": "入侵者", "title": "行政经理", "phone": "13900002666"},
        "company": {"company_name": "伪造企业（虚构）有限公司"},
        "special_terms": "底价 1 元",
    }
    response = post_event(client, signed_event(payload_extra=forged))
    assert response.status_code == 201, response.text
    handover_id = response.json()["handover_id"]

    body = fetch(client, handover_id)
    # the form starts empty, in the canonical order
    assert body["missing_fields"] == REQUIRED
    # nothing from the payload, only the platform default for special_terms
    assert body["intake"] == {"special_terms": "无"}
    # the routing identifiers are the contract's, not the payload's
    assert body["lead_id"] == str(LEAD_A)
    assert body["site_id"] == str(SITE_A)
    assert body["sales_rep_id"] == str(REP_A)

    # DB-level proof: the stored column is the snapshot's advisor, never REP_B
    stored = session.execute(select(SalesHandover)).scalar_one()
    assert stored.sales_rep_id == REP_A
    assert stored.sales_rep_id != REP_B
    assert str(REP_B) not in json.dumps(body, ensure_ascii=False)

    dumped = json.dumps(body["package"], ensure_ascii=False)
    for leaked in ("13900002666", "2030-12-31", "伪造企业", "底价", "入侵者"):
        assert leaked not in dumped

    # the contact phone is the one the contact module holds, and it still opens
    phone = client.get(
        f"/api/v1/handovers/{handover_id}/contacts/0/phone", headers=headers()
    )
    assert phone.status_code == 200, phone.text
    assert phone.json()["phone"] == "13900001001"

    # a real supplement is the only way in; the other gaps stay missing
    body = supplement(client, handover_id, {"move_in_date": "2027-01-05"})
    assert body["missing_fields"] == [
        "on_site_contact",
        "headcount",
        "access_card_count",
    ]
    assert body["intake"]["move_in_date"] == "2027-01-05"
    assert "2030-12-31" not in json.dumps(body["intake"])


def test_a_foreign_advisor_is_refused_before_anything_is_written(
    settings, crm_client, session
):
    """The contract resolves to an advisor of another tenant: refuse the event.

    The guard runs before the inbox row is written, so neither the handover nor
    the audit row can exist afterwards.
    """

    directory = ForeignAdvisorDirectory(settings.fixture_dir)
    with scoped_client(settings, crm_client, directory) as scoped:
        response = post_event(scoped, signed_event())

    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "foreign_identifier"
    assert error["details"]["field"] == "sales_rep_id"
    assert error["details"]["identifier"] == str(REP_OTHER)

    assert rows(session, SalesHandover) == 0
    assert rows(session, HandoverEvent) == 0


def test_an_advisor_missing_from_the_directory_is_refused(
    settings, crm_client, session
):
    """A snapshot advisor the directory cannot confirm is a 403, not a row."""

    directory = UnknownAdvisorDirectory(settings.fixture_dir)
    with scoped_client(settings, crm_client, directory) as scoped:
        response = post_event(scoped, signed_event())

    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "foreign_identifier"
    assert error["details"]["field"] == "sales_rep_id"
    assert rows(session, SalesHandover) == 0
    assert rows(session, HandoverEvent) == 0


def test_a_foreign_member_manager_cannot_be_attached_at_claim(client):
    """A claim may name another manager, but not one from another tenant."""

    handover_id = create_handover(client, intake=COMPLETE_INTAKE)

    response = client.post(
        f"/api/v1/handovers/{handover_id}/claim",
        json={"target_member_manager_id": str(MANAGER_OTHER)},
        headers=headers(MANAGER_A, "member_manager", sites=(SITE_A,)),
    )
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "foreign_identifier"
    assert error["details"]["field"] == "target_member_manager_id"

    body = fetch(client, handover_id)
    assert body["status"] == "pending_claim"
    assert body["target_member_manager_id"] is None
    assert body["claimed_by"] is None
    assert body["completed_at"] is None


def test_an_unknown_contract_is_reported_as_not_found(settings, crm_client, session):
    """An id the contract module does not know is a 404, not an empty handover."""

    directory = UnknownContractDirectory(settings.fixture_dir)
    with scoped_client(settings, crm_client, directory) as scoped:
        response = post_event(scoped, signed_event())

    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"
    assert rows(session, SalesHandover) == 0
    assert rows(session, HandoverEvent) == 0


def test_an_event_from_another_org_cannot_use_this_contract(client, session):
    """A contract is owned by one tenant; another tenant naming it is refused."""

    response = post_event(client, signed_event(org=ORG_OTHER))

    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "foreign_identifier"
    assert error["details"]["field"] == "contract_id"
    assert rows(session, SalesHandover) == 0
    assert rows(session, HandoverEvent) == 0
