"""Request and response models for the HTTP surface."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EventEnvelope(BaseModel):
    """One message from the sales event stream."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID
    type: str = Field(min_length=1, max_length=64)
    org_id: uuid.UUID
    occurred_at: datetime | None = None
    payload: dict[str, Any]


class EventResponse(BaseModel):
    outcome: str
    created: bool
    handover_id: uuid.UUID | None = None


class OnSiteContactIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    title: str | None = None
    phone: str | None = None


class IntakeRequest(BaseModel):
    """Partial supplement: only the submitted keys are changed."""

    model_config = ConfigDict(extra="forbid")

    move_in_date: str | None = None
    on_site_contact: OnSiteContactIn | None = None
    headcount: int | None = None
    access_card_count: int | None = None
    special_terms: str | None = None


class ClaimRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_member_manager_id: uuid.UUID | None = None


class ReturnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)


class CancelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)


class HandoverOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    contract_id: uuid.UUID
    lead_id: uuid.UUID
    sales_rep_id: uuid.UUID
    status: str
    is_complete: bool
    missing_fields: list[str]
    package: dict[str, Any]
    intake: dict[str, Any] | None = None
    target_member_manager_id: uuid.UUID | None = None
    claimed_by: uuid.UUID | None = None
    claimed_at: datetime | None = None
    return_reason: str | None = None
    returned_at: datetime | None = None
    cancel_reason: str | None = None
    cancelled_at: datetime | None = None
    completed_at: datetime | None = None
    signed_at: datetime | None = None
    crm_sync_status: str
    crm_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class HandoverListOut(BaseModel):
    items: list[HandoverOut]
    total: int
    limit: int
    offset: int


class PhoneOut(BaseModel):
    handover_id: uuid.UUID
    index: int
    phone: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
