"""Enumerations and the mandatory intake-field contract."""

from __future__ import annotations

from typing import Final

SCHEMA_VERSION: Final = "1.0"

# Handover lifecycle. ``claimed`` is the only status that means the handover
# itself is complete; generating a handover never completes it.
STATUS_PENDING_CLAIM: Final = "pending_claim"
STATUS_RETURNED_FOR_INFO: Final = "returned_for_info"
STATUS_CLAIMED: Final = "claimed"
STATUS_CANCELLED: Final = "cancelled"

ALL_STATUSES: Final = (
    STATUS_PENDING_CLAIM,
    STATUS_RETURNED_FOR_INFO,
    STATUS_CLAIMED,
    STATUS_CANCELLED,
)

CRM_PENDING: Final = "pending"
CRM_SYNCED: Final = "synced"
CRM_FAILED: Final = "failed"
ALL_CRM_STATUSES: Final = (CRM_PENDING, CRM_SYNCED, CRM_FAILED)

# Event types consumed from the sales stream.
EVENT_CONTRACT_SIGNED: Final = "sales.contract_signed"
EVENT_CONTRACT_VOIDED: Final = "sales.contract_voided"
EVENT_CONTRACT_CANCELLED_ALIAS: Final = "sales.contract_cancelled"
VOID_EVENT_TYPES: Final = (EVENT_CONTRACT_VOIDED, EVENT_CONTRACT_CANCELLED_ALIAS)

# The signed event is a *trigger*, not a data source: its body may name the
# contract and nothing else. Every business field of the package (enterprise
# profile, contacts, contract summary, visit records, advisor note, move-in
# form) and every other identifier (lead, site, advisor) is read from this
# module's own data source, so a value put on the event can never prefill the
# package. The replay keys (event id / occurred-at) live on the envelope.
EVENT_ROUTING_FIELDS: Final = ("contract_id",)

# Mandatory move-in fields. Order matters: ``missing_fields`` is reported in
# this canonical order so that the same input always produces the same list.
REQUIRED_INTAKE_FIELDS: Final = (
    "move_in_date",
    "on_site_contact",
    "headcount",
    "access_card_count",
    "special_terms",
)

INTAKE_FIELD_LABELS: Final[dict[str, str]] = {
    "move_in_date": "计划入驻日期",
    "on_site_contact": "现场对接人",
    "headcount": "入驻人数",
    "access_card_count": "门禁卡数量",
    "special_terms": "特殊约定",
}

# 「特殊约定（无则填「无」）」: the field is mandatory, but it carries a default.
# A blank or absent value is replaced by this marker at intake normalisation
# (see ``intake.prefill_intake``), so it can never be reported as a gap.
SPECIAL_TERMS_NONE: Final = "无"

# The mandatory fields that the platform fills in itself. Everything else in
# REQUIRED_INTAKE_FIELDS is a real gap when blank and goes into missing_fields.
PREFILLED_INTAKE_FIELDS: Final = ("special_terms",)

PAYMENT_CYCLES: Final = ("monthly", "quarterly", "semiannual", "annual")

# Key names that must never appear in a package. The key gate is the primary
# barrier: a structured leak always arrives as a field name, and a short word
# such as ``discount`` is unambiguous in a key position.
FORBIDDEN_COMMERCIAL_KEYS: Final = (
    # whole-key equality after normalisation; every refused spelling is listed
    "floor_price",
    "floor_price_cents",
    "base_price",
    "base_price_cents",
    "bottom_price",
    "bottom_price_cents",
    "discount",
    "discount_rate",
    "discount_pct",
    "rebate",
    "rebate_rate",
    "commission_rate",
    "net_rate",
    "底价",
    "让利",
    "返点",
    "折扣",
    "折扣率",
)

# Free text is different: a legitimate company name may well contain a short
# word from the list above ("折扣俱乐部 Discount Club"), so a value is only
# rejected when it carries a full commercial phrase. Bare 折扣 / discount /
# rebate are deliberately absent; the numeric forms (``折扣 8%``) still match.
FORBIDDEN_VALUE_PATTERNS: Final = (
    r"底价",
    r"让利",
    r"返点",
    r"折扣率",
    r"折扣\s*[:：]?\s*\d",
    r"floor\s*price",
    r"base\s*price",
    r"bottom\s*price",
    r"concession\s*rate",
    r"discount\s*rate",
    r"rebate\s*rate",
    r"net\s*rate",
    r"commission\s*rate",
    r"discount\s*[:：]?\s*\d",
    r"rebate\s*[:：]?\s*\d",
)

# What a stripped commercial value becomes in an audit copy of an event.
REDACTED_MARK: Final = "[已移除]"

# Fields copied verbatim from the contract source into the package summary.
CONTRACT_SUMMARY_KEYS: Final = (
    "contract_no",
    "start_date",
    "end_date",
    "payment_cycle",
    "rent_free_days",
)

NOTIFICATION_AUDIENCE_ADVISOR: Final = "sales_rep"
NOTIFICATION_AUDIENCE_MANAGER_GROUP: Final = "member_manager_group"

NOTIFICATION_HANDOVER_CREATED: Final = "handover.created"
NOTIFICATION_MISSING_FIELDS: Final = "handover.missing_fields"
NOTIFICATION_HANDOVER_READY: Final = "handover.ready_to_claim"
