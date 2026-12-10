"""Outbound notification port; the shipped adapter records to the database."""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from sqlalchemy.orm import Session

from .models import HandoverNotification


class Notifier(Protocol):
    """Integration point for SMS / WeCom / e-mail delivery."""

    def send(
        self,
        session: Session,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        handover_id: uuid.UUID,
        audience: str,
        template: str,
        payload: dict[str, Any],
    ) -> uuid.UUID: ...


class DbRecordingNotifier:
    """Stub adapter: writes one ``sales_handover_notifications`` row per message.

    Production replaces this class with a gateway client that keeps the same
    signature; notification failures must not roll back the handover itself,
    so the caller wraps the call and tolerates transport errors.
    """

    channel = "stub"

    def send(
        self,
        session: Session,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        handover_id: uuid.UUID,
        audience: str,
        template: str,
        payload: dict[str, Any],
    ) -> uuid.UUID:
        row = HandoverNotification(
            org_id=org_id,
            site_id=site_id,
            handover_id=handover_id,
            audience=audience,
            template=template,
            payload=payload,
            channel=self.channel,
            status="stubbed",
        )
        session.add(row)
        session.flush()
        return row.id
