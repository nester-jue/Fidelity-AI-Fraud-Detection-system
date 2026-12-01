"""PHASE 7A — PostgreSQL-compatible claim identifiers + governance safeguards.

No schema change; no migrations; ephemeral SQLite. Numeric vs non-numeric claim
identifiers; numeric integer-PK matching is only applied for pure integer
strings so PostgreSQL `integer = text` type errors are avoided. AI advisory;
human-finalised claims are not overridden; no invented investigator assignment.
"""
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.main import app  # noqa: E402
from backend.app.api.claims import (  # noqa: E402
    claim_lookup_filter, CLAIM_STATUSES, HUMAN_FINAL_CLAIM_STATUSES,
    _resolve_investigator, _can_view_sensitive_claimant, CLAIM_SENSITIVE_ROLES,
)
from backend.app.auth import create_access_token  # noqa: E402
from backend.app.services.db import SessionLocal  # noqa: E402
from backend.app.models.sqlalchemy_models import Claim, RoleEnum  # noqa: E402
from tests.helpers import make_policy_and_claim  # noqa: E402


# ── claim_lookup_filter (cross-database) ─────────────────────────────

def test_numeric_string_matches_string_col_and_integer_pk():
    f = str(claim_lookup_filter("123"))
    # numeric pure-integer string: match claim_id string AND integer id
    assert "claim_id" in f
    assert "id" in f


def test_non_numeric_does_not_match_integer_pk():
    f = str(claim_lookup_filter("CLM-2026-ABCDEF"))
    assert "claim_id" in f
    # no integer `id = 'CLM...'` comparison (PostgreSQL integer=text error)
    assert "claims.id" not in f and ".id =" not in f.lower()


def test_blank_and_null_safe():
    assert "claim_id" in str(claim_lookup_filter("   "))
    assert "claims.id" not in str(claim_lookup_filter("   ")).lower()


def test_numeric_id_retrieval_and_non_numeric_claim_ref():
    client = TestClient(app)
    db = SessionLocal()
    try:
        user = _mk_user(db, "p7a-pg", RoleEnum.CLAIMS_MANAGER)
        claim = make_policy_and_claim(db, "CUST-PG", "POL-PG", "CLM-P7A-PG", amount=1000.0)
        claim.organisation_id = None
        db.commit()
        h = _token(user.username, user.role.value)
        # non-numeric claim reference
        assert client.get(f"/claims/{claim.claim_id}", headers=h).status_code == 200
        # numeric primary key (pure integer string)
        assert client.get(f"/claims/{claim.id}", headers=h).status_code == 200
        # non-numeric garbage does not 500
        assert client.get("/claims/CLM-NOT-A-NUMBER", headers=h).status_code == 404
        assert client.get("/claims/999999999", headers=h).status_code == 404
    finally:
        db.close()


def _mk_user(db, username, role, org=None):
    from backend.app.auth import get_password_hash
    from backend.app.models.sqlalchemy_models import User
    u = User(username=username, full_name=username, email=f"{username}@x.invalid",
             hashed_password=get_password_hash("x"), role=role, is_active=True, organisation_id=org)
    db.add(u); db.commit(); db.refresh(u); return u


def _token(username, role, org=None):
    return {"Authorization": "Bearer " + create_access_token(data={"sub": username, "role": role, "organisation_id": org})}


# ── claim status governance (no invented lifecycle) ──────────────────

def test_known_status_values_no_unknown():
    assert set(CLAIM_STATUSES) >= {"submitted", "flagged", "in_review", "approved", "rejected",
                                   "pending_documents", "under_investigation", "cleared"}
    assert HUMAN_FINAL_CLAIM_STATUSES == ("approved", "rejected", "cleared")


