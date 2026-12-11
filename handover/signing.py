"""HMAC request signing for the event entry point and for gateway mode.

The producer and this service share one secret that is read from the
environment only. The signature is an HMAC-SHA256 over the request, and the
timestamp is part of the signed material:

    X-Signature = hex(hmac_sha256(secret, x_timestamp + "." + raw_body))

``X-Timestamp`` carries the Unix time of the request. The service only accepts
a window of ``REPLAY_WINDOW_SECONDS`` seconds around it, so a captured request
cannot be replayed later; a replay inside the window is answered with 409
instead of being processed twice.

The timestamp is signed together with the body on purpose: if the signature
covered the body alone, a captured body and signature could be replayed
forever by simply refreshing ``X-Timestamp``. Because the timestamp is bound
into the signature, such a replay fails the signature check with 401.
"""

from __future__ import annotations

import hashlib
import hmac
import time

from .errors import UnauthenticatedError

SIGNATURE_HEADER = "x-signature"
TIMESTAMP_HEADER = "x-timestamp"
REPLAY_WINDOW_SECONDS = 300


def signing_material(raw_body: bytes, timestamp: str | int) -> bytes:
    """Return the bytes that are signed: the timestamp and the raw body."""

    return f"{int(timestamp)}.".encode("utf-8") + raw_body


def sign_body(secret: str, raw_body: bytes, timestamp: str | int) -> str:
    """Return the hex HMAC-SHA256 of the signed material under ``secret``."""

    material = signing_material(raw_body, timestamp)
    return hmac.new(secret.encode("utf-8"), material, hashlib.sha256).hexdigest()


def parse_timestamp(raw: str | None) -> int:
    """Parse the ``X-Timestamp`` header (Unix seconds)."""

    if raw is None or not str(raw).strip():
        raise UnauthenticatedError(
            "X-Timestamp header is missing", field="x-timestamp"
        )
    try:
        return int(str(raw).strip())
    except ValueError as exc:
        raise UnauthenticatedError(
            "X-Timestamp header is not an integer", field="x-timestamp"
        ) from exc
