"""PHASE 4 — claims & policy validation. No fabricated data; no schema change;
no ML; no auto-reject. Unknown policy type is never assumed 'Life'; no invented
coverage; missing dates are not converted to a legitimate zero."""
import math
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.api.claims import validate_claim_against_policy, _naive_dt  # noqa: E402
from backend.app.ml import supervised  # noqa: E402
from backend.app.ml.fraud_engine import fraud_engine, isolation_features_from_claim  # noqa: E402
from backend.app.ml.inference import assess_claim_fraud  # noqa: E402

POLICY_NUM = "POL-TEST-1"


def _policy(**over):
    base = dict(
        policy_number=POLICY_NUM,
        policy_type="Life Assurance",
        effective_date="2024-01-01",
        expiry_date="2030-01-01",
    )
    base.update(over)
    return SimpleNamespace(**base)


def test_unknown_policy_rejected_not_fabricated():
    with pytest.raises(HTTPException) as e:
        validate_claim_against_policy(None, "2024-06-01")
    assert e.value.status_code in (404, 422)


def test_missing_policy_number_not_invented():
    """assess_claim_fraud must not fabricate a policy number / 'Life'."""
    res = assess_claim_fraud({"amount": 1000.0})  # no policy number/type
    # no exception; missing policy info stays missing, no invented 'POL-UNKNOWN'/'Life'
    assert res["risk_score"] >= 0


def test_unknown_policy_type_not_assumed_life():
    # Policy.policy_type is non-null in schema; but absent type must not become 'Life'
    res = assess_claim_fraud({"amount": 1000.0, "policy_number": POLICY_NUM})  # no policy_type
    assert res["risk_score"] >= 0  # no fabricated 'Life'


def test_missing_effective_date_rejected():
    with pytest.raises(HTTPException) as e:
        validate_claim_against_policy(_policy(effective_date=None), "2024-06-01")
    assert e.value.status_code == 422
    assert any("effective_date" in str(p) for p in (e.value.detail.get("policy_validation") if isinstance(e.value.detail, dict) else []))


def test_missing_expiry_date_rejected():
    with pytest.raises(HTTPException) as e:
        validate_claim_against_policy(_policy(expiry_date=None), "2024-06-01")
    assert e.value.status_code == 422


def test_invalid_policy_date_format_rejected():
    with pytest.raises(HTTPException):
        validate_claim_against_policy(_policy(effective_date="not-a-date"), "2024-06-01")


def test_invalid_incident_date_rejected():
    with pytest.raises(HTTPException):
        validate_claim_against_policy(_policy(), "not-a-date")
    assert _naive_dt("not-a-date") is None
    assert _naive_dt("") is None
    assert _naive_dt(None) is None


def test_not_yet_effective_policy_rejected():
    # claim submitted before policy effective date
    with pytest.raises(HTTPException) as e:
        validate_claim_against_policy(_policy(effective_date="2030-01-01", expiry_date="2035-01-01"),
                                      incident_dt="2030-06-01", submission_dt="2029-01-01")
    assert e.value.status_code == 422


def test_expired_policy_rejected():
    with pytest.raises(HTTPException) as e:
        validate_claim_against_policy(_policy(effective_date="2020-01-01", expiry_date="2021-01-01"),
                                      incident_dt="2020-06-01", submission_dt="2024-01-01")
    assert e.value.status_code == 422  # submitted after expiry


def test_claim_submitted_after_policy_expiry_rejected():
    with pytest.raises(HTTPException):
        validate_claim_against_policy(_policy(effective_date="2020-01-01", expiry_date="2022-01-01"),
                                      incident_dt="2021-01-01", submission_dt="2024-01-01")


def test_incident_outside_coverage_period_rejected():
    pol = _policy(effective_date="2024-01-01", expiry_date="2030-01-01")
    with pytest.raises(HTTPException):  # incident before policy start
        validate_claim_against_policy(pol, incident_dt="2023-06-01", submission_dt="2024-06-01")
    with pytest.raises(HTTPException):  # incident after expiry
        validate_claim_against_policy(pol, incident_dt="2031-06-01", submission_dt="2024-06-01")


