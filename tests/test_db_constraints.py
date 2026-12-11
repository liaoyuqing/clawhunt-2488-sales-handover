"""Database-level guards that survive a bypass of the service layer."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from helpers import CONTRACT_A, LEAD_A, ORG, REP_A, SITE_A, create_handover
from handover.constants import ALL_CRM_STATUSES, ALL_STATUSES
from handover.models import SalesHandover, _identifier_in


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


def test_the_status_check_is_built_only_from_bare_identifiers():
    assert _identifier_in(ALL_STATUSES) == (
        " IN ('" + "', '".join(ALL_STATUSES) + "')"
    )
    assert _identifier_in(ALL_CRM_STATUSES) == (
        " IN ('" + "', '".join(ALL_CRM_STATUSES) + "')"
    )
    for bad in ("Pending", "pending' OR '1'='1", "pending; drop table x", ""):
        with pytest.raises(ValueError):
            _identifier_in((bad,))


def test_unknown_status_is_rejected_by_the_check_constraint(session):
    session.add(row(status="archived"))
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()
