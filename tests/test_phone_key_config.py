"""The phone key comes from the environment only: no default, no literal.

The defect this file fixes: ``scripts/offline_checks.py`` used to bake a static
``HANDOVER_PHONE_KEY`` default into the script, so a deployment or a wrongly
configured environment would still decrypt with a publicly known value. The
offline check now generates a throwaway key in memory for that run only, and
the application refuses to start without an exported key.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from handover.config import ConfigError, Settings

REPO_ROOT = Path(__file__).resolve().parents[1]

# Built from parts on purpose: this test scans the whole tree for these literals,
# so the literals themselves must not appear in this file either.
STATIC_KEY = "0" * 43 + "="
ZERO_KEY = "A" * 43 + "="
SETDEFAULT = 'setdefault("HANDOVER_PHONE' + '_KEY")'


def test_a_missing_phone_key_is_refused(monkeypatch):
    monkeypatch.setenv("HANDOVER_DATABASE_URL", "postgresql+psycopg://x@y/z")
    monkeypatch.delenv("HANDOVER_PHONE_KEY", raising=False)
    monkeypatch.setenv("HANDOVER_IDENTITY_MODE", "dev")
    monkeypatch.setenv("APP_ENV", "test")

    with pytest.raises(ConfigError) as caught:
        Settings.from_env()
    assert "HANDOVER_PHONE_KEY" in str(caught.value)


def test_an_exported_key_is_accepted(monkeypatch):
    monkeypatch.setenv("HANDOVER_DATABASE_URL", "postgresql+psycopg://x@y/z")
    monkeypatch.setenv("HANDOVER_PHONE_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("HANDOVER_IDENTITY_MODE", "gateway")

    settings = Settings.from_env()
    assert settings.phone_key
    assert settings.phone_key_previous == ()


def test_an_ephemeral_key_is_random_and_not_a_pattern():
    first = Fernet.generate_key().decode()
    second = Fernet.generate_key().decode()

    assert first != second
    assert len(first) == 44 and first.endswith("=")
    assert len(base64.urlsafe_b64decode(first)) == 32
    assert set(first[:-1]) != {"0"}


def test_neither_the_source_nor_the_logs_carry_a_key_literal():
    offenders = []
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file() or ".git" in path.parts:
            continue
        if path.suffix in (".pyc", ".db", ".pyo"):
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if STATIC_KEY in text or ZERO_KEY in text or SETDEFAULT in text:
            offenders.append(path.relative_to(REPO_ROOT).as_posix())

    assert offenders == []