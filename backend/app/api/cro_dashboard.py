"""Chief Risk Officer (CRO) Executive Risk Dashboard API — READ-ONLY.

Dedicated CRO-specific read-only aggregation endpoints. NOT a duplicate: it
reuses existing models, tenant isolation, existing services and existing
authorized data; it grants NOTHING. The CRO dashboard is oversight/monitoring
only and does NOT grant claim approval, evidence modification, investigation
modification, user administration or permission administration. Existing RBAC
is unchanged. Backend authorization is authoritative (not frontend visibility).

Roles allowed: `chief_risk_officer` (+ `system_admin` via require_roles'
existing admin bypass = system_admin retains existing approved access).
NOT changing the previously-audited RBAC findings.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..core.config import settings
from ..dependencies import require_roles
from ..models.sqlalchemy_models import RoleEnum, User
from ..services.db import get_db
from ..services import cro_risk

router = APIRouter(prefix="/cro-dashboard", tags=["CRO Executive Risk Dashboard"])

# CRO-specific read-only access. require_roles always passes system_admin
# (existing approved access); no other role is added.
_cro_access = require_roles([RoleEnum.CHIEF_RISK_OFFICER])

_MAX_MONTHS = 36


def _months(months: Optional[int]) -> int:
    """Validate date-range filter."""
    if months is None:
        return 12
    try:
        m = int(months)
    except (TypeError, ValueError):
        return 12
    return max(1, min(_MAX_MONTHS, m))


@router.get("", summary="CRO Executive Risk Dashboard — full read-only payload")
@router.get("/", summary="CRO Executive Risk Dashboard — full read-only payload")
async def cro_dashboard(
    months: Optional[int] = Query(12, description="Trend window in months (1-36); validated"),
    db: Session = Depends(get_db),
    current_user: User = Depends(_cro_access),
):
    return cro_risk.build_cro_dashboard(db, current_user, months=_months(months))


@router.get("/overview", summary="A. Enterprise Risk Overview KPIs (read-only)")
async def cro_overview(db: Session = Depends(get_db), current_user: User = Depends(_cro_access)):
    return cro_risk.build_cro_dashboard(db, current_user)["A_enterprise_risk_overview"]


@router.get("/fraud-intelligence", summary="B. Fraud Risk Intelligence (read-only)")
async def cro_fraud_intelligence(db: Session = Depends(get_db), current_user: User = Depends(_cro_access)):
    return cro_risk.build_cro_dashboard(db, current_user)["B_fraud_risk_intelligence"]


@router.get("/financial-exposure", summary="C. Financial Risk Exposure (read-only)")
async def cro_financial_exposure(
    months: Optional[int] = Query(12),
    db: Session = Depends(get_db),
    current_user: User = Depends(_cro_access),
):
    return cro_risk.build_cro_dashboard(db, current_user, months=_months(months))["C_financial_risk_exposure"]


@router.get("/investigations", summary="D. Investigation Oversight (read-only)")
async def cro_investigations(db: Session = Depends(get_db), current_user: User = Depends(_cro_access)):
    return cro_risk.build_cro_dashboard(db, current_user)["D_investigation_oversight"]


@router.get("/compliance", summary="E. Compliance and Governance Overview (read-only)")
async def cro_compliance(db: Session = Depends(get_db), current_user: User = Depends(_cro_access)):
    return cro_risk.build_cro_dashboard(db, current_user)["E_compliance_governance"]


@router.get("/analytics", summary="F. Enterprise Risk Analytics (read-only)")
async def cro_analytics(
    months: Optional[int] = Query(12),
    db: Session = Depends(get_db),
    current_user: User = Depends(_cro_access),
):
    return cro_risk.build_cro_dashboard(db, current_user, months=_months(months))["F_enterprise_risk_analytics"]


@router.get("/alerts", summary="G. Risk Alerts Centre (read-only)")
async def cro_alerts(db: Session = Depends(get_db), current_user: User = Depends(_cro_access)):
    return cro_risk.build_cro_dashboard(db, current_user)["G_risk_alerts_centre"]
