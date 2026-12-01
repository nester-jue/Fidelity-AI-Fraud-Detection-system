"""PHASE 6.1 — HTTP-level claims authorization.

Direct API requests cannot bypass permissions. Covers:
* unauthorized retrieval
* unauthorized updates
* cross-organisation access (claim-ID tampering)
* expired tokens
* privilege escalation (role spoofing in the JWT / wrong role)
for BOTH backend.app.api.claims (mounted) and backend.app.api.claims_extended.

No claims/users are fabricated in production data; everything here runs against
an ephemeral throwaway database (tests/conftest.py). AI scores remain advisory;
no automatic claim rejection or fraud declaration is triggered by these checks.
JWT + MFA + tenant isolation + audit logging are preserved (not weakened).
"""
import os
import sys
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.main import app as main_app  # noqa: E402
from backend.app.api import claims_extended  # noqa: E402
from backend.app.auth import create_access_token, get_password_hash  # noqa: E402
from backend.app.services.db import SessionLocal  # noqa: E402
from backend.app.models.sqlalchemy_models import AuditLog, Claim, RoleEnum, User  # noqa: E402
from tests.helpers import make_policy_and_claim  # noqa: E402

PASSWORD = "StrongPassphrase123!"


def _mk_user(db, username, role, org=None, is_active=True):
    u = User(
        username=username,
        full_name=username,
        email=f"{username}@example.invalid",
        hashed_password=get_password_hash(PASSWORD),
        role=role,
        is_active=is_active,
        organisation_id=org,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _token(username, role, org=None, expires_delta=None, extra=None):
    data = {"sub": username, "role": role, "organisation_id": org}
    if extra:
        data.update(extra)
    return {"Authorization": "Bearer " + create_access_token(data=data, expires_delta=expires_delta)}


def _claim(db, ref, org=None, assigned=None, customer_id=None, policy_number=None):
    cust = customer_id or f"CUST-{ref}"
    pol = policy_number or f"POL-{ref}"
    claim = make_policy_and_claim(db, cust, pol, ref, amount=5000.0)
    claim.organisation_id = org
    claim.assigned_officer_id = assigned
    db.commit()
    db.refresh(claim)
    return claim


@pytest.fixture
def main_client():
    return TestClient(main_app)


@pytest.fixture
def ext_client():
    app = FastAPI()
    app.include_router(claims_extended.router)
    return TestClient(app)


# ─────────────────────────────────────────────────────────────
# claims.py (mounted app)
# ─────────────────────────────────────────────────────────────

def test_unauthenticated_retrieval_rejected(main_client):
    res = main_client.get("/claims/CLM-ANY")
    assert res.status_code == 401


def test_expired_token_rejected(main_client):
    db = SessionLocal()
    try:
        u = _mk_user(db, "p61-expired", RoleEnum.CLAIMS_MANAGER)
        claim = _claim(db, "CLM-P61-EXPIRED", org=None)
        headers = _token(u.username, u.role.value, org=None, expires_delta=timedelta(minutes=-10))
        assert main_client.get(f"/claims/{claim.claim_id}", headers=headers).status_code == 401
        # expired token cannot update either
        assert main_client.put(f"/claims/{claim.claim_id}", data={"status": "approved"}, headers=headers).status_code == 401
    finally:
        db.close()


def test_unauthorized_retrieval_other_officer(main_client):
    db = SessionLocal()
    try:
        officer1 = _mk_user(db, "p61-officer1", RoleEnum.CLAIMS_OFFICER, org=1)
        officer2 = _mk_user(db, "p61-officer2", RoleEnum.CLAIMS_OFFICER, org=1)
        claim = _claim(db, "CLM-P61-OTHER", org=1, assigned=officer2.id)
        headers = _token(officer1.username, officer1.role.value, org=1)
        res = main_client.get(f"/claims/{claim.claim_id}", headers=headers)
        assert res.status_code == 403
        # numeric-ID tampering must not bypass ownership
        assert main_client.get(f"/claims/{claim.id}", headers=headers).status_code == 403
    finally:
        db.close()


def test_unauthorized_update_denied(main_client):
    db = SessionLocal()
    try:
        officer1 = _mk_user(db, "p61-upd1", RoleEnum.CLAIMS_OFFICER, org=1)
        officer2 = _mk_user(db, "p61-upd2", RoleEnum.CLAIMS_OFFICER, org=1)
        claim = _claim(db, "CLM-P61-UPD", org=1, assigned=officer2.id)
        headers = _token(officer1.username, officer1.role.value, org=1)
        res = main_client.put(f"/claims/{claim.claim_id}", data={"status": "approved"}, headers=headers)
        assert res.status_code == 403
        db.expire_all()
        assert db.query(Claim).filter(Claim.id == claim.id).first().status != "approved"
    finally:
        db.close()


def test_cross_organisation_access_denied(main_client):
    db = SessionLocal()
    try:
        user_a = _mk_user(db, "p61-orga", RoleEnum.CLAIMS_MANAGER, org=100)
        claim_b = _claim(db, "CLM-P61-ORGB", org=200, assigned=None)
        headers = _token(user_a.username, user_a.role.value, org=100)
        # changing claim id cannot cross tenant for retrieval
        assert main_client.get(f"/claims/{claim_b.claim_id}", headers=headers).status_code == 403
        assert main_client.get(f"/claims/{claim_b.id}", headers=headers).status_code == 403
        # ...nor for updates
        assert main_client.put(f"/claims/{claim_b.claim_id}", data={"status": "approved"}, headers=headers).status_code == 403
    finally:
        db.close()


def test_privilege_escalation_role_spoof_rejected(main_client):
    db = SessionLocal()
    try:
        officer = _mk_user(db, "p61-escal", RoleEnum.CLAIMS_OFFICER, org=1)
        other = _mk_user(db, "p61-escal2", RoleEnum.CLAIMS_OFFICER, org=1)
        claim = _claim(db, "CLM-P61-ESCAL", org=1, assigned=other.id)
        # JWT claims system_admin, but DB role is claims_officer; identity comes from DB.
        headers = _token(officer.username, "system_admin", org=1)
        assert main_client.get(f"/claims/{claim.claim_id}", headers=headers).status_code == 403
        assert main_client.put(f"/claims/{claim.claim_id}", data={"status": "approved"}, headers=headers).status_code == 403
        # forged token signature rejected
        forged = {"Authorization": "Bearer not-a-real-token"}
        assert main_client.get(f"/claims/{claim.claim_id}", headers=forged).status_code == 401
    finally:
        db.close()


def test_wrong_role_cannot_update(main_client):
    db = SessionLocal()
    try:
        compliance = _mk_user(db, "p61-comp", RoleEnum.COMPLIANCE_OFFICER, org=1)
        claim = _claim(db, "CLM-P61-COMP", org=1, assigned=None)
        headers = _token(compliance.username, compliance.role.value, org=1)
        # compliance officer has read/audit access but NOT claim-mutation rights
        assert main_client.get(f"/claims/{claim.claim_id}", headers=headers).status_code == 200
        assert main_client.put(f"/claims/{claim.claim_id}", data={"status": "approved"}, headers=headers).status_code == 403
    finally:
        db.close()


def test_system_admin_authorised_access(main_client):
    db = SessionLocal()
    try:
        admin = _mk_user(db, "p61-admin", RoleEnum.SYSTEM_ADMIN, org=1)
        claim = _claim(db, "CLM-P61-ADMIN", org=1, assigned=None)
        headers = _token(admin.username, admin.role.value, org=1)
        assert main_client.get(f"/claims/{claim.claim_id}", headers=headers).status_code == 200
        res = main_client.put(f"/claims/{claim.claim_id}", data={"status": "in_review"}, headers=headers)
        assert res.status_code == 200
    finally:
        db.close()


def test_fraud_investigator_can_access_investigated_claim(main_client):
    db = SessionLocal()
    try:
        inv = _mk_user(db, "p61-investigator", RoleEnum.FRAUD_INVESTIGATOR, org=1)
        officer = _mk_user(db, "p61-inv-officer", RoleEnum.CLAIMS_OFFICER, org=1)
        claim = _claim(db, "CLM-P61-INV", org=1, assigned=officer.id)
        headers = _token(inv.username, inv.role.value, org=1)
        # investigator not blocked by claims-officer assignment; org-scoped access
        assert main_client.get(f"/claims/{claim.claim_id}", headers=headers).status_code == 200
        # but still cannot reach another organisation's claim
        claim_b = _claim(db, "CLM-P61-INV-B", org=999, assigned=None)
        assert main_client.get(f"/claims/{claim_b.claim_id}", headers=headers).status_code == 403
    finally:
        db.close()


def test_unknown_claim_404(main_client):
    db = SessionLocal()
    try:
        u = _mk_user(db, "p61-unknown", RoleEnum.CLAIMS_MANAGER, org=1)
        headers = _token(u.username, u.role.value, org=1)
        assert main_client.get("/claims/CLM-DOES-NOT-EXIST", headers=headers).status_code == 404
    finally:
        db.close()


# ─────────────────────────────────────────────────────────────
# claims_extended.py (router-level; not reliant on frontend hiding)
# ─────────────────────────────────────────────────────────────

def test_extended_retrieval_requires_auth(ext_client):
    assert ext_client.get("/claims/CLM-X").status_code == 401


def test_extended_expired_token_rejected(ext_client):
    db = SessionLocal()
    try:
        u = _mk_user(db, "p61x-expired", RoleEnum.CLAIMS_MANAGER, org=1)
        claim = _claim(db, "CLM-P61X-EXP", org=1)
        headers = _token(u.username, u.role.value, org=1, expires_delta=timedelta(minutes=-10))
        assert ext_client.get(f"/claims/{claim.claim_id}", headers=headers).status_code == 401
    finally:
        db.close()


def test_extended_unauthorized_retrieval(ext_client):
    db = SessionLocal()
    try:
        officer1 = _mk_user(db, "p61x-off1", RoleEnum.CLAIMS_OFFICER, org=1)
        officer2 = _mk_user(db, "p61x-off2", RoleEnum.CLAIMS_OFFICER, org=1)
        claim = _claim(db, "CLM-P61X-OTHER", org=1, assigned=officer2.id)
        headers = _token(officer1.username, officer1.role.value, org=1)
        assert ext_client.get(f"/claims/{claim.claim_id}", headers=headers).status_code == 403
    finally:
        db.close()


def test_extended_cross_org_denied(ext_client):
    db = SessionLocal()
    try:
        user_a = _mk_user(db, "p61x-orga", RoleEnum.CLAIMS_MANAGER, org=100)
        claim_b = _claim(db, "CLM-P61X-ORGB", org=200)
        headers = _token(user_a.username, user_a.role.value, org=100)
        assert ext_client.get(f"/claims/{claim_b.claim_id}", headers=headers).status_code == 403
        assert ext_client.put(f"/claims/{claim_b.claim_id}", data={"status": "approved"}, headers=headers).status_code == 403
    finally:
        db.close()


def test_extended_update_requires_role_and_owner(ext_client):
    db = SessionLocal()
    try:
        officer1 = _mk_user(db, "p61x-upd1", RoleEnum.CLAIMS_OFFICER, org=1)
        officer2 = _mk_user(db, "p61x-upd2", RoleEnum.CLAIMS_OFFICER, org=1)
        compliance = _mk_user(db, "p61x-comp", RoleEnum.COMPLIANCE_OFFICER, org=1)
        claim = _claim(db, "CLM-P61X-UPD", org=1, assigned=officer2.id)
        # claims officer cannot update another officer's claim
        h1 = _token(officer1.username, officer1.role.value, org=1)
        assert ext_client.put(f"/claims/{claim.claim_id}", data={"status": "approved"}, headers=h1).status_code == 403
        # wrong role cannot update
        hc = _token(compliance.username, compliance.role.value, org=1)
        assert ext_client.put(f"/claims/{claim.claim_id}", data={"status": "approved"}, headers=hc).status_code == 403
        # role spoof in token cannot escalate
        hspoof = _token(officer1.username, "system_admin", org=1)
        assert ext_client.put(f"/claims/{claim.claim_id}", data={"status": "approved"}, headers=hspoof).status_code == 403
    finally:
        db.close()


def test_extended_update_preserves_audit(ext_client):
    db = SessionLocal()
    try:
        officer = _mk_user(db, "p61x-audit", RoleEnum.CLAIMS_OFFICER, org=1)
        claim = _claim(db, "CLM-P61X-AUDIT", org=1, assigned=None)
        headers = _token(officer.username, officer.role.value, org=1)
        res = ext_client.put(f"/claims/{claim.claim_id}", data={"status": "In_Review"}, headers=headers)
        assert res.status_code == 200
        assert res.json()["status"] == "in_review"  # normalised lowercase
        audit = db.query(AuditLog).filter(AuditLog.action == "CLAIM_STATUS_UPDATED",
                                          AuditLog.target == f"Claim:{claim.claim_id}").first()
        assert audit is not None  # audit trail preserved
    finally:
        db.close()
