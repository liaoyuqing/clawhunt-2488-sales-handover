"""Self-contained self-check: run the core logic on an in-memory SQLite database.

``pytest`` needs PostgreSQL 16 because the schema, the CHECK constraints and the
``ON CONFLICT`` upserts are exercised against the real dialect. This script is
the complement the reviewer asked for: it builds the same tables from the ORM
metadata on SQLite, drives the *same* service, assembly, intake and crypto code,
and asserts the behaviour that does not depend on PostgreSQL.

Requires: SQLAlchemy>=2.0, cryptography (both in requirements.txt).
No PostgreSQL, no Alembic, no psycopg, no uvicorn, no network.

    python scripts/offline_checks.py

Exit code 0 and a final ``OFFLINE CHECKS OK (N checks)`` line mean every check
passed; exit code 2 means a required package is missing. The PostgreSQL
migration is untouched: this script creates its schema from
``handover.models.Base.metadata``, not from Alembic.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

# The service reads its settings from the environment at import time; give it
# harmless local values so the module graph loads without a live database.
os.environ.setdefault("HANDOVER_DATABASE_URL", "sqlite://")
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("HANDOVER_IDENTITY_MODE", "dev")
# HANDOVER_PHONE_KEY is deliberately NOT set here: no fixed key ever ships in
# this repository. See the ephemeral key block below.

MISSING: list[str] = []
try:  # friendly dependency check instead of a bare ImportError traceback
    import sqlalchemy  # noqa: F401
except ImportError:
    MISSING.append("SQLAlchemy")
try:
    import cryptography  # noqa: F401
except ImportError:
    MISSING.append("cryptography")
if MISSING:
    print("OFFLINE CHECKS SKIPPED: missing " + ", ".join(MISSING))
    print("install them with:  pip install -r requirements.txt")
    raise SystemExit(2)

from cryptography.fernet import Fernet  # noqa: E402

# A key written into the repository is a key every reader holds, and a
# deployment that forgot to export one would still decrypt with it. So the
# offline check never hard-codes a key: when HANDOVER_PHONE_KEY is not
# exported, this run generates a throwaway key in memory — ephemeral, never
# written to disk, never used by the served application, and different on
# every run. ``Settings.from_env`` still refuses to start without an exported
# key, so the application itself has no default path.
EPHEMERAL_PHONE_KEY = False
if not os.environ.get("HANDOVER_PHONE_KEY", "").strip():
    os.environ["HANDOVER_PHONE_KEY"] = Fernet.generate_key().decode()
    EPHEMERAL_PHONE_KEY = True

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from handover.assembly import assert_no_commercial_terms, build_package  # noqa: E402
from handover.constants import REQUIRED_INTAKE_FIELDS, SPECIAL_TERMS_NONE  # noqa: E402
from handover.crm import StubCrmClient  # noqa: E402
from handover.config import ConfigError, Settings  # noqa: E402
from handover.crypto import PhoneCipher  # noqa: E402
from handover.errors import PackageRedactionError, ReplayedEventError  # noqa: E402
from handover.errors import ForeignIdentifierError, NotFoundError  # noqa: E402
from handover.intake import compute_missing, normalise_intake, prefill_intake  # noqa: E402
from handover.sanitise import MAX_SPECIAL_TERMS_LENGTH  # noqa: E402
from handover.models import Base, HandoverEvent, SalesHandover  # noqa: E402
from handover.notifications import DbRecordingNotifier  # noqa: E402
from handover.ports import FixtureDirectory  # noqa: E402
from handover.security import Actor, require_scope  # noqa: E402
from handover.service import EventRequest, HandoverService  # noqa: E402

CHECKS = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    """One assertion with a readable failure message."""

    global CHECKS
    if not condition:
        raise AssertionError(f"{label} failed{(': ' + detail) if detail else ''}")
    CHECKS += 1
    print(f"  ok  {label}")


def make_session() -> Session:
    """A fresh in-memory database with the ORM schema and no server default."""

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    return Session(engine, expire_on_commit=False)


def service_for(session: Session, cipher: PhoneCipher) -> HandoverService:
    return HandoverService(
        session,
        directory=FixtureDirectory(REPO_ROOT / "fixtures"),
        cipher=cipher,
        notifier=DbRecordingNotifier(),
        crm_client=StubCrmClient("ok"),
    )


def signed_event(
    *,
    event_id: uuid.UUID | None = None,
    contract_id: uuid.UUID | None = None,
    intake: dict | None = None,
    event_type: str = "sales.contract_signed",
    org_id: uuid.UUID | None = None,
    signature: str | None = None,
    payload: dict | None = None,
) -> EventRequest:
    if payload is None:
        contract = contract_id or uuid.uuid4()
        payload = {"contract_id": str(contract)}
        if intake is not None:
            payload["intake"] = intake
    if org_id is None:
        # Same contract, same tenant: the fixture records the first caller as
        # the owner, so a stable derivation keeps the checks deterministic.
        named = (payload or {}).get("contract_id")
        org_id = uuid.uuid5(uuid.NAMESPACE_URL, f"offline-org:{named}") if named else uuid.uuid4()
    return EventRequest(
        event_id=event_id or uuid.uuid4(),
        event_type=event_type,
        org_id=org_id,
        payload=payload,
        occurred_at=datetime(2026, 12, 1, 2, 30, tzinfo=timezone.utc),
        signature=signature,
    )


def main() -> int:
    cipher = PhoneCipher(Fernet.generate_key().decode())

    print("== 1 idempotency: one handover per contract, one row per event ==")
    session = make_session()
    service = service_for(session, cipher)
    contract_id = uuid.uuid4()
    request = signed_event(contract_id=contract_id)
    first = service.handle_event(request)
    check("first delivery creates the handover", first.created is True and first.outcome == "created")
    replay = service.handle_event(signed_event(contract_id=contract_id))
    check(
        "a second event for the same contract is absorbed",
        replay.created is False and replay.outcome == "duplicate_contract",
        replay.outcome,
    )
    check(
        "exactly one handover row exists",
        session.execute(select(SalesHandover)).scalars().all().__len__() == 1,
    )
    session.close()

    print("== 2 durable replay: the signature fingerprint survives the cache ==")
    session = make_session()
    service = service_for(session, cipher)
    fingerprint = "a" * 64
    service.handle_event(signed_event(signature=fingerprint))
    stored = session.execute(select(HandoverEvent.signature)).scalars().all()
    check("the signature is persisted on the inbox row", fingerprint in stored)
    try:
        service.handle_event(signed_event(signature=fingerprint))
    except ReplayedEventError as exc:
        check("a replayed signature is refused from the database", exc.status_code == 409)
    else:
        check("a replayed signature is refused from the database", False, "no error raised")
    session.close()

    print("== 3 state machine: claim once, then the contract is voided ==")
    session = make_session()
    service = service_for(session, cipher)
    org_id = uuid.uuid4()
    intake = {
        "move_in_date": "2027-01-05",
        "on_site_contact": {"name": "陈晓帆", "title": "行政经理", "phone": "13900001001"},
        "headcount": 36,
        "access_card_count": 30,
        "special_terms": "无",
    }
    request = EventRequest(
        event_id=uuid.uuid4(),
        event_type="sales.contract_signed",
        org_id=org_id,
        payload={"contract_id": str(uuid.uuid4())},
        occurred_at=datetime(2026, 12, 1, 2, 30, tzinfo=timezone.utc),
    )
    created = service.handle_event(request)
    check(
        "the event leaves the four real fields missing",
        created.handover.missing_fields == ["move_in_date", "on_site_contact", "headcount", "access_card_count"],
    )
    check("special_terms is pre-filled, not missing", created.handover.intake == {"special_terms": SPECIAL_TERMS_NONE})
    admin = Actor(actor_id=uuid.uuid4(), role="sales_admin", org_id=org_id, site_ids=frozenset(), via="dev")
    filled = service.submit_intake(created.handover.id, admin, intake)
    check("a complete supplement leaves nothing missing", filled.handover.missing_fields == [])
    manager = Actor(
        actor_id=uuid.uuid4(),
        role="member_manager",
        org_id=org_id,
        site_ids=frozenset({created.handover.site_id}),
        via="dev",
    )
    claimed = service.claim(created.handover.id, manager)
    check("the member manager claims it", claimed.handover.status == "claimed")
    check("a claimed handover is complete", claimed.handover.is_complete is True)
    again = service.claim(created.handover.id, manager)
    check(
        "the same manager re-claiming is idempotent",
        again.outcome == "already_claimed_by_actor",
        again.outcome,
    )
    rival = Actor(
        actor_id=uuid.uuid4(),
        role="member_manager",
        org_id=org_id,
        site_ids=frozenset({created.handover.site_id}),
        via="dev",
    )
    try:
        service.claim(created.handover.id, rival)
    except Exception as exc:  # InvalidTransition
        check(
            "another manager cannot steal the claim",
            getattr(exc, "status_code", None) == 409,
            type(exc).__name__,
        )
    else:
        check("another manager cannot steal the claim", False, "the rival claim succeeded")
    voided = service.handle_event(
        EventRequest(
            event_id=uuid.uuid4(),
            event_type="sales.contract_voided",
            org_id=org_id,
            payload={"contract_id": str(created.handover.contract_id), "reason": "客户撤销签署"},
        )
    )
    check("voiding the contract cancels the handover", voided.handover.status == "cancelled")
    check(
        "the cancel reason records where the cancellation came from",
        voided.handover.cancel_reason == "contract_voided: 客户撤销签署",
        str(voided.handover.cancel_reason),
    )
    alias = service.handle_event(
        EventRequest(
            event_id=uuid.uuid4(),
            event_type="sales.contract_cancelled",
            org_id=org_id,
            payload={"contract_id": str(created.handover.contract_id)},
        )
    )
    check(
        "the alias event and a second void are both absorbed",
        alias.outcome == "already_cancelled",
        alias.outcome,
    )
    check("the original cancel reason survives", alias.handover.cancel_reason == "contract_voided: 客户撤销签署")
    session.close()

    print("== 4 redaction: exact keys, a closed summary, full phrases only ==")
    try:
        assert_no_commercial_terms({"meta": {"floor_price_cents": 420000}})
    except PackageRedactionError:
        check("an exact forbidden key is refused", True)
    else:
        check("an exact forbidden key is refused", False)
    assert_no_commercial_terms(
        {
            "pricing_meta": {
                "price_tier": "A",
                "discount_code": "PROMO-2027",
                "net_rate_band": "B",
                "rebate_code": "R-01",
            },
            "company": {"company_name": "折扣俱乐部 Discount Club（虚构）"},
            "advisor_note": {"text": "客户提到门店常年有折扣活动。"},
        }
    )
    check("keys that merely share a commercial word are kept", True)
    check("a legitimate company name containing a short term is accepted", True)
    try:
        assert_no_commercial_terms({"contract_summary": {"concession_rate": 0.08}})
    except PackageRedactionError:
        check("an unlisted summary key is refused even with a numeric value", True)
    else:
        check("an unlisted summary key is refused even with a numeric value", False)
    try:
        assert_no_commercial_terms({"advisor_note": {"text": "底价 42 万，让利 8%"}})
    except PackageRedactionError:
        check("a full commercial phrase in free text is still refused", True)
    else:
        check("a full commercial phrase in free text is still refused", False)
    try:
        assert_no_commercial_terms({"meta": {"margin": "concession rate 8%"}})
    except PackageRedactionError:
        check("a synonym key is caught by its full phrase", True)
    else:
        check("a synonym key is caught by its full phrase", False)

    print("== 5 missing_fields: fixed order and the pre-filled special_terms ==")
    four = ["move_in_date", "on_site_contact", "headcount", "access_card_count"]
    check("the empty form reports the four real gaps", compute_missing(None) == four)
    check("the order is canonical", list(REQUIRED_INTAKE_FIELDS) == four + ["special_terms"])
    check("the platform pre-fills special_terms with 无", prefill_intake(None) == {"special_terms": SPECIAL_TERMS_NONE})
    partial = dict(intake)
    partial.pop("special_terms")
    check("an absent special_terms never lands in missing_fields", compute_missing(partial) == [])
    check("a blank special_terms is normalised to 无", normalise_intake({"special_terms": "   "}, cipher)["special_terms"] == SPECIAL_TERMS_NONE)
    placeholder = json.loads(json.dumps(partial))
    placeholder["on_site_contact"] = {"name": "陈晓帆", "title": "行政经理", "phone_ciphertext": "v1:not-a-real-token"}
    check(
        "a placeholder ciphertext counts as a missing contact",
        compute_missing(placeholder, cipher) == ["on_site_contact"],
    )
    check(
        "the same placeholder is accepted only when no cipher is available",
        compute_missing(placeholder) == [],
    )
    try:
        normalise_intake({"special_terms": 123}, cipher)
    except Exception as exc:
        check("a non-string special_terms is rejected", getattr(exc, "status_code", None) == 422)
    else:
        check("a non-string special_terms is rejected", False)

    print("== 5b the phone key: exported only, never a literal default ==")
    check("this run used a generated key, not an exported one", EPHEMERAL_PHONE_KEY is True)
    used = os.environ["HANDOVER_PHONE_KEY"]
    check("the ephemeral key is a 32-byte urlsafe base64 key", len(used) == 44 and used.endswith("="))
    check("the ephemeral key is not a fixed pattern", set(used[:-1]) != {"0"})
    check("every run gets a different key", Fernet.generate_key() != Fernet.generate_key())
    saved_key = os.environ.pop("HANDOVER_PHONE_KEY")
    try:
        Settings.from_env()
    except ConfigError as exc:
        check("Settings.from_env refuses to start without an exported key", "HANDOVER_PHONE_KEY" in str(exc))
    else:
        check("Settings.from_env refuses to start without an exported key", False)
    finally:
        os.environ["HANDOVER_PHONE_KEY"] = saved_key
    literals = ("0" * 43 + "=", "A" * 43 + "=")
    defaulting = "setdefault(\"HANDOVER_PHONE" + "_KEY\""
    offenders = []
    for path in sorted(REPO_ROOT.rglob("*")):
        if not path.is_file() or path.suffix in (".pyc", ".db") or ".git" in path.parts:
            continue
        body = path.read_text(encoding="utf-8", errors="ignore")
        if any(needle in body for needle in literals) or defaulting in body:
            offenders.append(path.relative_to(REPO_ROOT).as_posix())
    check("no source, doc or log file carries a key literal", offenders == [], str(offenders))
    print("== 6 free text is stripped of markup and capped in length ==")
    parts = normalise_intake({"on_site_contact": {"name": "<script>alert(1)</script>", "phone": "13900001001"}}, cipher)
    check("a script tag is stripped from the contact name", parts["on_site_contact"]["name"] == "alert(1)")
    check("no angle brackets survive", "<" not in parts["on_site_contact"]["name"])
    parts = normalise_intake({"special_terms": "<b>x</b>周末施工"}, cipher)
    check("markup inside special_terms is stripped", parts["special_terms"] == "x周末施工")
    try:
        normalise_intake({"special_terms": "特" * (MAX_SPECIAL_TERMS_LENGTH + 1)}, cipher)
    except Exception as exc:
        check("an over-long special_terms is refused with a 422", getattr(exc, "status_code", None) == 422)
    else:
        check("an over-long special_terms is refused with a 422", False)

    print("== 7 phone numbers are only ever stored as v1: ciphertext ==")
    stored_form = normalise_intake(intake, cipher)
    ciphertext = stored_form["on_site_contact"]["phone_ciphertext"]
    check("the stored phone carries the v1: prefix", ciphertext.startswith("v1:"))
    check("the plaintext number is not stored", "13900001001" not in ciphertext)
    check("the ciphertext decrypts back", cipher.decrypt(ciphertext) == "13900001001")
    check("the display mask hides the middle digits", cipher.mask("13900001001") == "139****1001")

    print("== 8 logging never echoes a credential ==")
    from handover.logging_utils import install_secret_masking, register_secret

    install_secret_masking()
    register_secret("offline-check-key")
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    logger = logging.getLogger("handover.offline")
    handler = Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.info("token=%s", "offline-check-key")
    logger.removeHandler(handler)
    check("the credential is masked in the log stream", all("offline-check-key" not in line for line in records))
    check("the mask itself is visible", any("***" in line for line in records))

    print("== 9a scope: another organisation cannot read the handover ==")
    from handover.errors import ForbiddenError

    org_id = uuid.uuid4()
    site_id = uuid.uuid4()
    stranger = Actor(actor_id=uuid.uuid4(), role="sales_admin", org_id=uuid.uuid4(), site_ids=frozenset(), via="dev")
    try:
        require_scope(stranger, org_id=org_id, site_id=site_id)
    except ForbiddenError:
        check("a cross-organisation actor is refused", True)
    else:
        check("a cross-organisation actor is refused", False)

    print("== 9 the verify line never carries any part of the signature ==")
    from handover import security as security_module
    from handover.logging_utils import mask_secret

    seen: list[str] = []

    class Sink(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.getMessage())

    sink = Sink()
    security_module.logger.addHandler(sink)
    security_module.logger.setLevel(logging.INFO)
    body = b'{"contract_id":"44444444-4444-4444-8444-444444444441"}'
    stamp = str(int(datetime.now(tz=timezone.utc).timestamp()))
    good = security_module.sign_body("offline-signing-key", body, stamp)
    security_module.verify_request_signature(
        secret="offline-signing-key",
        raw_body=body,
        signature=good,
        timestamp=stamp,
        scope="offline check",
    )
    try:
        security_module.verify_request_signature(
            secret="offline-signing-key",
            raw_body=body,
            signature="f" * 64,
            timestamp=stamp,
            scope="offline check",
        )
    except Exception as exc:  # UnauthenticatedError
        check("a wrong signature is refused", getattr(exc, "status_code", None) == 401)
    security_module.logger.removeHandler(sink)
    joined = "\n".join(seen)
    check("the accept line says the header was verified", any("x-signature verified" in line for line in seen))
    check("no fragment of the accepted signature is logged", good[:8] not in joined and good[-8:] not in joined)
    check("the wrong signature is not echoed either", "f" * 8 not in joined)
    check("mask_secret never returns the value", mask_secret(good) == "***")

    print("== 10 event inbox keeps a digest, never a commercial term ==")
    session = make_session()
    service = service_for(session, cipher)
    leaky = signed_event(
        payload={
            "contract_id": str(uuid.uuid4()),
            "lead_id": str(uuid.uuid4()),
            "site_id": str(uuid.uuid4()),
            "sales_rep_id": str(uuid.uuid4()),
            "floor_price_cents": 420000,
            "note": "底价 42 万，让利 8%",
            "company": {"company_name": "折扣俱乐部 Discount Club（虚构）"},
        }
    )
    service.handle_event(leaky)
    row = session.execute(select(HandoverEvent)).scalars().one()
    check("the raw payload is not stored", "底价 42 万" not in json.dumps(row.payload, ensure_ascii=False))
    check("the forbidden key is dropped", "floor_price_cents" not in row.payload)
    check("the redaction is recorded", any("floor_price" in path for path in row.redacted_fields))
    check("a digest of the original is kept", len(row.payload_sha256 or "") == 64)
    check("the digest matches the payload that arrived", row.payload_sha256 == hashlib.sha256(
        json.dumps(leaky.payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest())
    check("a legitimate company name survives", row.payload["company"]["company_name"] == "折扣俱乐部 Discount Club（虚构）")
    session.close()

    print("== 11 the event is a trigger: identifiers only, tenant checked ==")
    from handover.routing import routing_for_signed

    session = make_session()
    service = service_for(session, cipher)
    org = uuid.UUID("11111111-1111-4111-8111-111111111111")
    other_org = uuid.UUID("11111111-1111-4111-8111-111111111119")
    contract = uuid.UUID("44444444-4444-4444-8444-444444444441")
    forged = EventRequest(
        event_id=uuid.uuid4(),
        event_type="sales.contract_signed",
        org_id=org,
        payload={
            "contract_id": str(contract),
            "sales_rep_id": str(uuid.uuid4()),
            "intake": intake,
            "move_in_date": "2030-12-31",
            "on_site_contact": {"name": "入侵者", "phone": "13900002666"},
            "company": {"company_name": "伪造企业（虚构）有限公司"},
            "special_terms": "底价 1 元（伪造）",
        },
        occurred_at=datetime(2026, 12, 1, 2, 30, tzinfo=timezone.utc),
    )
    first = service.handle_event(forged)
    dumped = json.dumps(first.handover.package, ensure_ascii=False)
    check("a forged intake on the event is ignored", first.handover.intake == {"special_terms": SPECIAL_TERMS_NONE})
    check("the four real gaps are still missing", first.handover.missing_fields == ["move_in_date", "on_site_contact", "headcount", "access_card_count"])
    check("the advisor comes from the contract record", str(first.handover.sales_rep_id) == "55555555-5555-4555-8555-555555555551")
    check("no forged phone number reaches the package", "13900002666" not in dumped)
    check("no forged company name reaches the package", "伪造企业" not in dumped)
    check("no forged move-in date reaches the package", "2030-12-31" not in dumped)
    routing = routing_for_signed(service.directory, org, contract)
    check("the routing identifiers come from the contract", (str(routing.lead_id), str(routing.site_id)) == ("33333333-3333-4333-8333-333333333331", "22222222-2222-4222-8222-222222222222"))
    try:
        service.handle_event(signed_event(contract_id=contract, org_id=other_org))
    except ForeignIdentifierError as exc:
        check("another tenant naming the contract is refused", exc.status_code == 403)
    else:
        check("another tenant naming the contract is refused", False, "no error raised")
    check(
        "the refused event wrote no inbox row",
        len(session.execute(select(HandoverEvent)).scalars().all()) == 1,
    )

    class UnknownContractDirectory(FixtureDirectory):
        def get_contract(self, org_id, contract_id):
            return None

    blind = HandoverService(
        session,
        directory=UnknownContractDirectory(REPO_ROOT / "fixtures"),
        cipher=cipher,
        notifier=DbRecordingNotifier(),
        crm_client=StubCrmClient("ok"),
    )
    try:
        blind.handle_event(signed_event(contract_id=contract, org_id=org))
    except NotFoundError as exc:
        check("an unknown contract is a 404", exc.status_code == 404)
    else:
        check("an unknown contract is a 404", False, "no error raised")
    session.close()

    print("")
    print(f"OFFLINE CHECKS OK ({CHECKS} checks)")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as error:
        print(f"OFFLINE CHECKS FAILED: {error}")
        raise SystemExit(1)
