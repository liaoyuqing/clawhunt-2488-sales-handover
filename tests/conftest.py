"""Test harness: requires PostgreSQL 16, rebuilds the schema from Alembic.

Set ``HANDOVER_TEST_DATABASE_URL`` to a disposable database. The session
fixture drops and recreates the ``public`` schema, so never point it at a
database whose public schema you care about.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

REPO_ROOT = Path(__file__).resolve().parents[1]

TEST_DATABASE_URL = (
    os.environ.get("HANDOVER_TEST_DATABASE_URL", "").strip()
    or os.environ.get("HANDOVER_DATABASE_URL", "").strip()
)

os.environ["APP_ENV"] = "test"
os.environ["HANDOVER_IDENTITY_MODE"] = "dev"
os.environ["HANDOVER_GATEWAY_TOKEN"] = "test-gateway-signing-secret"
os.environ["HANDOVER_EVENT_SIGNING_SECRET"] = "test-event-signing-secret"
os.environ["HANDOVER_REPLAY_WINDOW_SECONDS"] = "300"
os.environ["HANDOVER_CRM_STUB_MODE"] = "ok"
os.environ["HANDOVER_PHONE_KEY"] = os.environ.get("HANDOVER_PHONE_KEY") or Fernet.generate_key().decode()
if TEST_DATABASE_URL:
    os.environ["HANDOVER_DATABASE_URL"] = TEST_DATABASE_URL

sys.path.insert(0, str(REPO_ROOT))


def run_alembic(*args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["HANDOVER_DATABASE_URL"] = TEST_DATABASE_URL
    env["PYTHONPATH"] = str(REPO_ROOT)
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


@pytest.fixture(scope="session", autouse=True)
def migrated_schema():
    if not TEST_DATABASE_URL:
        pytest.skip("HANDOVER_TEST_DATABASE_URL is not set; PostgreSQL 16 is required")
    from sqlalchemy import create_engine, text

    engine = create_engine(TEST_DATABASE_URL)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    engine.dispose()

    result = run_alembic("upgrade", "head")
    if result.returncode != 0:
        raise RuntimeError(
            "alembic upgrade head failed:\nSTDOUT:\n"
            + result.stdout
            + "\nSTDERR:\n"
            + result.stderr
        )
    yield


@pytest.fixture()
def session():
    from handover.db import get_session_factory

    db_session = get_session_factory()()
    try:
        yield db_session
    finally:
        db_session.close()


@pytest.fixture()
def settings():
    from handover.config import Settings

    return Settings.from_env()


@pytest.fixture()
def directory(settings):
    from handover.ports import FixtureDirectory

    return FixtureDirectory(settings.fixture_dir)


@pytest.fixture()
def crm_client():
    from handover.crm import StubCrmClient

    return StubCrmClient("ok")


@pytest.fixture()
def app(settings, directory, crm_client):
    from handover.main import create_app

    return create_app(settings, directory=directory, crm_client=crm_client)


@pytest.fixture()
def client(app):
    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def isolate_state():
    from sqlalchemy import text

    yield

    from handover.db import get_engine

    with get_engine().begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE sales_handovers, sales_handover_events, "
                "sales_handover_notifications CASCADE"
            )
        )
