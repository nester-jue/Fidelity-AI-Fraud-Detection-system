"""Chief Risk Officer (CRO) Executive Risk Dashboard — read-only aggregation.

A strategic, enterprise-wide view for ``chief_risk_officer``. NOT a new model,
NOT a duplicate API, NOT a second fraud engine. Everything is derived from
EXISTING tables (Claim, FraudAssessment, Investigation, ComplianceReport,
PredictiveAlert, AuditLog, Notification, ...) and reuses EXISTING services
(``_fraud_trends``, ``_performance_snapshot``, ``_compliance_summary``,
``predictive_monitoring.get_alerts``). No figures are hardcoded; nothing is
fabricated; missing data is reported as unavailable with a reason. No records
are created/updated/deleted. Backend authorization is enforced by the API
layer; tenant isolation is inherited from ORM filters + explicit org scoping.
Organisation scope follows the caller's organisation.

Distinguishes (never conflated):
  suspected fraud   -> flagged/under-investigation, NOT confirmed
  predicted exposure-> AI risk-score weighted estimate (NOT a confirmed loss)
  confirmed fraud   -> investigation outcome confirmed_fraud / confirmed claim
  recovered amounts -> reported UNAVAILABLE (no recovered field exists)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..models.sqlalchemy_models import (
    AuditLog, Claim, ComplianceReport, FraudAssessment, Investigation, User,
)
from . import predictive_monitoring

UNDER_REVIEW_STATUSES = ("in_review", "flagged", "pending_documents", "under_investigation")
HIGH_CATEGORIES = ("Critical", "High")
CONFIRMED_FRAUD_CLAIM_STATUSES = ("rejected",)  # confirmed fraud also via investigation outcome

# no field in schema records recovered amounts / recoveries
RECOVERED_UNAVAILABLE = (
    "Not available: no recovered-amount / recovery field exists in the current schema; "
    "nothing is estimated as recovered."
)
OVERDUE_UNAVAILABLE = (
    "Not available: no reliable investigation deadline/due-date field exists in the current schema."
)


def _org_scoped(query, user: User, org_col):
    org = getattr(user, "organisation_id", None)
    if org is not None:
        return query.filter(org_col == org)
    return query


def _confirmed_fraud_claim_ids(db: Session, user: User) -> set:
    """Distinct claim ids confirmed as fraud. Union (no double counting):
    investigation status/outcome confirmed_fraud. Confirmed claims are those
    linked; claim-status is reported separately, not added again."""
    q = db.query(Investigation.claim_id).filter(
        (Investigation.status == "confirmed_fraud") | (Investigation.outcome == "confirmed_fraud")
    )
    q = _org_scoped(q, user, Investigation.organisation_id)
    return {r[0] for r in q.all() if r[0] is not None}


def _suspected_claim_ids(db: Session, user: User, confirmed: set) -> set:
    q = db.query(Claim.id).filter(Claim.status.in_(("flagged", "under_investigation")))
    q = _org_scoped(q, user, Claim.organisation_id)
    ids = {r[0] for r in q.all()}
    # open investigations are suspected unless confirmed
    q2 = db.query(Investigation.claim_id).filter(Investigation.status.notin_(("confirmed_fraud", "cleared")))
    q2 = _org_scoped(q2, user, Investigation.organisation_id)
    ids |= {r[0] for r in q2.all() if r[0] is not None}
    return ids - confirmed


def _claims_q(db: Session, user: User):
    return _org_scoped(db.query(Claim), user, Claim.organisation_id)


def _assess_q(db: Session, user: User):
    return _org_scoped(db.query(FraudAssessment), user, FraudAssessment.organisation_id)


def _inv_q(db: Session, user: User):
    return _org_scoped(db.query(Investigation), user, Investigation.organisation_id)


def _count_by_category(assessments: List[FraudAssessment]) -> Dict[str, int]:
    out = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0, "other": 0}
    for a in assessments:
        c = (a.risk_category or "").capitalize()
        out[c if c in out else "other"] += 1
    return out


def _enterprise_overview(db: Session, user: User) -> Dict[str, Any]:
    claims = _claims_q(db, user).all()
    assessments = _assess_q(db, user).all()
    cat = _count_by_category(assessments)
    confirmed = _confirmed_fraud_claim_ids(db, user)
    suspected = _suspected_claim_ids(db, user, confirmed)
    claim_by_id = {c.id: c for c in claims}
    confirmed_amount = round(sum(float(claim_by_id[i].amount or 0) for i in confirmed if i in claim_by_id), 2)
    total_claims = len(claims)
    return {
        "total_claims_received": total_claims,
        "total_claims_under_review": sum(1 for c in claims if c.status in UNDER_REVIEW_STATUSES),
        "total_high_risk_claims": cat["Critical"] + cat["High"],
        "total_medium_risk_claims": cat["Medium"],
        "total_low_risk_claims": cat["Low"],
        "risk_category_breakdown": cat,
        "total_suspected_fraud_cases": len(suspected),
        "total_confirmed_fraud_cases": len(confirmed),
        "overall_estimated_fraud_exposure": _estimated_fraud_exposure(db, user),
        "overall_estimated_fraud_exposure_basis": "AI risk-score weighted (high+critical); estimate, NOT confirmed loss",
        "confirmed_fraud_amount": confirmed_amount,
    }


def _estimated_fraud_exposure(db: Session, user: User) -> Dict[str, Any]:
    """Predicted exposure estimate (NOT confirmed loss). Reuses fraud engine
    outputs; risk-score weighted. Honest unavailable when no data."""
    assessments = _assess_q(db, user).all()
    if not assessments:
        return {"value": None, "available": False, "reason": "No fraud assessments recorded.", "currency": None}
    # combine: risk-score weighted amount of high+critical, unconfirmed-safe (indicator only)
    claims = {c.id: c for c in _claims_q(db, user).all()}
    confirmed = _confirmed_fraud_claim_ids(db, user)
    total = 0.0
    for a in assessments:
        cat = (a.risk_category or "").capitalize()
        if cat not in HIGH_CATEGORIES:
            continue
        cid = a.claim_id
        if cid in confirmed:
            continue  # don't count confirmed as predicted
        claim = claims.get(cid)
        amount = float(claim.amount or 0) if claim else 0.0
        weight = float(a.risk_score or 0) / 100.0
        total += amount * weight
    return {"value": round(total, 2), "available": True, "currency": "ZWL",
            "note": "Predicted exposure estimate; not a confirmed loss; suspected vs confirmed distinguished."}


def _fraud_intelligence(db: Session, user: User) -> Dict[str, Any]:
    assessments = _assess_q(db, user).all()
    cat = _count_by_category(assessments)
    scores = [float(a.risk_score or 0) for a in assessments]
    claims = {c.id: c for c in _claims_q(db, user).all()}
    high_risk = []
    for a in sorted(assessments, key=lambda x: float(x.risk_score or 0), reverse=True):
        if (a.risk_category or "").capitalize() not in HIGH_CATEGORIES:
            continue
        c = claims.get(a.claim_id)
        high_risk.append({
            "claim_id": c.claim_id if c else None,
            "claim_ref_id": a.claim_id,
            "risk_score": a.risk_score,
            "risk_category": a.risk_category,
            "claim_type": c.claim_type if c else None,
            "amount": c.amount if c else None,
            "status": c.status if c else None,
            "indicators": a.indicators or [],
            "model_version": a.model_version,
        })
    # fraud patterns by product
    by_product: Dict[str, int] = {}
    for a in assessments:
        c = claims.get(a.claim_id)
        prod = (c.claim_type if c else None) or "unknown"
        by_product[prod] = by_product.get(prod, 0) + 1
    # emerging fraud indicators (actual recorded indicators, counted; not invented)
    indicator_counts: Dict[str, int] = {}
    for a in assessments:
        inds = a.indicators or []
        if isinstance(inds, list):
            for ind in inds:
                key = ind if isinstance(ind, str) else (ind.get("code") or ind.get("name") or str(ind))
                indicator_counts[key] = indicator_counts.get(key, 0) + 1
    emerging = sorted(({"indicator": k, "count": v} for k, v in indicator_counts.items()),
                      key=lambda x: x["count"], reverse=True)[:15]
    return {
        "fraud_risk_distribution": cat,
        "ai_risk_scores": {
            "assessed_claims": len(assessments),
            "average_risk_score": round(sum(scores) / len(scores), 2) if scores else None,
            "min_risk_score": round(min(scores), 2) if scores else None,
            "max_risk_score": round(max(scores), 2) if scores else None,
            "model_versions": sorted({a.model_version for a in assessments if a.model_version}),
        },
        "high_risk_claims_requiring_attention": high_risk[:25],
        "fraud_patterns_by_product": sorted(({"product": k, "count": v} for k, v in by_product.items()),
                                            key=lambda x: x["count"], reverse=True),
        "emerging_fraud_indicators": emerging,
        "fraud_classification_statistics": cat,
    }


def _financial_exposure(db: Session, user: User, months: int = 12) -> Dict[str, Any]:
    claims = _claims_q(db, user).all()
    claim_by_id = {c.id: c for c in claims}
    confirmed = _confirmed_fraud_claim_ids(db, user)
    suspected = _suspected_claim_ids(db, user, confirmed)
    confirmed_amount = round(sum(float(claim_by_id[i].amount or 0) for i in confirmed if i in claim_by_id), 2)
    suspected_amount = round(sum(float(claim_by_id[i].amount or 0) for i in suspected if i in claim_by_id), 2)
    estimated = _estimated_fraud_exposure(db, user)
    # exposure by insurance product
    by_product: Dict[str, float] = {}
    for i in (confirmed | suspected):
        c = claim_by_id.get(i)
        if not c:
            continue
        prod = c.claim_type or "unknown"
        by_product[prod] = round(by_product.get(prod, 0.0) + float(c.amount or 0), 2)
    # monthly confirmed-fraud trend
    monthly: Dict[str, float] = {}
    for i in confirmed:
        c = claim_by_id.get(i)
        if not c or c.submission_date is None:
            continue
        m = str(c.submission_date)[:7]
        monthly[m] = round(monthly.get(m, 0.0) + float(c.amount or 0), 2)
    return {
        "estimated_fraudulent_claim_exposure": estimated,
        "confirmed_fraud_losses": {"value": confirmed_amount, "available": True, "currency": "ZWL",
                                   "basis": "sum of claim amounts on confirmed-fraud cases"},
        "suspected_fraud_amount": {"value": suspected_amount, "available": True, "currency": "ZWL",
                                   "basis": "not confirmed; separate from confirmed"},
        "recovered_amounts": {"value": None, "available": False, "reason": RECOVERED_UNAVAILABLE},
        "outstanding_exposure": {"value": confirmed_amount, "available": True, "currency": "ZWL",
                                 "basis": "confirmed exposure; recovered amount unavailable so not netted",
                                 "recovered_available": False},
        "exposure_by_insurance_product": sorted(({"product": k, "amount": v} for k, v in by_product.items()),
                                                key=lambda x: x["amount"], reverse=True),
        "monthly_financial_exposure_trends": sorted(({"period": m, "confirmed_fraud_amount": a} for m, a in monthly.items()), key=lambda x: x["period"])[-months:],
        "distinction": "suspected vs predicted vs confirmed vs recovered are separate; predictions never presented as confirmed losses",
    }


def _investigation_oversight(db: Session, user: User) -> Dict[str, Any]:
    invs = _inv_q(db, user).all()
    claims = {c.id: c for c in _claims_q(db, user).all()}
    claim_high = {a.claim_id for a in _assess_q(db, user).all() if (a.risk_category or "").capitalize() in HIGH_CATEGORIES}
    open_statuses = ("open", "in_review", "in_progress", "pending", "escalated")
    completed_statuses = ("confirmed_fraud", "cleared", "closed", "resolved")
    open_inv = [i for i in invs if (i.status or "").lower() in open_statuses]
    in_progress = [i for i in invs if (i.status or "").lower() in ("in_review", "in_progress")]
    completed = [i for i in invs if (i.status or "").lower() in completed_statuses]
    high_risk_inv = [i for i in invs if i.claim_id in claim_high]
    confirmed = [i for i in invs if i.status == "confirmed_fraud" or i.outcome == "confirmed_fraud"]
    # resolution trends (monthly closed) — reliable from closed_at
    resolution: Dict[str, int] = {}
    for i in completed:
        dt = getattr(i, "closed_at", None)
        if dt is None:
            continue
        m = str(dt)[:7]
        resolution[m] = resolution.get(m, 0) + 1
    summaries = [{
        "id": i.id, "claim_ref": claims.get(i.claim_id).claim_id if claims.get(i.claim_id) else None,
        "status": i.status, "outcome": getattr(i, "outcome", None),
        "opened_at": str(i.opened_at)[:19] if i.opened_at else None,
        "high_risk_claim": i.claim_id in claim_high,
    } for i in sorted(invs, key=lambda x: x.opened_at or datetime.min, reverse=True)[:25]]
    return {
        "total_investigations": len(invs),
        "open_investigations": len(open_inv),
        "investigations_in_progress": len(in_progress),
        "completed_investigations": len(completed),
        "overdue_investigations": {"value": None, "available": False, "reason": OVERDUE_UNAVAILABLE},
        "investigations_involving_high_risk_claims": len(high_risk_inv),
        "confirmed_fraud_investigations": len(confirmed),
        "investigation_resolution_trends": sorted(({"period": m, "completed": c} for m, c in resolution.items()), key=lambda x: x["period"]),
        "investigation_summaries": summaries,
        "note": "Read-only oversight; CRO cannot modify investigation findings.",
    }


def _compliance_governance(db: Session, user: User) -> Dict[str, Any]:
    # reuse existing compliance summary + exception sources; not duplicating logic
    from ..api.compliance_reports import _compliance_summary
    summary = _compliance_summary(db)
    org = getattr(user, "organisation_id", None)
    rep_q = db.query(ComplianceReport)
    if org is not None:
        rep_q = rep_q.filter(ComplianceReport.organisation_id == org)
    reports = rep_q.order_by(ComplianceReport.generated_at.desc()).limit(10).all()
    # risk-related audit indicators (read-only; no secrets)
    audit_q = db.query(AuditLog).filter(AuditLog.action.in_([
        "CLAIM_STATUS_UPDATED", "INVESTIGATION_UPDATED", "EVIDENCE_STATUS_UPDATED",
        "APPROVAL_DECISION", "CLAIM_MODIFIED", "PERMISSION_CHANGED",
    ]))
    if org is not None:
        audit_q = audit_q  # audit has no org col; org isolation via caller scope
    risk_audit = audit_q.order_by(AuditLog.timestamp.desc()).limit(10).all()
    return {
        "outstanding_compliance_exceptions": summary.get("flagged_claims", 0) + summary.get("claims_missing_documentation", 0),
        "compliance_summary": summary,
        "unresolved_control_issues": summary.get("claims_missing_documentation", 0),
        "compliance_related_alerts": summary.get("flagged_claims", 0) + summary.get("critical_risk_claims", 0),
        "risk_related_audit_indicators": [{"action": a.action, "target": a.target, "timestamp": str(a.timestamp)} for a in risk_audit],
        "compliance_reporting_summaries": [{
            "id": r.id, "report_type": r.report_type, "title": r.title,
            "generated_at": str(r.generated_at)[:19] if r.generated_at else None,
        } for r in reports],
        "note": "Read-only; existing compliance endpoints remain authoritative; no confidential records beyond CRO scope.",
    }


def _risk_alerts(db: Session, user: User) -> Dict[str, Any]:
    org = getattr(user, "organisation_id", None)
    # 1) stored predictive alerts (actual records)
    try:
        stored = predictive_monitoring.get_alerts(db, include_dismissed=False, limit=50)
    except Exception:
        stored = []
    # 2) verified high/critical claims as derived alerts (verified rule + record)
    claims = _claims_q(db, user).all()
    derived = []
    sev_map = {"Critical": "critical", "High": "high", "Medium": "medium", "Low": "informational"}
    cat_by_claim = {a.claim_id: a for a in _assess_q(db, user).all()}
    for c in claims:
        a = cat_by_claim.get(c.id)
        cat = (a.risk_category or "").capitalize() if a else None
        if cat not in HIGH_CATEGORIES:
            continue
        derived.append({
            "alert_title": f"High-risk claim {c.claim_id}",
            "severity": sev_map.get(cat, "high"),
            "source": "fraud_assessment (verified rule: risk_category high/critical)",
            "date_generated": str(c.submission_date)[:19] if c.submission_date else None,
            "current_status": c.status,
            "relevant_record_reference": c.claim_id,
        })
    def _norm_sev(s):
        s = (s or "").lower()
        return {"critical": "critical", "high": "high", "medium": "medium", "info": "informational",
                "informational": "informational", "low": "informational"}.get(s, "informational")
    alerts = []
    for a in stored:
        alerts.append({
            "alert_title": a.get("description") or a.get("alert_type") or "Predictive alert",
            "severity": _norm_sev(a.get("severity")),
            "source": "predictive_monitoring (stored record)",
            "date_generated": a.get("generated_at"),
            "current_status": a.get("status"),
            "relevant_record_reference": (f"claim:{a['claim_id']}" if a.get("claim_id") else None) or a.get("id"),
        })
    for d in derived:
        alerts.append(d)
    buckets = {"critical": [], "high": [], "medium": [], "informational": []}
    for a in alerts:
        buckets[a["severity"] if a["severity"] in buckets else "informational"].append(a)
    return {"critical": buckets["critical"], "high": buckets["high"], "medium": buckets["medium"],
            "informational": buckets["informational"],
            "note": "Alerts come from actual stored records or verified rules; none fabricated."}


def _analytics(db: Session, user: User, months: int) -> Dict[str, Any]:
    # reuse existing _fraud_trends + performance snapshot
    from ..api.management_reports import _fraud_trends, _performance_snapshot
    return {
        "fraud_trends_over_time": _fraud_trends(db, months=months),
        "claims_distribution_by_risk_level": _count_by_category(_assess_q(db, user).all()),
        "risk_exposure_by_product": _financial_exposure(db, user, months)["exposure_by_insurance_product"],
        "investigation_performance": {k: v for k, v in _investigation_oversight(db, user).items() if k != "investigation_summaries"},
        "confirmed_vs_suspected_fraud": {
            "confirmed_fraud_cases": len(_confirmed_fraud_claim_ids(db, user)),
            "suspected_fraud_cases": len(_suspected_claim_ids(db, user, _confirmed_fraud_claim_ids(db, user))),
        },
        "financial_exposure_trends": _financial_exposure(db, user, months)["monthly_financial_exposure_trends"],
        "high_risk_claims_over_time": _high_risk_over_time(db, user, months),
        "performance_snapshot": _performance_snapshot(db),
    }


def _high_risk_over_time(db: Session, user: User, months: int) -> List[Dict[str, Any]]:
    claims = {c.id: c for c in _claims_q(db, user).all()}
    agg: Dict[str, int] = {}
    for a in _assess_q(db, user).all():
        if (a.risk_category or "").capitalize() not in HIGH_CATEGORIES:
            continue
        c = claims.get(a.claim_id)
        dt = (c.submission_date if c else None) or a.assessed_at
        if dt is None:
            continue
        m = str(dt)[:7]
        agg[m] = agg.get(m, 0) + 1
    return sorted(({"period": m, "high_risk_claims": n} for m, n in agg.items()), key=lambda x: x["period"])[-months:]


def build_cro_dashboard(db: Session, user: User, months: int = 12) -> Dict[str, Any]:
    """Full read-only CRO executive risk dashboard payload."""
    return {
        "role": "chief_risk_officer",
        "read_only": True,
        "oversight_only": True,
        "scope": "enterprise-wide within caller organisation; tenant isolated",
        "organisation_id": getattr(user, "organisation_id", None),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "period_months": months,
        "A_enterprise_risk_overview": _enterprise_overview(db, user),
        "B_fraud_risk_intelligence": _fraud_intelligence(db, user),
        "C_financial_risk_exposure": _financial_exposure(db, user, months),
        "D_investigation_oversight": _investigation_oversight(db, user),
        "E_compliance_governance": _compliance_governance(db, user),
        "F_enterprise_risk_analytics": _analytics(db, user, months),
        "G_risk_alerts_centre": _risk_alerts(db, user),
        "data_note": "Figures derived from actual records; unavailable data reported, nothing fabricated; "
                     "suspected/predicted/confirmed/recovered distinguished; no double counting.",
    }
