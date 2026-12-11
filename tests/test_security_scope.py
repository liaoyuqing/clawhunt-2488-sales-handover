"""Identity, HMAC request signing, replay protection and org/site scoping."""

from __future__ import annotations

import dataclasses
import json
import logging
import time

import pytest

from fastapi.testclient import TestClient

from helpers import (
    ADMIN,
    ORG_OTHER,
    REPLAY_WINDOW_SECONDS,
    SIGNING_SECRET,
    create_handover,
    event_body,
    headers,
    post_event,
    service_headers,
    signed_event,
)
from handover.main import create_app
from handover.signing import sign_body


def test_missing_identity_headers_are_rejected(client):
    response = client.get("/api/v1/handovers")
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "unauthenticated"


def test_event_ingestion_without_a_signature_is_rejected(client):
    envelope = signed_event()
    missing = client.post("/api/v1/events", content=event_body(envelope))
    assert missing.status_code == 401, missing.text
    assert missing.json()["error"]["code"] == "unauthenticated"

    # a timestamp without a signature is still refused
    without_signature = client.post(
        "/api/v1/events",
        content=event_body(envelope),
        headers={"X-Timestamp": str(int(time.time()))},
    )
    assert without_signature.status_code == 401, without_signature.text


def test_event_ingestion_with_a_wrong_signature_is_rejected(client):
    envelope = signed_event()
    wrong = post_event(client, envelope, signature="00" * 32)
    assert wrong.status_code == 401, wrong.text
    assert wrong.json()["error"]["code"] == "unauthenticated"

    # a signature computed under another key must not pass either
    wrong_key = post_event(client, envelope, signing_key="unrelated-signing-key")
    assert wrong_key.status_code == 401, wrong_key.text


def test_event_ingestion_outside_the_replay_window_is_rejected(client):
    envelope = signed_event()
    stale = post_event(client, envelope, timestamp=int(time.time()) - REPLAY_WINDOW_SECONDS - 60)
    assert stale.status_code == 401, stale.text
    assert stale.json()["error"]["code"] == "unauthenticated"

    future = post_event(client, envelope, timestamp=int(time.time()) + REPLAY_WINDOW_SECONDS + 60)
    assert future.status_code == 401, future.text


def test_replaying_the_same_signed_request_is_a_conflict(client):
    envelope = signed_event()
    body = event_body(envelope)
    sent_at = int(time.time())
    digest = sign_body(SIGNING_SECRET, body, sent_at)

    first = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest, timestamp=sent_at),
    )
    assert first.status_code == 201, first.text

    # the very same body, the very same timestamp and the very same
    # signature: a captured request being replayed
    replay = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest, timestamp=sent_at),
    )
    assert replay.status_code == 409, replay.text
    assert replay.json()["error"]["code"] == "replayed_event"


def test_the_same_event_id_with_a_fresh_signature_is_still_idempotent(client, session):
    """A retry with a new timestamp is not a replay: the event id absorbs it."""

    envelope = signed_event()
    first = post_event(client, envelope)
    assert first.status_code == 201, first.text

    retried = post_event(client, envelope, timestamp=int(time.time()) + 1)
    assert retried.status_code == 200, retried.text
    assert retried.json()["outcome"].startswith("duplicate_event:")


def test_the_signature_covers_the_exact_body(client):
    envelope = signed_event()
    body = event_body(envelope)
    digest = sign_body(SIGNING_SECRET, body + b" ", int(time.time()))

    response = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest),
    )
    assert response.status_code == 401, response.text


def test_gateway_mode_verifies_the_signature_before_trusting_the_headers(
    settings, directory, crm_client
):
    gateway_settings = dataclasses.replace(
        settings,
        identity_mode="gateway",
        gateway_token="gw-signing-secret",
    )
    gateway_app = create_app(
        gateway_settings, directory=directory, crm_client=crm_client
    )
    with TestClient(gateway_app) as gateway:
        denied = gateway.get("/api/v1/handovers", headers=headers())
        assert denied.status_code == 401, denied.text

        wrong_signature = gateway.get(
            "/api/v1/handovers",
            headers={**headers(), "X-Signature": "11" * 32, "X-Timestamp": str(int(time.time()))},
        )
        assert wrong_signature.status_code == 401, wrong_signature.text

        sent_at = int(time.time())
        allowed = gateway.get(
            "/api/v1/handovers",
            headers={
                **headers(),
                "X-Signature": sign_body("gw-signing-secret", b"", sent_at),
                "X-Timestamp": str(sent_at),
            },
        )
        assert allowed.status_code == 200, allowed.text


def test_dev_identity_is_refused_in_production(monkeypatch):
    from handover.config import ConfigError, Settings

    monkeypatch.setenv("HANDOVER_DATABASE_URL", "postgresql+psycopg://x@y/z")
    monkeypatch.setenv("HANDOVER_PHONE_KEY", "not-checked-here")
    monkeypatch.setenv("HANDOVER_IDENTITY_MODE", "dev")
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(ConfigError):
        Settings.from_env()


def test_unknown_role_is_rejected(client, settings, directory, crm_client):
    app = create_app(settings, directory=directory, crm_client=crm_client)
    with TestClient(app) as scoped:
        response = scoped.get(
            "/api/v1/handovers",
            headers={**headers(), "X-Actor-Role": "auditor"},
        )
    assert response.status_code == 401, response.text


