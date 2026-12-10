"""Database-level guards that survive a bypass of the service layer."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from helpers import CONTRACT_A, LEAD_A, ORG, REP_A, SITE_A, create_handover
from handover.models import SalesHandover


def row(**overrides):
    values = dict(
        org_id=ORG,
        site_id=SITE_A,
        contract_id=uuid.uuid4(),
        lead_id=LEAD_A,
        sales_rep_id=REP_A,
        status="pending_claim",
        package={},
        missing_fields=[],
    )
    values.update(overrides)
    return SalesHandover(**values)


def test_contract_id_is_unique_at_the_database_level(client, session):
    create_handover(client)
    session.add(row(contract_id=CONTRACT_A))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_claimed_row_must_name_the_claiming_actor(session):
    session.add(row(status="claimed"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()


def test_unknown_status_is_rejected_by_the_check_constraint(session):
    session.add(row(status="archived"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
