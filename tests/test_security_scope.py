"""Identity, service token and org/site scoping."""

from __future__ import annotations

import dataclasses

import pytest

from fastapi.testclient import TestClient

from helpers import (
    ADMIN,
    ORG_OTHER,
    SERVICE_TOKEN,
    create_handover,
    headers,
    post_event,
    service_headers,
    signed_event,
)
from handover.main import create_app


def test_missing_identity_headers_are_rejected(client):
    response = client.get("/api/v1/handovers")
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "unauthenticated"


def test_event_ingestion_requires_the_service_token(client):
    envelope = signed_event()
    missing = client.post("/api/v1/events", json=envelope)
    assert missing.status_code == 401, missing.text

    wrong = post_event(client, envelope, token="not-the-token")
    assert wrong.status_code == 401, wrong.text

    unused = signed_event()
    ok = post_event(client, unused)
    assert ok.status_code == 201, ok.text


def test_gateway_mode_checks_the_shared_secret(settings, directory, crm_client):
    gateway_settings = dataclasses.replace(
        settings, identity_mode="gateway", gateway_token="gw-secret"
    )
    gateway_app = create_app(
        gateway_settings, directory=directory, crm_client=crm_client
    )
    with TestClient(gateway_app) as gateway:
        denied = gateway.get("/api/v1/handovers", headers=headers())
        assert denied.status_code == 401, denied.text

        allowed = gateway.get(
            "/api/v1/handovers",
            headers={**headers(), "X-Gateway-Token": "gw-secret"},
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
