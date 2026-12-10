"""AC1: the same contract_signed delivery produces exactly one handover."""

from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select, text

from helpers import (
    CONTRACT_A,
    create_handover,
    post_event,
    signed_event,
    void_event,
)
from handover.models import HandoverEvent, SalesHandover


def count_handovers(session) -> int:
    return session.execute(select(func.count()).select_from(SalesHandover)).scalar_one()


def test_same_event_delivered_twice_creates_one_handover(client, session):
    envelope = signed_event()
    first = post_event(client, envelope)
    assert first.status_code == 201, first.text
    assert first.json()["created"] is True
    handover_id = first.json()["handover_id"]

    # A redelivery that was signed afresh is not a verbatim replay: it is
    # absorbed by the event id idempotency and answered with the original
    # outcome. A verbatim replay of the very same signed request is refused
    # with 409 (see tests/test_security_scope.py).
    second = post_event(client, envelope, timestamp=int(time.time()) + 1)
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["created"] is False
    assert body["outcome"].startswith("duplicate_event:")
    assert body["handover_id"] == handover_id

    assert count_handovers(session) == 1
    inbox = session.execute(select(func.count()).select_from(HandoverEvent)).scalar_one()
    assert inbox == 1


def test_distinct_event_for_same_contract_is_absorbed(client, session):
    create_handover(client)

    second = post_event(client, signed_event())
    assert second.status_code == 200, second.text
    assert second.json()["outcome"] == "duplicate_contract"
    assert count_handovers(session) == 1


def test_concurrent_delivery_still_yields_one_row(client, session):
    envelopes = [signed_event() for _ in range(4)]

    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda env: post_event(client, env), envelopes))

    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200, 200, 200, 201], [r.text for r in responses]
    assert count_handovers(session) == 1
    created = [r for r in responses if r.status_code == 201]
    assert len(created) == 1


def test_replayed_signature_does_not_resurrect_a_cancelled_handover(client, session):
    create_handover(client)
    void = post_event(client, void_event())
    assert void.status_code == 200

    replay = post_event(client, signed_event())
    assert replay.status_code == 200
    assert replay.json()["outcome"] == "duplicate_contract"
    row = session.execute(select(SalesHandover)).scalar_one()
    assert row.status == "cancelled"


def test_ignored_event_type_is_not_recorded(client, session):
    envelope = signed_event()
    envelope["type"] = "sales.lead_created"
    response = post_event(client, envelope)
    assert response.status_code == 200
    assert response.json()["outcome"] == "ignored_event_type"
    assert session.execute(text("select count(*) from sales_handover_events")).scalar_one() == 0
