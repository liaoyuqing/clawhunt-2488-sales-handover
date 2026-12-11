"""AC3: the package never carries the bottom price or the concession rate."""

from __future__ import annotations

import json
import re

import pytest

from helpers import CONTRACT_A, LEAD_A, ORG, REP_A, SITE_A, create_handover, headers
from handover.assembly import (
    assert_no_commercial_terms,
    build_package,
    redact_commercial_terms,
)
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


def normalise(text):
    """Mirror the assembled guard: letters and digits only, case dropped."""

    return re.sub(r"[^0-9a-z\u4e00-\u9fff]", "", str(text).lower())


def test_package_has_no_commercial_keys_or_text(client):
    handover_id = create_handover(client)
    body = client.get(f"/api/v1/handovers/{handover_id}", headers=headers()).json()
    package = body["package"]

    # Keys are compared by whole-key equality (case and separators dropped);
    # free text goes through the same guard the assembler uses (full phrases
    # only), so a legitimate company name containing a short word passes.
    forbidden = {normalise(term) for term in FORBIDDEN_COMMERCIAL_KEYS}
    for path, key, value in walk_keys(package):
        assert normalise(key) not in forbidden, path
    assert_no_commercial_terms(package)

    serialised = json.dumps(package, ensure_ascii=False).lower()
    for term in ("floor_price", "base_price", "discount_rate", "rebate_rate", "底价", "让利", "返点"):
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


def test_a_legitimate_company_name_with_a_short_term_is_accepted():
    """A real company may be called 折扣俱乐部; that is not a leak."""

    package = {
        "company": {
            "company_name": "折扣俱乐部 Discount Club（虚构）",
            "industry": "文创设计",
        },
        "advisor_note": {"text": "客户提到门店常年有折扣活动，希望入驻后一起做联名。"},
        "contract_summary": {"contract_no": "HT-2027-0041", "rent_free_days": 30},
    }
    assert_no_commercial_terms(package)  # must not raise


def test_keys_that_merely_share_a_commercial_word_are_kept():
    """Whole-key equality: price_tier / discount_code are not forbidden keys."""

    package = {
        "pricing_meta": {
            "price_tier": "A",
            "discount_code": "PROMO-2027",
            "net_rate_band": "B",
            "rebate_code": "R-01",
        },
        "contract_summary": {"contract_no": "HT-2027-0041"},
    }
    assert_no_commercial_terms(package)  # must not raise


def test_an_unlisted_summary_key_is_refused_even_with_a_numeric_value():
    """The summary is a closed six-key record, so a synonym cannot slip in."""

    for package in (
        {"contract_summary": {"concession_rate": 0.08}},
        {"contract_summary": {"net_rate_band": 0.08}},
        {"contract_summary": {"contract_no": "HT-2027-0041", "price_tier": "A"}},
        # a nested dict/list cannot hide behind the closed summary either
        {"contract_summary": {"terms": {"floor_price": 100}}},
        {
            "contract_summary": {
                "spaces": [
                    {"unit_code": "A", "workstations": 1, "terms": {"floor_price": 100}}
                ]
            }
        },
    ):
        with pytest.raises(PackageRedactionError) as caught:
            assert_no_commercial_terms(package)
        assert caught.value.details["path"].startswith("$.contract_summary.")


def test_a_phrase_missing_from_the_key_list_is_still_refused_by_value():
    """A synonym key is caught when its value carries the full phrase."""

    for key in ("concession", "margin", "rebate_policy"):
        with pytest.raises(PackageRedactionError):
            assert_no_commercial_terms({"meta": {key: "concession rate 8%"}})


def test_a_bare_short_word_in_a_value_is_not_a_leak():
    for value in ("折扣", "discount", "rebate", "Rebate policy", "会员折扣体系"):
        assert_no_commercial_terms({"advisor_note": {"text": value}})


def test_a_full_commercial_phrase_in_a_value_is_still_refused():
    for value in (
        "底价 42 万",
        "让利 8%",
        "返点 2 个点",
        "折扣率 0.08",
        "折扣 8 折",
        "floor price 420000",
        "discount rate 0.08",
        "concession rate 8%",
        "commission rate 3%",
    ):
        with pytest.raises(PackageRedactionError):
            assert_no_commercial_terms({"advisor_note": {"text": value}})


def test_a_forbidden_key_is_refused_even_with_an_innocent_value():
    for key in ("floor_price", "discount_rate", "rebate", "底价", "让利"):
        with pytest.raises(PackageRedactionError):
            assert_no_commercial_terms({"meta": {key: "n/a"}})
        with pytest.raises(PackageRedactionError):
            assert_no_commercial_terms({"pricing": [{"nested": {key: 1}}]})


def test_redaction_drops_exact_keys_and_keeps_lookalikes():
    cleaned, removed = redact_commercial_terms(
        {"discount": 0.08, "discount_code": "PROMO-2027", "floor_price_cents": 420000}
    )
    assert cleaned == {"discount_code": "PROMO-2027"}
    assert removed == ["$.discount", "$.floor_price_cents"]