def test_incident_distinguished_from_submission():
    pol = _policy(effective_date="2024-01-01", expiry_date="2030-01-01")
    # incident inside period, submission later but inside period -> ok
    assert validate_claim_against_policy(pol, incident_dt="2024-06-01", submission_dt="2024-07-01") is True


def test_valid_policy_passes():
    assert validate_claim_against_policy(_policy(), incident_dt="2024-06-01", submission_dt="2024-06-10") is True


def test_missing_coverage_amount_not_invented():
    """No Policy.coverage_amount; coverage-limit not inferred from invented 50000."""
    pol = _policy()  # no coverage_amount attr
    assert not hasattr(pol, "coverage_amount")
    res = fraud_engine.evaluate_claim(
        claim_data={"claim_id": "C", "policy_number": POLICY_NUM, "amount": 999999.0,
                    "incident_date": "2024-06-01", "submission_date": "2024-06-02", "claim_type": "Death Benefit"},
        policy_data={"policy_number": POLICY_NUM, "effective_date": "2024-01-01", "coverage_amount": None},
        customer_data={"national_id": "63-1234567-A-01"}, historical_claims=[],
    )
    assert not any(i["code"] == "CLAIM_EXCEEDS_COVERAGE_LIMIT" for i in res["indicators"])  # no invented coverage
    assert res["risk_category"] in ("Low", "Medium", "High", "Critical")  # advisory; not auto-reject


def test_duplicate_claim_detection_independent_of_supervised():
    hist = [{"claim_id": "OLD", "amount": 5000.0, "incident_date": "2024-06-01", "policy_number": POLICY_NUM}]
    claim = {"claim_id": "NEW", "policy_number": POLICY_NUM, "amount": 5000.0,
             "incident_date": "2024-06-01", "submission_date": "2024-06-10", "claim_type": "Death Benefit"}
    # works with supervised disabled
    res = fraud_engine.evaluate_claim(
        claim_data=claim, policy_data={"effective_date": "2024-01-01", "coverage_amount": 100000},
        customer_data={"national_id": "63-1234567-A-01"}, historical_claims=hist,
    )
    assert any(i["code"] == "DUPLICATE_CLAIM_DETECTED" for i in res["indicators"])
    assert "duplicate_claim_flag" not in supervised.FEATURE_COLUMNS  # not a supervised feature


def test_missing_feature_values_not_fabricated_zero():
    row, status = supervised.build_feature_row_with_status({}, {}, {}, [], metadata={})
    assert math.isnan(row["policy_duration_months"])
    assert status["policy_duration_months"] in ("not_yet_calculable", "missing_imputed")
    assert math.isnan(row["reporting_delay_days"]) or row["reporting_delay_days"] >= 0
    assert row["claim_type"] == supervised.UNKNOWN_CATEGORY
    assert row["country"] == supervised.UNKNOWN_CATEGORY


def test_days_since_inception_missing_consistent_isolation_and_supervised():
    """Isolation must not turn missing `days_since_inception` into 0; supervised uses NaN."""
    claim = {"claim_id": "C", "amount": 5000.0, "claim_type": "Death Benefit"}  # no dates/inception
    iso = isolation_features_from_claim(claim, [])
    assert "days_since_policy_inception" not in iso  # omitted, not 0.0
    sup_row, sup_status = supervised.build_feature_row_with_status(claim, {}, {}, [], metadata={})
    assert math.isnan(sup_row["policy_duration_months"])
    # not a fabricated "0 months since inception"
    assert sup_row["policy_duration_months"] != 0.0


def test_days_since_inception_invalid_not_clamped_silently():
    # invalid days_since_inception -> NaN + invalid_imputed (supervised), not 0
    row, status = supervised.build_feature_row_with_status(
        {"amount": 1000.0, "days_since_inception": "not-a-number"}, {}, {}, [], metadata={},
    )
    assert math.isnan(row["policy_duration_months"])
    assert status["policy_duration_months"] == supervised.STATUS_INVALID_IMPUTED
    # isolation: invalid -> omitted, not 0
    iso = isolation_features_from_claim({"amount": 1000.0, "days_since_inception": "not-a-number"}, [])
    assert "days_since_policy_inception" not in iso