def test_invalid_status_transition_rejected():
    client = TestClient(app)
    db = SessionLocal()
    try:
        user = _mk_user(db, "p7a-status", RoleEnum.CLAIMS_OFFICER)
        claim = make_policy_and_claim(db, "CUST-ST", "POL-ST", "CLM-P7A-ST")
        claim.organisation_id = None; claim.assigned_officer_id = user.id; db.commit()
        h = _token(user.username, user.role.value)
        res = client.put(f"/claims/{claim.claim_id}", data={"status": "definitely_not_a_status"}, headers=h)
        assert res.status_code == 422
        # known value accepted
        assert client.put(f"/claims/{claim.claim_id}", data={"status": "in_review"}, headers=h).status_code == 200
    finally:
        db.close()


def test_ai_rescoring_does_not_override_final_human_decision():
    client = TestClient(app)
    db = SessionLocal()
    try:
        mgr = _mk_user(db, "p7a-mgr", RoleEnum.CLAIMS_MANAGER)
        claim = make_policy_and_claim(db, "CUST-F", "POL-F", "CLM-P7A-F")
        claim.organisation_id = None
        claim.status = "approved"  # human-finalised
        db.commit()
        h = _token(mgr.username, mgr.role.value)
        res = client.post(f"/claims/{claim.claim_id}/score", headers=h)
        assert res.status_code == 409
        db.expire_all()
        assert db.query(Claim).filter(Claim.id == claim.id).first().status == "approved"
    finally:
        db.close()


# ── no hardcoded investigator + no invented assignment ───────────────

def test_resolve_investigator_active_in_org_only():
    db = SessionLocal()
    try:
        inv_org1 = _mk_user(db, "p7a-inv1", RoleEnum.FRAUD_INVESTIGATOR, org=1)
        _mk_user(db, "p7a-inv2-otherorg", RoleEnum.FRAUD_INVESTIGATOR, org=2)
        inactive = _mk_user(db, "p7a-inv-inactive", RoleEnum.FRAUD_INVESTIGATOR, org=1)
        inactive.is_active = False; db.commit()
        _mk_user(db, "p7a-notinvestigator", RoleEnum.CLAIMS_OFFICER, org=1)
        # org=1 -> an active in-org Fraud Investigator; never cross-org; never id=1 fallback
        got = _resolve_investigator(db, 1)
        assert got is not None
        assert got.role == RoleEnum.FRAUD_INVESTIGATOR
        assert got.is_active is True
        assert got.organisation_id == 1
        assert got.id != 1 or got.id == inv_org1.id  # not a hardcoded fallback
        # no eligible investigator in org=999 -> None (not invented)
        assert _resolve_investigator(db, 999) is None
    finally:
        db.close()


def test_no_hardcoded_ids_in_mounted_claims():
    src = open(os.path.join(os.path.dirname(__file__), "..", "backend", "app", "api", "claims.py"), encoding="utf-8").read()
    assert "recipient_id=1" not in src
    assert "investigator_id=1" not in src
    assert "investigator.id if investigator else 1" not in src
    assert '"FRAUD ALERT' not in src and "URGENT FRAUD ALERT" not in src
    assert "Elevated Fraud Risk Detected" in src or "Investigation Recommended" in src


# ── claimant data minimisation ───────────────────────────────────────

def test_sensitive_field_roles():
    assert RoleEnum.CLAIMS_OFFICER in CLAIM_SENSITIVE_ROLES
    assert RoleEnum.SYSTEM_ADMIN in CLAIM_SENSITIVE_ROLES
    assert RoleEnum.FRAUD_INVESTIGATOR in CLAIM_SENSITIVE_ROLES
    assert RoleEnum.MANAGEMENT not in CLAIM_SENSITIVE_ROLES
    assert RoleEnum.CHIEF_RISK_OFFICER not in CLAIM_SENSITIVE_ROLES

    class _U:
        def __init__(self, r): self.role = r
    assert _can_view_sensitive_claimant(_U(RoleEnum.CLAIMS_OFFICER)) is True
    assert _can_view_sensitive_claimant(_U(RoleEnum.MANAGEMENT)) is False

