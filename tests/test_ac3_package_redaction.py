"""AC3: the package never carries the bottom price or the concession rate."""

from __future__ import annotations

import json

import pytest

from helpers import CONTRACT_A, LEAD_A, ORG, REP_A, SITE_A, create_handover, headers
from handover.assembly import assert_no_commercial_terms, build_package
from handover.constants import CONTRACT_SUMMARY_KEYS, FORBIDDEN_COMMERCIAL_KEYS
from handover.crypto import PhoneCipher
from handover.errors import PackageRedactionError
from handover.ports import FixtureDirectory


def walk_keys(value, path="$"):
    """Yield every (path, key, value) triple, mirroring the assembly guard."""

    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}"
            yield child, str(key), item
            yield from walk_keys(item, child)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from walk_keys(item, f"{path}[{index}]")


def test_package_has_no_commercial_keys_or_text(client):
    handover_id = create_handover(client)
    body = client.get(f"/api/v1/handovers/{handover_id}", headers=headers()).json()
    package = body["package"]

    lowered = tuple(term.lower() for term in FORBIDDEN_COMMERCIAL_KEYS)
    for path, key, value in walk_keys(package):
        assert not any(term in key.lower() for term in lowered), path
        if isinstance(value, str):
            assert not any(term in value.lower() for term in lowered), path

    serialised = json.dumps(package, ensure_ascii=False).lower()
    for term in ("floor_price", "base_price", "discount", "rebate", "底价", "让利", "返点"):
        assert term not in serialised


def test_contract_summary_is_the_allowlisted_subset(client):
    handover_id = create_handover(client)
    package = client.get(
        f"/api/v1/handovers/{handover_id}", headers=headers()
    ).json()["package"]

    summary = package["contract_summary"]
    assert set(summary) == set(CONTRACT_SUMMARY_KEYS) | {"spaces"}
    assert summary["contract_no"] == "HT-2027-0041"
    assert summary["payment_cycle"] == "quarterly"
    assert summary["rent_free_days"] == 30
    assert summary["spaces"] == [
        {"unit_code": "B3-1201", "workstations": 24},
        {"unit_code": "B3-1202", "workstations": 12},
    ]


def test_source_contract_really_contains_commercial_terms(settings):
    """Reverse control: the fixture would leak if the allowlist were removed."""

    directory = FixtureDirectory(settings.fixture_dir)
    contract = directory.get_contract(ORG, CONTRACT_A)
    assert contract.floor_price_cents == 420000
    assert contract.discount_rate == 0.08
    assert contract.rebate_rate == 0.02


def test_redaction_guard_fails_closed():
    with pytest.raises(PackageRedactionError):
        assert_no_commercial_terms({"contract_summary": {"floor_price_cents": 420000}})
    with pytest.raises(PackageRedactionError):
        assert_no_commercial_terms({"advisor_note": {"text": "底价 42 万，让利 8%"}})
    # the plain package shape is accepted
    assert_no_commercial_terms(
        {"contract_summary": {"contract_no": "HT-2027-0041", "rent_free_days": 30}}
    )


def test_build_package_never_raises_for_the_fixture(settings):
    package = build_package(
        org_id=ORG,
        contract_id=CONTRACT_A,
        lead_id=LEAD_A,
        site_id=SITE_A,
        sales_rep_id=REP_A,
        signed_at=None,
        intake=None,
        directory=FixtureDirectory(settings.fixture_dir),
        cipher=PhoneCipher(settings.phone_key),
    )
    assert "floor_price_cents" not in json.dumps(package)
    assert package["source_warnings"] == []


def test_intake_text_carrying_a_commercial_term_is_refused(client):
    handover_id = create_handover(client)
    response = client.post(
        f"/api/v1/handovers/{handover_id}/intake",
        json={"special_terms": "免租期 30 天，另按底价结算"},
        headers=headers(),
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "intake_invalid"