def test_cross_org_scope_is_enforced(client):
    create_handover(client)
    listing = client.get(
        "/api/v1/handovers", headers=headers(org=ORG_OTHER)
    )
    assert listing.status_code == 200, listing.text
    assert listing.json()["total"] == 0


def test_health_endpoint_is_open(client):
    assert client.get("/healthz").json() == {"status": "ok"}


def test_the_logs_never_contain_the_secret(client, caplog):
    """The signature and the secret must not reach the log stream."""

    envelope = signed_event()
    body = event_body(envelope)
    digest = sign_body(SIGNING_SECRET, body, int(time.time()))

    with caplog.at_level(logging.DEBUG):
        response = client.post(
            "/api/v1/events",
            content=body,
            headers=service_headers(body, signature=digest),
        )
    assert response.status_code == 201, response.text

    stream = caplog.text
    assert SIGNING_SECRET not in stream
    assert digest not in stream
    # Not even a prefix or suffix of the signature reaches the log: the line
    # only states that the header was verified.
    assert "***" not in stream
    assert "x-signature verified" in stream
    assert not any(digest[:8] in line or digest[-8:] in line for line in stream.splitlines())


def test_a_secret_echoed_by_the_logger_is_masked(caplog):
    """Even a careless logger call cannot leak the registered secret."""

    from handover.logging_utils import install_secret_masking, register_secret

    install_secret_masking()
    register_secret("logged-secret-value")
    logger = logging.getLogger("handover.test")
    with caplog.at_level(logging.INFO):
        logger.info("token=%s", "logged-secret-value")
    assert "logged-secret-value" not in caplog.text
    assert "***" in caplog.text


def test_the_secret_is_never_written_to_the_database(client, session):
    """A signed event must not persist the signature or the secret."""

    from sqlalchemy import text

    envelope = signed_event()
    body = event_body(envelope)
    digest = sign_body(SIGNING_SECRET, body, int(time.time()))
    response = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest),
    )
    assert response.status_code == 201, response.text

    rows = session.execute(
        text("select payload::text from sales_handover_events")
    ).scalars().all()
    for row in rows:
        assert digest not in row
        assert SIGNING_SECRET not in row


def test_a_replay_is_refused_after_the_in_process_cache_is_gone(client, app):
    """Durability: the database row, not the dict, is the authority."""

    envelope = signed_event()
    body = event_body(envelope)
    sent_at = int(time.time())
    digest = sign_body(SIGNING_SECRET, body, sent_at)

    first = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest, timestamp=sent_at),
    )
    assert first.status_code == 201, first.text

    # simulate a restart: the in-process fast path is empty again
    app.state.seen_event_signatures.clear()

    replay = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest, timestamp=sent_at),
    )
    assert replay.status_code == 409, replay.text
    assert replay.json()["error"]["code"] == "replayed_event"


def test_the_signature_fingerprint_is_persisted_with_the_event(client, session):
    from sqlalchemy import text

    envelope = signed_event()
    body = event_body(envelope)
    sent_at = int(time.time())
    digest = sign_body(SIGNING_SECRET, body, sent_at)
    response = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest, timestamp=sent_at),
    )
    assert response.status_code == 201, response.text

    stored = session.execute(
        text("select signature from sales_handover_events")
    ).scalars().all()
    assert digest in stored


def test_the_inbox_never_stores_a_commercial_term(client, session):
    """An event may carry a bottom price; the audit row must not keep it."""

    from sqlalchemy import text

    envelope = signed_event()
    envelope["payload"]["floor_price_cents"] = 420000
    envelope["payload"]["note"] = "底价 42 万，让利 8%"
    body = event_body(envelope)
    sent_at = int(time.time())
    digest = sign_body(SIGNING_SECRET, body, sent_at)

    response = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest, timestamp=sent_at),
    )
    assert response.status_code == 201, response.text

    dumped = "".join(
        session.execute(text("select payload::text from sales_handover_events")).scalars().all()
    )
    assert "底价" not in dumped
    assert "floor_price_cents" not in dumped
    assert "让利" not in dumped

    digests = session.execute(
        text("select payload_sha256 from sales_handover_events")
    ).scalars().all()
    assert any(len(value or "") == 64 for value in digests)

    removed = "".join(
        session.execute(text("select redacted_fields::text from sales_handover_events"))
        .scalars()
        .all()
    )
    assert "floor_price" in removed


def test_the_inbox_keeps_a_legitimate_company_name(client, session):
    """Redaction must not eat ordinary text that merely mentions a short word."""

    from sqlalchemy import text

    envelope = signed_event()
    envelope["payload"]["company"] = {"company_name": "折扣俱乐部 Discount Club（虚构）"}
    body = event_body(envelope)
    sent_at = int(time.time())
    digest = sign_body(SIGNING_SECRET, body, sent_at)

    response = client.post(
        "/api/v1/events",
        content=body,
        headers=service_headers(body, signature=digest, timestamp=sent_at),
    )
    assert response.status_code == 201, response.text

    dumped = "".join(
        session.execute(text("select payload::text from sales_handover_events")).scalars().all()
    )
    assert "折扣俱乐部 Discount Club（虚构）" in dumped
