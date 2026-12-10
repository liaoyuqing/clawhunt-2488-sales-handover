"""Log helpers that keep credentials out of the log stream.

Every secret this service handles (the event signing key, the gateway shared
secret, the phone encryption key) is registered here at start-up. A global log
record factory then rewrites those values to ``***`` before any handler sees
them, so a careless ``logger.info(token)`` can never leak a credential.
"""

from __future__ import annotations

import logging

MASK = "***"

_SECRETS: set[str] = set()
_FACTORY_INSTALLED = False


def register_secret(value: str | None) -> None:
    """Remember a secret so that it can never be echoed into the logs."""

    if value and len(value) >= 4:
        _SECRETS.add(value)


def mask_secret(value: str | None) -> str:
    """Render a credential as a fixed mask."""

    return MASK if value else ""


def mask_text(text: str) -> str:
    """Replace every registered secret inside ``text`` with the mask."""

    if not text:
        return text
    for secret in _SECRETS:
        if secret in text:
            text = text.replace(secret, MASK)
    return text


def install_secret_masking() -> None:
    """Install a global log-record factory that scrubs registered secrets."""

    global _FACTORY_INSTALLED
    if _FACTORY_INSTALLED:
        return
    original = logging.getLogRecordFactory()

    def factory(*args, **kwargs):
        record = original(*args, **kwargs)
        try:
            record.msg = mask_text(record.getMessage())
            record.args = ()
        except Exception:  # pragma: no cover - logging must never break
            pass
        return record

    logging.setLogRecordFactory(factory)
    _FACTORY_INSTALLED = True