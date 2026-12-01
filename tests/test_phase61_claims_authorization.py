"""PHASE 6.1 — claims authorization security. Backend-enforced per-claim ownership
+ organisation isolation; not reliant on frontend hiding. No data fabricated.
AI advisory; no auto-reject. Auth/RBAC/JWT/MFA/tenant/audit preserved."""
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.api.claims import assert_claim_access  # noqa: E402
from backend.app.models.sqlalchemy_models import RoleEnum  # noqa: E402


def _claim(assigned=None, org=None, claim_id="CLM-1"):
    return SimpleNamespace(assigned_officer_id=assigned, organisation_id=org, claim_id=claim_id, id=1)


def _user(role, uid=1, org=None):
    return SimpleNamespace(role=role, id=uid, organisation_id=org, is_active=True)


def test_claims_officer_own_claim_allowed():
    assert assert_claim_access(_claim(assigned=1, org=10), _user(RoleEnum.CLAIMS_OFFICER, uid=1, org=10)) is None
    assert assert_claim_access(_claim(assigned=None, org=10), _user(RoleEnum.CLAIMS_OFFICER, uid=1, org=10)) is None  # unassigned


def test_claims_officer_another_officers_claim_denied():
    with pytest.raises(HTTPException) as e:
        assert_claim_access(_claim(assigned=2, org=10), _user(RoleEnum.CLAIMS_OFFICER, uid=1, org=10))
    assert e.value.status_code == 403


def test_claims_officer_another_organisation_denied():
    # changing claim id can't cross tenant; cross-org denied even if unassigned
    with pytest.raises(HTTPException) as e:
        assert_claim_access(_claim(assigned=None, org=99), _user(RoleEnum.CLAIMS_OFFICER, uid=1, org=10))
    assert e.value.status_code == 403
    # no sensitive info leaked in message
    assert "organisation_id" not in str(e.value.detail).lower() and "claim_id" not in str(e.value.detail).lower()


def test_organisation_isolation_for_all_roles():
    for role in (RoleEnum.CLAIMS_OFFICER, RoleEnum.CLAIMS_MANAGER, RoleEnum.FRAUD_INVESTIGATOR,
                 RoleEnum.COMPLIANCE_OFFICER, RoleEnum.MANAGEMENT, RoleEnum.CHIEF_RISK_OFFICER):
        with pytest.raises(HTTPException):
            assert_claim_access(_claim(org=99), _user(role, org=10))
    # user in no org cannot read org-scoped claim
    with pytest.raises(HTTPException):
        assert_claim_access(_claim(org=10), _user(RoleEnum.CLAIMS_OFFICER, org=None))


def test_system_admin_authorised_administrative_access():
    assert assert_claim_access(_claim(assigned=2, org=99), _user(RoleEnum.SYSTEM_ADMIN, uid=1, org=10)) is None
    assert assert_claim_access(_claim(assigned=2, org=99), _user(RoleEnum.SYSTEM_ADMIN, uid=1, org=10), require_owner=True) is None


def test_claims_manager_access():
    assert assert_claim_access(_claim(assigned=2, org=10), _user(RoleEnum.CLAIMS_MANAGER, uid=1, org=10)) is None
    assert assert_claim_access(_claim(assigned=2, org=10), _user(RoleEnum.CLAIMS_MANAGER, uid=1, org=10), require_owner=True) is None


def test_fraud_investigator_org_scoped():
    assert assert_claim_access(_claim(assigned=2, org=10), _user(RoleEnum.FRAUD_INVESTIGATOR, uid=1, org=10)) is None
    with pytest.raises(HTTPException):
        assert_claim_access(_claim(org=99), _user(RoleEnum.FRAUD_INVESTIGATOR, org=10))


def test_compliance_org_scoped():
    assert assert_claim_access(_claim(org=10), _user(RoleEnum.COMPLIANCE_OFFICER, org=10)) is None
    with pytest.raises(HTTPException):
        assert_claim_access(_claim(org=99), _user(RoleEnum.COMPLIANCE_OFFICER, org=10))


def test_unauthorised_update_denied():
    # claims officer cannot update another officer's claim
    with pytest.raises(HTTPException) as e:
        assert_claim_access(_claim(assigned=2, org=10), _user(RoleEnum.CLAIMS_OFFICER, uid=1, org=10), require_owner=True)
    assert e.value.status_code == 403
    # cross-org update denied
    with pytest.raises(HTTPException):
        assert_claim_access(_claim(assigned=1, org=99), _user(RoleEnum.CLAIMS_OFFICER, uid=1, org=10), require_owner=True)


def test_single_tenant_null_org_does_not_block():
    # claim not org-scoped + user not org-scoped (single-tenant legacy): no false block
    assert assert_claim_access(_claim(org=None), _user(RoleEnum.CLAIMS_MANAGER, org=None)) is None
    # claims_officer ownership still applies
    assert assert_claim_access(_claim(assigned=1, org=None), _user(RoleEnum.CLAIMS_OFFICER, uid=1, org=None)) is None


def test_claims_extended_wired():
    src = open(os.path.join(os.path.dirname(__file__), "..", "backend", "app", "api", "claims_extended.py"), encoding="utf-8").read()
    assert "assert_claim_access" in src
    # get_claim + update enforce it
    assert src.count("assert_claim_access(") >= 2