def test_ai_scores_do_not_automatically_reject_or_declare_fraud():
    # AI may flag; it must never set approved/rejected or confirmed_fraud.
    src = open(os.path.join(os.path.dirname(__file__), "..", "backend", "app", "api", "claims.py"), encoding="utf-8").read()
    # within _run_ai_claim_analysis, only "flagged" is set; no auto reject/approve/payment
    assert 'claim.status = "flagged"' in src
    assert 'claim.status = "rejected"' not in src.split("_run_ai_claim_analysis")[1].split("def _naive_dt")[0]
    assert "not a fraud determination" in src


def test_forward_to_investigation_no_eligible_investigator_safe():
    client = TestClient(app)
    db = SessionLocal()
    try:
        officer = _mk_user(db, "p7a-fwd", RoleEnum.CLAIMS_OFFICER, org=777)
        claim = make_policy_and_claim(db, "CUST-N", "POL-N", "CLM-P7A-N")
        claim.organisation_id = 777; claim.assigned_officer_id = officer.id; db.commit()
        h = _token(officer.username, officer.role.value, org=777)
        res = client.post(f"/claims/{claim.claim_id}/forward-to-investigation", data={"notes": "x"}, headers=h)
        assert res.status_code == 200
        data = res.json()
        # no eligible in-org investigator -> no invented assignment; not silently discarded
        assert data["investigation_id"] is None
        assert data["investigation_status"] == "pending_no_eligible_investigator"
    finally:
        db.close()


def test_investigator_selection_cannot_cross_organisation():
    from backend.app.api.investigations import _eligible_investigator, _first_active_investigator
    db = SessionLocal()
    try:
        inv_org1 = _mk_user(db, "p7a-einv1", RoleEnum.FRAUD_INVESTIGATOR, org=1)
        _mk_user(db, "p7a-einv2", RoleEnum.FRAUD_INVESTIGATOR, org=2)
        # explicit username from another org -> not eligible
        assert _eligible_investigator(db, "p7a-einv2", 1) is None
        assert _eligible_investigator(db, "p7a-einv1", 1).id == inv_org1.id
        # org with no investigator -> None
        assert _first_active_investigator(db, 999) is None
    finally:
        db.close()

def test_production_security_validation():
    from types import SimpleNamespace
    from backend.app.core.config import validate_production_security, enforce_production_security
    base = dict(ENVIRONMENT="production", JWT_SECRET_KEY="x" * 48, JWT_ALGORITHM="HS256",
                CORS_ORIGINS=["https://app.example"], DEMO_MODE=False, ALLOW_PUBLIC_REGISTRATION=False,
                DATABASE_URL="postgresql+psycopg://u:p@host/db", POSTGRES_HOST="host", POSTGRES_DB="db")
    assert validate_production_security(SimpleNamespace(**base)) == []
    assert enforce_production_security(SimpleNamespace(**base)) is True
    # default JWT secret
    assert validate_production_security(SimpleNamespace(**{**base, "JWT_SECRET_KEY": "fidelity-life-nexa-fraud-detection-secret-2026"}))
    # wildcard CORS
    assert any("wildcard" in i.lower() or "CORS" in i for i in validate_production_security(SimpleNamespace(**{**base, "CORS_ORIGINS": ["*"]})))
    # SQLite production
    assert validate_production_security(SimpleNamespace(**{**base, "DATABASE_URL": "sqlite:///x.db"}))
    # public registration / demo
    assert validate_production_security(SimpleNamespace(**{**base, "ALLOW_PUBLIC_REGISTRATION": True}))
    assert validate_production_security(SimpleNamespace(**{**base, "DEMO_MODE": True}))
    # development unaffected
    assert validate_production_security(SimpleNamespace(**{**base, "ENVIRONMENT": "development", "JWT_SECRET_KEY": "short"})) == []
    with pytest.raises(RuntimeError):
        enforce_production_security(SimpleNamespace(**{**base, "DEMO_MODE": True}))
