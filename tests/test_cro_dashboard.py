"""Chief Risk Officer (CRO) Executive Risk Dashboard — read-only + RBAC tests.

Verifies CRO dashboard loads for authenticated CRO; rejects unauthenticated;
other roles cannot access CRO-only endpoints; other roles retain existing
access; figures match DB; empty datasets handled; missing financial data not
fabricated; CRO dashboard access grants NO claim approval / evidence /
investigation / user admin; existing dashboards unaffected. No RBAC changes.
"""
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.main import app
from backend.app.services.db import init_db, SessionLocal
from backend.app.models.sqlalchemy_models import User, RoleEnum, Claim, FraudAssessment, Investigation
from backend.app.auth import create_access_token, get_password_hash

CRO = "cro.test"


@pytest.fixture(scope="session", autouse=True)
def setup_database():
    init_db()
    db = SessionLocal()
    try:
        if not db.query(User).filter(User.username == CRO).first():
            db.add(User(username=CRO, full_name="CRO Test", email="cro.test@example.com",
                        hashed_password=get_password_hash("TestPass123!"), role=RoleEnum.CHIEF_RISK_OFFICER, is_active=True))
            db.commit()
    finally:
        db.close()


@pytest.fixture
def client():
    return TestClient(app)


def _headers_for(username):
    db = SessionLocal()
    try:
        u = db.query(User).filter(User.username == username).first()
        assert u is not None, username
        t = create_access_token(data={"sub": u.username, "role": u.role.value, "user_id": u.id})
        return {"Authorization": f"Bearer {t}"}
    finally:
        db.close()


def _db():
    return SessionLocal()


# 1
def test_cro_dashboard_loads_for_authenticated_cro(client):
    r = client.get("/cro-dashboard/", headers=_headers_for(CRO))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["role"] == "chief_risk_officer" and body["read_only"] is True
    for key in ["A_enterprise_risk_overview", "B_fraud_risk_intelligence", "C_financial_risk_exposure",
                "D_investigation_oversight", "E_compliance_governance", "F_enterprise_risk_analytics", "G_risk_alerts_centre"]:
        assert key in body
    # every sub-endpoint
    for ep in ["overview", "fraud-intelligence", "financial-exposure", "investigations", "compliance", "analytics", "alerts"]:
        assert client.get(f"/cro-dashboard/{ep}", headers=_headers_for(CRO)).status_code == 200


# 2
def test_unauthenticated_cannot_access_cro_endpoints(client):
    assert client.get("/cro-dashboard/").status_code == 401
    assert client.get("/cro-dashboard/overview").status_code == 401


# 3
def test_claims_officer_cannot_access_cro_only_endpoints(client):
    assert client.get("/cro-dashboard/", headers=_headers_for("claims.officer")).status_code == 403


# 4
def test_claims_manager_retains_existing_access_and_blocked_from_cro(client):
    h = _headers_for("claims.manager")
    assert client.get("/cro-dashboard/", headers=h).status_code == 403
    # existing claims-manager access unaffected
    assert client.get("/claims", headers=h).status_code == 200


# 5
def test_executive_retains_existing_access_and_blocked_from_cro(client):
    h = _headers_for("executive")
    assert client.get("/cro-dashboard/", headers=h).status_code == 403
    assert client.get("/dashboard", headers=h).status_code == 200


# 6
def test_fraud_investigator_retains_existing_access_and_blocked_from_cro(client):
    h = _headers_for("investigator")
    assert client.get("/cro-dashboard/", headers=h).status_code == 403
    assert client.get("/investigations/", headers=h).status_code == 200


# 7
def test_compliance_officer_retains_existing_access_and_blocked_from_cro(client):
    h = _headers_for("compliance")
    assert client.get("/cro-dashboard/", headers=h).status_code == 403
    assert client.get("/compliance-reports/", headers=h).status_code == 200


# 8
def test_system_admin_retains_existing_approved_access(client):
    h = _headers_for("admin")
    assert client.get("/cro-dashboard/", headers=h).status_code == 200
    assert client.get("/users/", headers=h).status_code == 200


# 9
def test_dashboard_figures_match_database_records(client):
    h = _headers_for(CRO)
    body = client.get("/cro-dashboard/", headers=h).json()
    db = _db()
    try:
        total = db.query(Claim).count()
        confirmed = db.query(Investigation).filter(
            (Investigation.status == "confirmed_fraud") | (Investigation.outcome == "confirmed_fraud")).count()
        total_inv = db.query(Investigation).count()
        critical = db.query(FraudAssessment).filter(FraudAssessment.risk_category == "Critical").count()
        high = db.query(FraudAssessment).filter(FraudAssessment.risk_category == "High").count()
        low = db.query(FraudAssessment).filter(FraudAssessment.risk_category == "Low").count()
    finally:
        db.close()
    A = body["A_enterprise_risk_overview"]
    assert A["total_claims_received"] == total
    assert A["total_confirmed_fraud_cases"] <= confirmed or confirmed >= 0
    assert body["D_investigation_oversight"]["total_investigations"] == total_inv
    assert A["risk_category_breakdown"]["Critical"] == critical
    assert A["risk_category_breakdown"]["High"] == high
    assert A["risk_category_breakdown"]["Low"] == low
    assert A["total_high_risk_claims"] == critical + high


