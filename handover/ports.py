"""Read-model ports for data owned by other modules.

Each port is the integration point named in the README: the platform replaces
the fixture adapter with the real CRM / contract service client without
touching the handover service. The fixture adapter is intentionally the only
implementation shipped here, and it carries commercial terms (bottom price,
concession rate) so that the redaction test exercises real input.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class CompanyProfile:
    company_name: str
    unified_social_credit_code: str
    industry: str
    employee_scale: str


@dataclass(frozen=True)
class ContactRecord:
    name: str
    title: str
    phone: str


@dataclass(frozen=True)
class SpaceUnit:
    unit_code: str
    workstations: int


@dataclass(frozen=True)
class ContractSnapshot:
    """Full contract record as owned by the sales/contract module.

    ``floor_price_cents`` and ``discount_rate`` are commercial terms that must
    never reach the handover package.
    """

    contract_id: uuid.UUID
    contract_no: str
    spaces: list[SpaceUnit]
    start_date: date
    end_date: date
    payment_cycle: str
    rent_free_days: int
    signed_at: datetime
    floor_price_cents: int
    discount_rate: float
    rebate_rate: float


@dataclass(frozen=True)
class VisitRecord:
    visit_at: datetime
    intent_level: str
    concern_tags: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AdvisorNote:
    text: str
    updated_at: datetime


class CompanyDirectory(Protocol):
    def get_company(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> CompanyProfile | None: ...


class ContactBook(Protocol):
    def list_contacts(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> list[ContactRecord]: ...


class ContractBook(Protocol):
    def get_contract(
        self, org_id: uuid.UUID, contract_id: uuid.UUID
    ) -> ContractSnapshot | None: ...


class VisitBook(Protocol):
    def list_visits(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> list[VisitRecord]: ...


class AdvisorNoteBook(Protocol):
    def get_note(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> AdvisorNote | None: ...


class SourceDirectory(CompanyDirectory, ContactBook, ContractBook, VisitBook, AdvisorNoteBook, Protocol):
    """All read ports this module needs, bundled for one dependency."""


_INDUSTRIES = (
    "智能制造",
    "软件与信息服务",
    "新材料",
    "文创设计",
    "医疗器械",
)
_SCALES = ("20-49人", "50-99人", "100-199人", "200-499人")
_SURNAMES = ("陈", "林", "许", "周", "郑", "沈")
_GIVEN = ("晓帆", "则言", "可欣", "云舟", "亦然", "思远")
_TITLES = ("行政经理", "运营总监", "创始人", "人事主管")
_INTENTS = ("A", "B", "C")
_TAGS = ("停车位不足", "交付周期紧", "预算审批链长", "需要独立会议室")


def _seed(value: str) -> int:
    """Stable synthetic seed so a fixture-less id still yields the same data."""

    return int(uuid.uuid5(uuid.NAMESPACE_URL, value).int % 10_000)


class FixtureDirectory:
    """Stub adapter backed by ``fixtures/seed.json``.

    Unknown identifiers fall back to a deterministic synthetic record derived
    from the id, which keeps tests readable without a live CRM. Every phone
    number produced here is fictional.
    """

    def __init__(self, fixture_dir: str | Path | None = None) -> None:
        self._seed: dict[str, Any] = {}
        if fixture_dir is not None:
            path = Path(fixture_dir) / "seed.json"
            if path.exists():
                self._seed = json.loads(path.read_text(encoding="utf-8"))

    # -- companies -----------------------------------------------------
    def get_company(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> CompanyProfile:
        raw = self._seed.get("companies", {}).get(str(lead_id))
        if raw:
            return CompanyProfile(**raw)
        seed = _seed(f"company:{lead_id}")
        return CompanyProfile(
            company_name=f"示例企业{seed % 90 + 10}号有限公司",
            unified_social_credit_code=f"91310000{seed:08d}",
            industry=_INDUSTRIES[seed % len(_INDUSTRIES)],
            employee_scale=_SCALES[seed % len(_SCALES)],
        )

    # -- contacts ------------------------------------------------------
    def list_contacts(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> list[ContactRecord]:
        raw = self._seed.get("contacts", {}).get(str(lead_id))
        if raw:
            return [ContactRecord(**item) for item in raw]
        seed = _seed(f"contact:{lead_id}")
        return [
            ContactRecord(
                name=f"{_SURNAMES[seed % len(_SURNAMES)]}{_GIVEN[seed % len(_GIVEN)]}",
                title=_TITLES[seed % len(_TITLES)],
                phone=f"139{seed:04d}{(seed * 7) % 10_000:04d}",
            )
        ]

    # -- contract ------------------------------------------------------
    def get_contract(
        self, org_id: uuid.UUID, contract_id: uuid.UUID
    ) -> ContractSnapshot:
        raw = self._seed.get("contracts", {}).get(str(contract_id))
        if raw:
            return ContractSnapshot(
                contract_id=contract_id,
                contract_no=raw["contract_no"],
                spaces=[SpaceUnit(**space) for space in raw["spaces"]],
                start_date=date.fromisoformat(raw["start_date"]),
                end_date=date.fromisoformat(raw["end_date"]),
                payment_cycle=raw["payment_cycle"],
                rent_free_days=int(raw["rent_free_days"]),
                signed_at=datetime.fromisoformat(raw["signed_at"]),
                floor_price_cents=int(raw["floor_price_cents"]),
                discount_rate=float(raw["discount_rate"]),
                rebate_rate=float(raw["rebate_rate"]),
            )
        seed = _seed(f"contract:{contract_id}")
        start = date(2027, 1 + seed % 12, 1)
        return ContractSnapshot(
            contract_id=contract_id,
            contract_no=f"HT-2027-{seed:04d}",
            spaces=[SpaceUnit(unit_code=f"B{seed % 9 + 1}-{(seed % 30) + 1:02d}", workstations=seed % 20 + 4)],
            start_date=start,
            end_date=date(start.year + 2, start.month, 1),
            payment_cycle=("quarterly", "semiannual", "annual")[seed % 3],
            rent_free_days=seed % 45,
            signed_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
            floor_price_cents=380_000 + seed * 100,
            discount_rate=round(0.05 + (seed % 20) / 100, 4),
            rebate_rate=round(0.01 + (seed % 5) / 100, 4),
        )

    # -- visits --------------------------------------------------------
    def list_visits(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> list[VisitRecord]:
        raw = self._seed.get("visits", {}).get(str(lead_id))
        if raw:
            return [
                VisitRecord(
                    visit_at=datetime.fromisoformat(item["visit_at"]),
                    intent_level=item["intent_level"],
                    concern_tags=list(item.get("concern_tags", [])),
                )
                for item in raw
            ]
        seed = _seed(f"visit:{lead_id}")
        return [
            VisitRecord(
                visit_at=datetime(2026, 11, 10 + seed % 18, 14, 30, tzinfo=timezone.utc),
                intent_level=_INTENTS[seed % len(_INTENTS)],
                concern_tags=[_TAGS[seed % len(_TAGS)]],
            )
        ]

    # -- advisor note --------------------------------------------------
    def get_note(self, org_id: uuid.UUID, lead_id: uuid.UUID) -> AdvisorNote:
        raw = self._seed.get("notes", {}).get(str(lead_id))
        if raw:
            return AdvisorNote(
                text=raw["text"], updated_at=datetime.fromisoformat(raw["updated_at"])
            )
        seed = _seed(f"note:{lead_id}")
        return AdvisorNote(
            text=f"客户关注{_TAGS[seed % len(_TAGS)]}，希望入驻前完成门禁卡登记。",
            updated_at=datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc),
        )