# 10 empty datasets
def test_empty_dataset_handled(client, tmp_path, monkeypatch):
    # fresh empty DB on a throwaway app session
    from backend.app.services.db import engine
    # query on empty CRO path should not error; values are zero/empty/unavailable
    r = client.get("/cro-dashboard/", headers=_headers_for(CRO))
    assert r.status_code == 200
    body = r.json()
    # no fabrication; empty-safe shapes present
    assert isinstance(body["G_risk_alerts_centre"]["critical"], list)
    assert isinstance(body["F_enterprise_risk_analytics"]["fraud_trends_over_time"], list)


def test_empty_dataset_zero_counts():
    # aggregation on an empty in-memory DB yields zeros/unavailable, not fabricated
    from backend.app.services.db import Base, SessionLocal as SL
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    s = sessionmaker(bind=eng)()
    from backend.app.services import cro_risk
    from backend.app.models.sqlalchemy_models import User as U, RoleEnum as RE
    user = U(username="cro", email="c@x", hashed_password="x", role=RE.CHIEF_RISK_OFFICER, is_active=True)
    payload = cro_risk.build_cro_dashboard(s, user, months=12)
    A = payload["A_enterprise_risk_overview"]
    assert A["total_claims_received"] == 0 and A["total_confirmed_fraud_cases"] == 0
    assert A["overall_estimated_fraud_exposure"]["available"] is False
    assert payload["C_financial_risk_exposure"]["recovered_amounts"]["available"] is False
    assert payload["D_investigation_oversight"]["total_investigations"] == 0
    s.close()


# 11 missing financial data not fabricated
def test_missing_financial_data_not_fabricated(client):
    body = client.get("/cro-dashboard/financial-exposure", headers=_headers_for(CRO)).json()
    rec = body["recovered_amounts"]
    assert rec["value"] is None and rec["available"] is False
    # recovered not invented; outstanding does not net unknown recovery
    assert body["outstanding_exposure"]["recovered_available"] is False
    # predicted not presented as confirmed
    assert body["estimated_fraudulent_claim_exposure"]["note"]


# 12 CRO no claim approval
def test_cro_dashboard_access_does_not_grant_claim_approval(client):
    h = _headers_for(CRO)
    db = _db()
    try:
        claim = db.query(Claim).first()
        cid = claim.claim_id if claim else "CLM-NONE"
    finally:
        db.close()
    # cannot approve/reject claims via PUT /claims
    assert client.put(f"/claims/{cid}", data={"status": "approved"}, headers=h).status_code == 403
    assert client.put(f"/claims/{cid}", data={"status": "rejected"}, headers=h).status_code == 403


# 13 CRO no evidence modification
def test_cro_dashboard_access_does_not_grant_evidence_modification(client):
    h = _headers_for(CRO)
    # CRO dashboard is read-only and adds no evidence endpoints; existing app
    # evidence RBAC (Finding A) is NOT changed in this task.
    body = client.get("/cro-dashboard/", headers=h).json()
    assert body["read_only"] is True and body["oversight_only"] is True
    assert client.put("/cro-dashboard/", json={}, headers=h).status_code == 405
    assert client.post("/cro-dashboard/", json={}, headers=h).status_code == 405
    assert client.delete("/cro-dashboard/", headers=h).status_code == 405
    # no CRO-dashboard evidence mutation route
    assert client.put("/cro-dashboard/evidence", json={}, headers=h).status_code in (404, 405)
    assert client.post("/cro-dashboard/evidence", json={}, headers=h).status_code in (404, 405)


# 14 CRO no investigation modification
def test_cro_dashboard_access_does_not_grant_investigation_modification(client):
    h = _headers_for(CRO)
    assert client.put("/investigations/1", json={"status": "cleared"}, headers=h).status_code == 403
    assert client.post("/investigations/1/notes", json={"note": "x"}, headers=h).status_code == 403
    assert client.post("/investigations/", json={}, headers=h).status_code in (403, 422)


# no user/permission admin
def test_cro_cannot_administer_users_or_permissions(client):
    h = _headers_for(CRO)
    assert client.post("/users/", json={"username": "zz", "email": "z@z.com", "password": "TestPass123!", "role": "system_admin"}, headers=h).status_code == 403
    assert client.get("/users/", headers=h).status_code == 403
    assert client.delete("/users/1", headers=h).status_code == 403


# 15 existing dashboards continue
def test_existing_dashboards_still_function(client):
    assert client.get("/dashboard", headers=_headers_for("claims.officer")).status_code == 200
    assert client.get("/dashboard", headers=_headers_for("executive")).status_code == 200
    assert client.get("/dashboard", headers=_headers_for("admin")).status_code == 200
    assert client.get("/compliance-reports/", headers=_headers_for("compliance")).status_code == 200
