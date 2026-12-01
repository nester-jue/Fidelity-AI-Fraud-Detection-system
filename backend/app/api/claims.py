import os
import uuid
from datetime import date, datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, BackgroundTasks, Query, status
from sqlalchemy.orm import Session
from sqlalchemy import desc, or_

from ..services.db import get_db, SessionLocal
from ..services import tenant as tenant_service
from ..models.sqlalchemy_models import (
    Claim, ClaimDocument, ClaimNote, FraudAssessment, Notification, User, RoleEnum, Policy, Customer,
    Investigation, FirstNoticeOfLoss,
)
from ..dependencies import get_current_active_user, require_roles, require_department, log_audit_trail
from ..ocr.ocr_service import process_document
from ..ml.fraud_engine import fraud_engine, isolation_features_from_claim, isolation_baseline_from_claims
from ..services import document_forensics
from ..services import historical_behavior
from ..core.config import settings

router = APIRouter(prefix="/claims", tags=["Claims Management"])

def save_uploaded_file(upload: UploadFile, claim_id: str) -> str:
    os.makedirs(settings.DOCUMENTS_DIR, exist_ok=True)
    raw = (upload.filename or "doc.bin").replace(" ", "_")
    safe_name = os.path.basename(raw) or "doc.bin"
    unique_filename = f"{claim_id}_{uuid.uuid4().hex[:6]}_{safe_name}"
    file_path = os.path.join(settings.DOCUMENTS_DIR, unique_filename)
    with open(file_path, "wb") as buffer:
        buffer.write(upload.file.read())
    return file_path

def run_ai_claim_analysis(claim_id: int, organisation_id: int | None = None):
    """Background entry point: carry the request's tenant into the task."""
    with tenant_service.bound_tenant(organisation_id):
        _run_ai_claim_analysis(claim_id)


def _run_ai_claim_analysis(claim_id: int):
    """Performs OCR document analysis, extracts features and scores the claim."""
    db = SessionLocal()
    try:
        claim = db.query(Claim).filter(Claim.id == claim_id).first()
        if not claim:
            return

        # 1. Collect and process documents via OCR
        ocr_findings = []
        known_hashes = [
            doc.file_path for doc in db.query(ClaimDocument).filter(ClaimDocument.claim_id != claim.id).all()
        ]
        
        for doc in claim.documents:
            res = process_document(
                file_path=doc.file_path,
                expected_claim_data={
                    "incident_date": claim.incident_date.isoformat(),
                    "claim_amount": claim.amount,
                },
                known_hashes=known_hashes,
            )
            ocr_findings.append(res)

        # 2. Historical claims for this customer/policy
        historical_claims_objs = (
            db.query(Claim)
            .filter((Claim.customer_id == claim.customer_id) & (Claim.id != claim.id))
            .all()
        )
        history_list = [
            {
                "claim_id": h.claim_id,
                "amount": h.amount,
                "incident_date": h.incident_date.isoformat() if h.incident_date else "",
                "policy_number": h.policy.policy_number if h.policy else "",
            }
            for h in historical_claims_objs
        ]

        # 2b. Additional temporal context for the isolation component & historical engine
        isolation_stats = {}
        if claim.customer_id:
            cust_claims = historical_behavior.get_customer_claim_history(db, claim.customer_id)
            isolation_stats = isolation_baseline_from_claims(
                [{"amount": c.amount, "latency_days": (c.submission_date - c.incident_date).days if c.submission_date and c.incident_date else 0,
                  "claim_frequency_30d": 0, "days_since_inception": None} for c in cust_claims]
            )
        claim_for_features = {
            "claim_id": claim.claim_id,
            "amount": claim.amount,
            "incident_date": claim.incident_date.isoformat() if claim.incident_date else "",
            "submission_date": claim.submission_date.isoformat() if claim.submission_date else "",
            "claim_type": claim.claim_type,
            "latency_days": (claim.submission_date - claim.incident_date).days
                            if claim.submission_date and claim.incident_date else 0,
            "claim_frequency_30d": sum(
                1 for h in historical_claims_objs
                if claim.submission_date and h.submission_date
                and abs((claim.submission_date - h.submission_date).days) <= 30
            ) + 1,
            # Missing dates -> None (NOT a fabricated 0); consistent with supervised.
            # `max(0,...)` is NOT applied here; an incident before policy inception
            # is surfaced by the rule engine (INCIDENT_PRIOR_TO_POLICY_START), not
            # silently clamped to "0 days since inception".
            "days_since_inception": ((claim.incident_date - claim.policy.effective_date).days
                                     if claim.policy and claim.policy.effective_date and claim.incident_date else None),
        }
        isolation_features = isolation_features_from_claim(claim_for_features, history_list)

        # 3. Policy & Customer records
        policy_dict = {
            "policy_number": claim.policy.policy_number if claim.policy else None,
            # Never assume an unknown policy type is "Life"; missing -> None (explicit)
            "policy_type": claim.policy.policy_type if claim.policy else None,
            # Honesty: never fabricate a policy effective date or coverage amount.
            # Policy.effective_date is non-null when a policy exists; no
            # `Policy.coverage_amount` column exists, so coverage is None unless
            # a policy actually provides it (then no coverage-limit inference is
            # possible). claims are rejected with 404 for an unknown policy.
            "effective_date": (claim.policy.effective_date.isoformat()
                               if claim.policy and claim.policy.effective_date else None),
            "coverage_amount": getattr(claim.policy, "coverage_amount", None),
        }
        cust_dict = {
            "customer_id": claim.customer.customer_id if claim.customer else None,
            "national_id": claim.customer.national_id if claim.customer else "",
            "name": claim.customer.name if claim.customer else "",
            # wire DOB so the supervised layer can derive claimant_age; nullable
            "date_of_birth": (
                claim.customer.date_of_birth.isoformat()
                if claim.customer and claim.customer.date_of_birth else None
            ),
        }

        # 3b. Persist forensic findings to ClaimDocument records (Phase 9)
        for res in ocr_findings:
            doc_obj = db.query(ClaimDocument).filter(
                ClaimDocument.claim_id == claim.id,
                ClaimDocument.filename == res["filename"],
            ).first()
            if doc_obj and not doc_obj.forensic_findings:
                forensic_bits = {
                    "sha256_hash": res.get("document_hash_sha256"),
                    "document_type": res.get("document_type"),
                    "flags": res.get("flags", []),
                    "missing_fields": res.get("missing_fields", []),
                    "extracted_amounts": res.get("extracted_amounts", []),
                    "date_mismatch_details": res.get("mismatch_details", []),
                }
                try:
                    forensic_bits["image_forensics"] = document_forensics.analyze_image_forensics(doc_obj.file_path)
                except Exception:
                    pass
                try:
                    forensic_bits["pdf_signature"] = document_forensics.analyze_pdf_signature(doc_obj.file_path)
                except Exception:
                    pass
                doc_obj.forensic_findings = forensic_bits

        # 4. Evaluate Fraud Risk
        assessment_res = fraud_engine.evaluate_claim(
            claim_data={
                "claim_id": claim.claim_id,
                "policy_number": policy_dict["policy_number"],
                "amount": claim.amount,
                "incident_date": claim.incident_date.isoformat() if claim.incident_date else "",
                "submission_date": claim.submission_date.isoformat() if claim.submission_date else "",
                "claim_type": claim.claim_type,
                # honest features for training/inference consistency (not fabricated)
                "days_since_inception": (
                    (claim.incident_date - claim.policy.effective_date).days
                    if claim.policy and claim.policy.effective_date and claim.incident_date
                    else None
                ),
                "previous_claims_count": len(history_list),
                "reporting_delay_days": (
                    max(0, (claim.submission_date - claim.incident_date).days)
                    if claim.submission_date and claim.incident_date else None
                ),
            },
            policy_data=policy_dict,
            customer_data=cust_dict,
            historical_claims=history_list,
            ocr_results=ocr_findings,
            isolation_features=isolation_features,
            isolation_stats=isolation_stats,
        )

        # 5. Persist or Update FraudAssessment
        assessment = db.query(FraudAssessment).filter(FraudAssessment.claim_id == claim.id).first()
        if not assessment:
            assessment = FraudAssessment(
                claim_id=claim.id,
                risk_score=assessment_res["risk_score"],
                risk_category=assessment_res["risk_category"],
                indicators=assessment_res["indicators"],
                explanation=assessment_res["explanation"],
                model_version=assessment_res["model_version"],
                assessed_at=datetime.now(timezone.utc),
                # Ensemble component persistence (Phase 2)
                rule_score=assessment_res.get("rule_score"),
                ensemble_score=assessment_res.get("ensemble_score"),
                isolation_score=assessment_res.get("isolation_score"),
            )
            db.add(assessment)
        else:
            assessment.risk_score = assessment_res["risk_score"]
            assessment.risk_category = assessment_res["risk_category"]
            assessment.indicators = assessment_res["indicators"]
            assessment.explanation = assessment_res["explanation"]
            assessment.model_version = assessment_res["model_version"]
            assessment.assessed_at = datetime.now(timezone.utc)
            assessment.rule_score = assessment_res.get("rule_score")
            assessment.ensemble_score = assessment_res.get("ensemble_score")
            assessment.isolation_score = assessment_res.get("isolation_score")

        # 6. Elevated-risk handling. AI is ADVISORY ONLY: it may recommend
        # investigation and notify; it never rejects/denies/pays/fraud-declares,
        # and never overrides a human-finalised claim. A human records outcome.
        if assessment_res["risk_category"] in ["High", "Critical"]:
            claim_org = getattr(claim, "organisation_id", None)
            human_finalised = claim.status in HUMAN_FINAL_CLAIM_STATUSES
            # Only flag a claim awaiting triage; never reset/override human states.
            ai_actionable = claim.status in ("submitted", "in_review") and not human_finalised
            if ai_actionable:
                _prev_claim_status = claim.status
                claim.status = "flagged"
                log_audit_trail(
                    db, None, action="CLAIM_STATUS_UPDATED", target=f"Claim:{claim.claim_id}",
                    detail={"old_status": _prev_claim_status, "new_status": "flagged",
                            "actor": "AI_ADVISORY", "advisory": True, "human_review_required": True},
                )

            neutral_msg = (
                f"Elevated Fraud Risk Detected — Claim Requires Review: {claim.claim_id} "
                f"(AI risk {assessment_res['risk_category']}, score {assessment_res['risk_score']}/100). "
                f"Investigation Recommended; AI Risk Assessment Available (advisory, not a fraud determination)."
            )

            # Notify real eligible recipients in-org; never a hardcoded user id;
            # never silently discard — record an audit event if no recipient.
            recipients = _notification_recipients(db, claim_org)
            if recipients:
                for rcpt in recipients:
                    db.add(Notification(recipient_id=rcpt.id, message=neutral_msg, read=False))
                log_audit_trail(
                    db, None, action="CLAIM_RISK_ALERT_SENT", target=f"Claim:{claim.claim_id}",
                    detail={"recipients": [u.id for u in recipients], "risk_category": assessment_res["risk_category"],
                            "advisory": True, "model_version": assessment_res.get("model_version")},
                )
            else:
                log_audit_trail(
                    db, None, action="CLAIM_RISK_ALERT_NO_RECIPIENT", target=f"Claim:{claim.claim_id}",
                    detail={"reason": "no eligible in-org investigator/admin recipient", "risk_category": assessment_res["risk_category"],
                            "advisory": True},
                )

            # Auto-open an investigation ONLY if actionable and none exists AND a
            # real in-org investigator is available; never invent an assignee.
            # NOTE: auto-opening is existing behaviour pending business approval;
            # investigator_id is NOT NULL, so no-investigator case creates nothing.
            existing_inv = db.query(Investigation).filter(Investigation.claim_id == claim.id).first()
            if not existing_inv and ai_actionable:
                inv_user = _resolve_investigator(db, claim_org)
                if inv_user:
                    db.add(Investigation(
                        claim_id=claim.id,
                        investigator_id=inv_user.id,  # real, active, in-org Fraud Investigator
                        status="open",
                        notes=f"AI-advisory: elevated risk; pending human review. {assessment_res['explanation']}",
                        opened_at=datetime.now(timezone.utc),
                    ))
                    log_audit_trail(
                        db, None, action="INVESTIGATION_AUTO_RECOMMENDED", target=f"Claim:{claim.claim_id}",
                        detail={"investigator_id": inv_user.id, "advisory": True, "human_review_required": True},
                    )
                else:
                    # investigator_id NOT NULL + no invented assignment: record pending.
                    log_audit_trail(
                        db, None, action="INVESTIGATION_PENDING_NO_ELIGIBLE_INVESTIGATOR", target=f"Claim:{claim.claim_id}",
                        detail={"advisory": True, "human_review_required": True},
                    )

        db.commit()
    except Exception as e:
        db.rollback()
        print(f"Error in background AI claim analysis for claim {claim_id}: {e}")
    finally:
        db.close()

def _naive_dt(value):
    """Normalize a datetime/date/string to naive UTC-less datetime; None if invalid/missing."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo is not None else value
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00").replace("z", "+00:00"))
        return parsed.replace(tzinfo=None) if parsed.tzinfo is not None else parsed
    except ValueError:
        return None




def claim_lookup_filter(claim_id):
    """Cross-database-safe claim lookup filter.

    ``claim_id`` (string column) is always matched; the integer primary key is
    matched ONLY when the supplied identifier is a pure integer string. This
    avoids PostgreSQL ``integer = text`` type errors for non-numeric claim
    references while preserving numeric-id access. No schema change.
    """
    cid = str(claim_id).strip()
    conditions = [Claim.claim_id == cid]
    if cid.isdigit():
        try:
            conditions.append(Claim.id == int(cid))
        except (ValueError, TypeError):
            pass
    return or_(*conditions)

# Claim statuses already used by the system (no invented lifecycle). Unknown
# values are rejected; permitted transitions between these require business
# approval (see docs/PHASE_7A_*). AI may only move a claim to "flagged" and
# never sets a human-finalised outcome.
# Roles authorised to see sensitive claimant identity fields (national ID).
# Other authenticated roles receive minimised claim data. No field-level change
# for unauthorised roles; authorised claims processing/investigation preserved.
CLAIM_SENSITIVE_ROLES = (
    RoleEnum.SYSTEM_ADMIN, RoleEnum.CLAIMS_OFFICER, RoleEnum.CLAIMS_MANAGER,
    RoleEnum.FRAUD_INVESTIGATOR, RoleEnum.COMPLIANCE_OFFICER,
)


def _can_view_sensitive_claimant(user):
    return getattr(user, "role", None) in CLAIM_SENSITIVE_ROLES


CLAIM_STATUSES = (
    "submitted", "flagged", "in_review", "approved", "rejected",
    "pending_documents", "under_investigation", "cleared",
)
# Human-finalised outcomes that AI rescoring must never override.
HUMAN_FINAL_CLAIM_STATUSES = ("approved", "rejected", "cleared")


def _resolve_investigator(db, claim_org):
    """Active, authorised Fraud Investigator in the claim's own organisation.

    Never cross-organisation; never an arbitrary seeded user; None if no
    eligible investigator exists (caller must handle without inventing one).
    """
    if db is None:
        return None
    return (
        db.query(User).filter(
            User.role == RoleEnum.FRAUD_INVESTIGATOR,
            User.is_active == True,
            User.organisation_id == claim_org,
        ).order_by(User.id).first()
    )


def _notification_recipients(db, claim_org):
    """Active Fraud Investigators + System Admins in the claim's organisation."""
    if db is None:
        return []
    return db.query(User).filter(
        User.role.in_([RoleEnum.FRAUD_INVESTIGATOR, RoleEnum.SYSTEM_ADMIN]),
        User.is_active == True,
        User.organisation_id == claim_org,
    ).all()


def _claim_organisation(claim):
    return getattr(claim, "organisation_id", None)


def _user_organisation(user):
    return getattr(user, "organisation_id", None)


def assert_claim_access(claim, current_user, db=None, require_owner: bool = False):
    """Backend-enforced per-claim access. Never rely on frontend hiding.

    - `system_admin` retains authorised administrative access.
    - Organisation/tenant isolation: a claim scoped to an organisation cannot be
      accessed by a user in a different organisation (and cross-org is denied
      even when tenant isolation flag is off, defense-in-depth).
    - Claims Officers are restricted to claims assigned to them or unassigned.
    - `require_owner` (for updates) additionally forbids claims officers acting
      on claims assigned to another officer; claims_manager/system_admin pass.
    Returns silently on success; raises 403 otherwise. Does not leak sensitive
    info in the error.
    """
    role = getattr(current_user, "role", None)
    if role == RoleEnum.SYSTEM_ADMIN:
        return  # admin administrative access (still tenant-bound at ORM when enabled)

    claim_org = _claim_organisation(claim)
    user_org = _user_organisation(current_user)
    # Organisation isolation (defense-in-depth on top of ORM tenant filtering).
    if claim_org is not None:
        if user_org is None or claim_org != user_org:
            raise HTTPException(status_code=403, detail="Not authorised to access this claim.")

    assigned = getattr(claim, "assigned_officer_id", None)
    uid = getattr(current_user, "id", None)

    if role == RoleEnum.CLAIMS_OFFICER:
        # Claims officer: only own claims or unassigned.
        if assigned not in (None, uid):
            raise HTTPException(status_code=403, detail="Not authorised to access this claim.")

    if require_owner and role == RoleEnum.CLAIMS_OFFICER:
        if assigned not in (None, uid):
            raise HTTPException(status_code=403, detail="Not authorised to update this claim.")

def validate_claim_against_policy(policy, incident_dt, submission_dt=None):
    """Safe policy coverage-period validation. NEVER invents dates or eligibility
    rules. Raises HTTPException on missing/invalid policy dates, not-yet-effective,
    expired, or incident/submission outside the policy coverage period. Policy
    status / premium payment / product-type / coverage-limit checks are NOT
    enforced here because those fields are not in the Policy schema (see PHASE 4
    proposed migration); they require Fidelity business rules. No auto-reject of
    fraud; this only validates policy data completeness + coverage period.
    """
    if policy is None:
        raise HTTPException(status_code=404, detail="Policy not found in the policy administration records.")
    effective = _naive_dt(getattr(policy, "effective_date", None))
    expiry = _naive_dt(getattr(policy, "expiry_date", None))
    incident = _naive_dt(incident_dt)
    submission = _naive_dt(submission_dt)

    problems = []
    if effective is None:
        problems.append(("policy.effective_date", "Policy effective date is missing or invalid; cannot validate coverage period."))
    if expiry is None:
        problems.append(("policy.expiry_date", "Policy expiry date is missing or invalid; cannot validate coverage period."))
    if incident is None:
        problems.append(("incident_date", "Claim incident date is missing or invalid."))
    if problems:
        raise HTTPException(status_code=422, detail={"policy_validation": problems, "note": "No dates were fabricated; provide valid policy/claim dates."})

    # Not-yet-effective policy
    if submission is not None and submission < effective:
        problems.append(("policy_not_yet_effective", "Policy is not yet effective at claim submission."))
    # Expired policy / claim submitted after policy expiry
    if submission is not None and submission > expiry:
        problems.append(("policy_expired", "Policy has expired; claim submitted after policy expiry."))
    # Claim incident outside the policy coverage period
    if incident < effective:
        problems.append(("incident_before_policy_start", "Claim incident date is before the policy effective date."))
    if incident > expiry:
        problems.append(("incident_after_policy_expiry", "Claim incident date is after the policy expiry date."))
    if problems:
        raise HTTPException(status_code=422, detail={"policy_validation": problems, "note": "Incident date is distinguished from submission date; no dates were fabricated."})
    return True

@router.post("/submit", summary="Submit a new insurance claim with documents and auto-score fraud risk")
async def submit_claim(
    background_tasks: BackgroundTasks,
    policy_number: str = Form(..., description="Active policy reference number"),
    claim_type: str = Form(..., description="e.g. Death Benefit, Funeral Cash Plan, Accident"),
    claim_amount: float = Form(..., description="Claim payout amount requested"),
    incident_date: str = Form(..., description="Date of death or incident (YYYY-MM-DD)"),
    description: Optional[str] = Form("", description="Claim narrative or circumstances"),
    beneficiary_name: Optional[str] = Form(None, description="Designated beneficiary"),
    documents: List[UploadFile] = File([], description="Supporting files (Death cert, medical report, ID)"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    try:
        incident_dt = datetime.fromisoformat(incident_date.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid incident_date format. Use YYYY-MM-DD.")

    # 1. Resolve the policy from the system of record. Unknown policies are
    #    rejected rather than fabricated from a random mock generator.
    policy = db.query(Policy).filter(Policy.policy_number == policy_number.strip()).first()
    if not policy:
        raise HTTPException(
            status_code=404,
            detail="Policy not found in the policy administration records. Register the policy before submitting a claim.",
        )

    # 1b. Claim eligibility / policy coverage-period validation (no invented dates;
    #     incident vs submission distinguished; no AI auto-reject). Does NOT check
    #     policy status / premium / product-type / coverage (schema + Fidelity rules needed).
    submission_dt = datetime.now(timezone.utc)
    validate_claim_against_policy(policy, incident_dt, submission_dt)

    # 2. Create Claim record
    claim_ref = f"CLM-2026-{uuid.uuid4().hex[:6].upper()}"
    new_claim = Claim(
        claim_id=claim_ref,
        policy_id=policy.id,
        customer_id=policy.customer_id,
        claim_type=claim_type,
        amount=claim_amount,
        incident_date=incident_dt,
        submission_date=datetime.now(timezone.utc),
        description=description,
        status="submitted",
    )
    db.add(new_claim)
    db.commit()
    db.refresh(new_claim)

    # 3. Store uploaded documents
    stored_docs = []
    for upload in documents:
        if upload.filename:
            f_path = save_uploaded_file(upload, new_claim.claim_id)
            c_doc = ClaimDocument(
                claim_id=new_claim.id,
                filename=upload.filename,
                file_path=f_path,
                mime_type=upload.content_type or "application/octet-stream",
            )
            db.add(c_doc)
            stored_docs.append(upload.filename)
    db.commit()

    # 4. Trigger asynchronous background AI fraud analysis
    background_tasks.add_task(run_ai_claim_analysis, new_claim.id, current_user.organisation_id)

    log_audit_trail(
        db, current_user, action="CLAIM_SUBMITTED", target=f"Claim:{new_claim.claim_id}",
        detail={"amount": claim_amount, "policy": policy_number, "docs": stored_docs}
    )

    return {
        "message": "Claim successfully submitted. AI fraud detection analysis initiated.",
        "claim_id": new_claim.claim_id,
        "policy_number": policy_number,
        "amount": claim_amount,
        "status": new_claim.status,
        "documents_uploaded": stored_docs,
    }

@router.get("/", summary="List claims with search, status and risk category filters")
async def list_claims(
    status: Optional[str] = Query(None, description="Filter by status (submitted, flagged, in_review, approved, rejected)"),
    risk_category: Optional[str] = Query(None, description="Filter by AI risk (Low, Medium, High, Critical)"),
    search: Optional[str] = Query(None, description="Search by Claim ID, Policy Number, or Customer Name"),
    assigned_only: bool = Query(False, description="Only show claims assigned to the current Claims Officer"),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    query = db.query(Claim).order_by(desc(Claim.submission_date))

    # Organisation (tenant) isolation, defense-in-depth on top of ORM filtering:
    # non-admins never see another organisation's claims; legacy NULL-org rows
    # are retained for single-tenant deployments. System Admins are authorised.
    if current_user.role != RoleEnum.SYSTEM_ADMIN:
        org = current_user.organisation_id
        query = query.filter((Claim.organisation_id == org) | (Claim.organisation_id.is_(None)))

    # Departmental data-access restriction: Claims Officers see their own
    # assignments (or unassigned claims awaiting assignment).
    if current_user.role == RoleEnum.CLAIMS_OFFICER:
        query = query.filter(
            (Claim.assigned_officer_id == current_user.id) | (Claim.assigned_officer_id.is_(None))
        )

    if status:
        query = query.filter(Claim.status == status.lower())
    if risk_category:
        query = query.join(FraudAssessment).filter(FraudAssessment.risk_category == risk_category.capitalize())
    if search:
        search_fmt = f"%{search.strip()}%"
        query = query.join(Policy).join(Customer).filter(
            (Claim.claim_id.ilike(search_fmt)) |
            (Policy.policy_number.ilike(search_fmt)) |
            (Customer.name.ilike(search_fmt)) |
            (Customer.national_id.ilike(search_fmt))
        )

    claims = query.offset(skip).limit(limit).all()

    results = []
    for c in claims:
        assessment = c.assessment
        results.append({
            "id": c.id,
            "claim_id": c.claim_id,
            "policy_number": c.policy.policy_number if c.policy else "",
            "policy_type": c.policy.policy_type if c.policy else "",
            "customer_name": c.customer.name if c.customer else "",
            "customer_id": c.customer.customer_id if c.customer else "",
            "national_id": (c.customer.national_id if (c.customer and _can_view_sensitive_claimant(current_user)) else ""),
            "claim_type": c.claim_type,
            "amount": c.amount,
            "incident_date": c.incident_date.isoformat() if c.incident_date else "",
            "submission_date": c.submission_date.isoformat() if c.submission_date else "",
            "status": c.status,
            "documents_count": len(c.documents),
            "assigned_officer_id": c.assigned_officer_id,
            "risk_score": assessment.risk_score if assessment else None,
            "risk_category": assessment.risk_category if assessment else "Pending AI Analysis",
            "indicators": assessment.indicators if assessment else [],
        })
    return results

@router.get("/{claim_id}", summary="Get detailed claim profile and AI analysis")
async def get_claim_details(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    claim = db.query(Claim).filter(claim_lookup_filter(claim_id)).first()
    if not claim:
        raise HTTPException(status_code=404, detail=f"Claim '{claim_id}' not found.")

    # Departmental data-access restriction + organisation isolation + per-claim ownership
    assert_claim_access(claim, current_user, db)

    assessment = claim.assessment
    investigation = db.query(Investigation).filter(Investigation.claim_id == claim.id).first()

    return {
        "id": claim.id,
        "claim_id": claim.claim_id,
        "claim_type": claim.claim_type,
        "amount": claim.amount,
        "incident_date": claim.incident_date.isoformat() if claim.incident_date else None,
        "submission_date": claim.submission_date.isoformat() if claim.submission_date else None,
        "description": claim.description,
        "status": claim.status,
        "policy": {
            "policy_number": claim.policy.policy_number if claim.policy else None,
            "policy_type": claim.policy.policy_type if claim.policy else None,
            "effective_date": claim.policy.effective_date.isoformat() if claim.policy else None,
            "expiry_date": claim.policy.expiry_date.isoformat() if claim.policy else None,
        },
        "customer": {
            "customer_id": claim.customer.customer_id if claim.customer else None,
            "name": claim.customer.name if claim.customer else None,
            "national_id": (claim.customer.national_id if (claim.customer and _can_view_sensitive_claimant(current_user)) else None),
            "date_of_birth": claim.customer.date_of_birth.isoformat() if claim.customer and claim.customer.date_of_birth else None,
        },
        "documents": [
            {
                "id": doc.id,
                "filename": doc.filename,
                "mime_type": doc.mime_type,
                "uploaded_at": doc.uploaded_at.isoformat() if doc.uploaded_at else None,
            }
            for doc in claim.documents
        ],
        "assessment": {
            "risk_score": assessment.risk_score if assessment else None,
            "risk_category": assessment.risk_category if assessment else "Pending",
            "indicators": assessment.indicators if assessment else [],
            "explanation": assessment.explanation if assessment else "Analysis in progress.",
            "model_version": assessment.model_version if assessment else None,
            "assessed_at": assessment.assessed_at.isoformat() if assessment else None,
        } if assessment else None,
        "investigation": {
            "id": investigation.id,
            "status": investigation.status,
            "notes": investigation.notes,
            "opened_at": investigation.opened_at.isoformat() if investigation.opened_at else None,
            "closed_at": investigation.closed_at.isoformat() if investigation.closed_at else None,
        } if investigation else None,
    }

@router.put("/{claim_id}", summary="Update claim status (e.g. approve, reject, refer)")
async def update_claim_status(
    claim_id: str,
    status: str = Form(..., description="New status: approved, rejected, in_review, flagged"),
    reason: Optional[str] = Form("", description="Officer reason or justification"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([RoleEnum.CLAIMS_OFFICER, RoleEnum.CLAIMS_MANAGER, RoleEnum.SYSTEM_ADMIN])),
):
    claim = db.query(Claim).filter(claim_lookup_filter(claim_id)).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Claim not found.")

    # Per-claim ownership + organisation isolation for updates (not just role).
    assert_claim_access(claim, current_user, db, require_owner=True)

    new_status = status.lower().strip()
    # Reject invalid/unknown transitions. Permitted transitions between known
    # statuses require business approval; no arbitrary lifecycle is invented.
    if new_status not in CLAIM_STATUSES:
        raise HTTPException(
            status_code=422,
            detail={"invalid_status": status, "allowed_statuses": list(CLAIM_STATUSES),
                    "note": "Unknown claim status; permitted transitions require business approval."},
        )

    old_status = claim.status
    claim.status = new_status
    db.commit()

    log_audit_trail(
        db, current_user, action="CLAIM_STATUS_UPDATED", target=f"Claim:{claim.claim_id}",
        detail={"old_status": old_status, "new_status": claim.status, "reason": reason}
    )

    return {
        "message": f"Claim {claim.claim_id} status updated to '{claim.status}'.",
        "claim_id": claim.claim_id,
        "status": claim.status,
    }

@router.post("/{claim_id}/request-documents", summary="Claims Officer requests additional supporting documents")
async def request_missing_documents(
    claim_id: str,
    reason: Optional[str] = Form("", description="Reason for the documentation request"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_department([RoleEnum.CLAIMS_OFFICER])),
):
    """Requests additional documentation for a claim — sets status to pending_documents."""
    claim = db.query(Claim).filter(claim_lookup_filter(claim_id)).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Claim not found.")
    # Per-claim ownership + organisation isolation for updates (not just role).
    assert_claim_access(claim, current_user, db, require_owner=True)

    old_status = claim.status
    claim.status = "pending_documents"
    db.commit()

    log_audit_trail(
        db, current_user, action="CLAIM_DOCUMENTS_REQUESTED", target=f"Claim:{claim.claim_id}",
        detail={"reason": reason, "old_status": old_status, "new_status": claim.status}
    )
    log_audit_trail(
        db, current_user, action="CLAIM_STATUS_UPDATED", target=f"Claim:{claim.claim_id}",
        detail={"old_status": old_status, "new_status": claim.status, "actor": current_user.username}
    )
    return {
        "message": f"Additional documentation requested for {claim.claim_id}. Status: pending_documents.",
        "claim_id": claim.claim_id,
        "status": claim.status,
    }


@router.post("/{claim_id}/forward-to-investigation", summary="Forward a suspicious claim to the Fraud Investigation Department")
async def forward_claim_to_investigation(
    claim_id: str,
    notes: Optional[str] = Form("", description="Forwarding justification and suspected fraud indicators"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([RoleEnum.CLAIMS_OFFICER, RoleEnum.CLAIMS_MANAGER, RoleEnum.SYSTEM_ADMIN])),
):
    """Creates an investigation case for a claim and alerts investigators."""
    claim = db.query(Claim).filter(claim_lookup_filter(claim_id)).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Claim not found.")

    # Per-claim ownership + organisation isolation before creating an investigation.
    assert_claim_access(claim, current_user, db, require_owner=True)

    existing = db.query(Investigation).filter(Investigation.claim_id == claim.id).first()
    if existing:
        return {"message": "Investigation case already exists for this claim.", "investigation_id": existing.id}

    # Forward to the Fraud Investigation Department: assign to SIU investigator
    # in the claim's own organisation (tenant isolation; never cross-org assign).
    claim_org = getattr(claim, "organisation_id", None)
    investigator = _resolve_investigator(db, claim_org)

    # Handle no eligible investigator: investigator_id is NOT NULL and no
    # assignment rule exists; do NOT invent assignment or use a hardcoded id.
    if not investigator:
        # still flag for review + notify eligible admins in-org; audit; no invented investigator
        claim.status = "flagged"
        db.commit()
        recipients = _notification_recipients(db, claim_org)
        for inv_user in recipients:
            db.add(Notification(
                recipient_id=inv_user.id,
                message=f"Investigation Recommended — Claim Requires Review: {claim.claim_id} forwarded, but no eligible in-org Fraud Investigator is available. AI Risk Assessment Available (advisory).",
                read=False,
            ))
        if recipients:
            db.commit()
        log_audit_trail(
            db, current_user, action="CLAIM_FORWARDED_TO_INVESTIGATION", target=f"Claim:{claim.claim_id}",
            detail={"investigation_id": None, "investigator_assigned": False,
                    "pending": "no eligible in-org Fraud Investigator; pending review",
                    "notified_recipients": [u.id for u in recipients]}
        )
        return {
            "message": f"Claim {claim.claim_id} flagged for review; no eligible in-org Fraud Investigator available. No investigation assigned.",
            "investigation_id": None,
            "claim_id": claim.claim_id,
            "investigation_status": "pending_no_eligible_investigator",
        }

    new_inv = Investigation(
        claim_id=claim.id,
        investigator_id=investigator.id,  # real, active, in-org Fraud Investigator
        status="open",
        notes=f"Forwarded by {current_user.full_name or current_user.username}: {notes}",
        outcome=None,
        opened_at=datetime.now(timezone.utc),
    )
    db.add(new_inv)
    claim.status = "flagged"
    db.commit()
    db.refresh(new_inv)

    # Alert investigators in the claim's organisation only (no cross-tenant notifications);
    # neutral wording; never a hardcoded recipient; not silently discarded.
    recipients = _notification_recipients(db, claim_org)
    for inv_user in recipients:
        db.add(Notification(
            recipient_id=inv_user.id,
            message=f"Investigation Recommended — Claim Requires Review: {claim.claim_id} forwarded for investigation. AI Risk Assessment Available: {claim.assessment.risk_score if claim.assessment else 'N/A'}/100 (advisory, not a fraud determination).",
            read=False,
        ))
    db.commit()
    notified = [u.id for u in recipients]
    if not notified:
        log_audit_trail(
            db, current_user, action="CLAIM_NOTIFICATION_NO_RECIPIENT", target=f"Claim:{claim.claim_id}",
            detail={"note": "no eligible in-org recipient; notification not silently discarded"}
        )

    log_audit_trail(
        db, current_user, action="CLAIM_FORWARDED_TO_INVESTIGATION", target=f"Claim:{claim.claim_id}",
        detail={"investigation_id": new_inv.id, "investigator_id": new_inv.investigator_id,
                "investigator_assigned": True, "notified_recipients": notified}
    )
    return {
        "message": f"Claim {claim.claim_id} forwarded to Fraud Investigation Department.",
        "investigation_id": new_inv.id,
        "claim_id": claim.claim_id,
        "investigation_status": new_inv.status,
    }


@router.get("/{claim_id}/notes", summary="List internal notes recorded on a claim")
async def list_claim_notes(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    claim = db.query(Claim).filter(claim_lookup_filter(claim_id)).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Claim not found.")
    # Per-claim ownership + organisation isolation before exposing internal notes.
    assert_claim_access(claim, current_user, db)
    notes = (
        db.query(ClaimNote)
        .filter(ClaimNote.claim_id == claim.id)
        .order_by(desc(ClaimNote.created_at))
        .limit(50)
        .all()
    )
    return [
        {
            "id": n.id,
            "note": n.note,
            "created_by": n.user.full_name or n.user.username if n.user else "Unknown",
            "created_at": n.created_at.isoformat() if n.created_at else None,
        }
        for n in reversed(notes)
    ]


@router.post("/{claim_id}/notes", summary="Add an internal note to a claim")
async def add_claim_note(
    claim_id: str,
    note_data: dict = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([RoleEnum.CLAIMS_OFFICER, RoleEnum.CLAIMS_MANAGER, RoleEnum.SYSTEM_ADMIN])),
):
    note_data = note_data or {}
    note_text = (note_data.get("note") or note_data.get("note_text") or "").strip()
    if not note_text:
        raise HTTPException(status_code=400, detail="Note text is required.")
    claim = db.query(Claim).filter(claim_lookup_filter(claim_id)).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Claim not found.")
    # Per-claim ownership + organisation isolation before adding an internal note.
    assert_claim_access(claim, current_user, db, require_owner=True)

    new_note = ClaimNote(claim_id=claim.id, user_id=current_user.id, note=note_text, created_at=datetime.now(timezone.utc))
    db.add(new_note)
    db.commit()
    db.refresh(new_note)

    log_audit_trail(db, current_user, action="CLAIM_NOTE_ADDED", target=f"Claim:{claim.claim_id}", detail={"note_id": new_note.id})
    return {
        "message": "Note added successfully.",
        "id": new_note.id,
        "note": new_note.note,
        "created_by": current_user.full_name or current_user.username,
        "created_at": new_note.created_at.isoformat() if new_note.created_at else None,
    }


@router.post("/{claim_id}/score", summary="Manually trigger or recalculate AI fraud risk score")
async def rescore_claim(
    claim_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles([RoleEnum.CLAIMS_MANAGER, RoleEnum.FRAUD_INVESTIGATOR, RoleEnum.SYSTEM_ADMIN])),
):
    claim = db.query(Claim).filter(claim_lookup_filter(claim_id)).first()
    if not claim:
        raise HTTPException(status_code=404, detail="Claim not found.")

    # Per-claim ownership + organisation isolation before rescoring.
    assert_claim_access(claim, current_user, db)

    # Requirement: AI rescoring must NOT override a manually approved, rejected
    # or otherwise finalised claim. AI score may update but not human outcome.
    if claim.status in HUMAN_FINAL_CLAIM_STATUSES:
        raise HTTPException(
            status_code=409,
            detail={"error": "claim_finalised", "status": claim.status,
                    "note": "Cannot AI-rescore a human-finalised claim; rescoring must not override manual decisions."},
        )

    # Capture previous AI state for audit; preserve human decisions.
    prev = claim.assessment
    prev_score = prev.risk_score if prev else None
    prev_model = prev.model_version if prev else None
    human_status_before = claim.status

    # Execute synchronous re-analysis. Carry the tenant into the fresh session
    # so tenant isolation does not fail closed (org bound explicitly).
    run_ai_claim_analysis(claim.id, current_user.organisation_id)
    db.refresh(claim)

    # AI rescoring must not silently override human-finalised status.
    assert claim.status == human_status_before or claim.status in ("flagged", human_status_before)

    log_audit_trail(
        db, current_user, action="CLAIM_RESCORED", target=f"Claim:{claim.claim_id}",
        detail={"previous_risk_score": prev_score, "previous_model_version": prev_model,
                "new_risk_score": claim.assessment.risk_score if claim.assessment else None,
                "new_model_version": claim.assessment.model_version if claim.assessment else None,
                "claim_status_before": human_status_before, "claim_status_after": claim.status,
                "advisory": True, "human_decision_preserved": claim.status == human_status_before},
    )

    return {
        "message": f"AI Fraud score recalculated for {claim.claim_id}.",
        "claim_id": claim.claim_id,
        "risk_score": claim.assessment.risk_score if claim.assessment else None,
        "risk_category": claim.assessment.risk_category if claim.assessment else None,
    }

@router.get("/fnol/list", summary="List First Notice of Loss (FNOL) preliminary intake notifications")
async def list_fnol_notifications(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Returns persisted First Notice of Loss notifications (no invented fields)."""
    notices = db.query(FirstNoticeOfLoss).order_by(desc(FirstNoticeOfLoss.recorded_at)).limit(50).all()
    fnol_list = [{
        "fnol_reference": n.fnol_reference,
        "claim_id": n.claim_id,
        "policy_number": n.policy_number,
        "claimant_name": n.claimant_name,
        "event_type": n.event_type,
        "incident_date": n.incident_date.strftime("%Y-%m-%d") if n.incident_date else None,
        "notification_date": n.recorded_at.strftime("%Y-%m-%d %H:%M") if n.recorded_at else None,
        "reporting_channel": n.reporting_channel,
        "estimated_amount": n.estimated_amount,
        "initial_triage": n.triage_queue,
        "status": n.status,
        "policy_validated": bool(n.policy_validated),
    } for n in notices]

    return {
        "total_fnol": len(fnol_list),
        "fnol_intakes": fnol_list,
    }

@router.post("/fnol", summary="Register a First Notice of Loss (FNOL) notification")
async def submit_fnol(
    policy_number: str = Form(..., description="Active policy reference"),
    claimant_name: str = Form(..., description="Reporting individual / claimant name"),
    event_type: str = Form(..., description="Nature of loss event"),
    incident_date: str = Form(..., description="Date event occurred"),
    estimated_amount: float = Form(..., description="Preliminary estimated loss amount"),
    reporting_channel: str = Form("Branch Walk-In", description="Channel notice received"),
    initial_notes: Optional[str] = Form("", description="Initial facts and notification summary"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Persists a First Notice of Loss, validates the policy and records triage."""
    fnol_ref = f"FNOL-{datetime.now(timezone.utc).year}-{uuid.uuid4().hex[:6].upper()}"
    try:
        incident = date.fromisoformat(incident_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="incident_date must be a valid YYYY-MM-DD date.")
    if estimated_amount <= 0:
        raise HTTPException(status_code=400, detail="estimated_amount must be greater than zero.")
    if not policy_number.strip() or not claimant_name.strip() or not event_type.strip():
        raise HTTPException(status_code=400, detail="policy_number, claimant_name and event_type are required.")

    policy = db.query(Policy).filter(Policy.policy_number == policy_number.strip()).first()
    policy_valid = bool(policy)
    linked_claim = None
    if policy:
        linked_claim = db.query(Claim).filter(Claim.policy_id == policy.id).order_by(desc(Claim.created_at)).first()

    triage_queue = "Standard Verification"
    if estimated_amount > 50000:
        triage_queue = "High-Value Claims Review"
    elif not policy_valid:
        triage_queue = "Underwriting Exception Desk"

    notice = FirstNoticeOfLoss(
        fnol_reference=fnol_ref,
        claim_id=linked_claim.claim_id if linked_claim else None,
        policy_number=policy_number.strip(),
        policy_validated=policy_valid,
        claimant_name=claimant_name.strip(),
        event_type=event_type.strip(),
        incident_date=datetime.combine(incident, datetime.min.time()),
        estimated_amount=estimated_amount,
        reporting_channel=reporting_channel.strip() or "Unspecified",
        initial_notes=initial_notes or "",
        triage_queue=triage_queue,
        status="intake_recorded",
        recorded_by_id=current_user.id,
        organisation_id=current_user.organisation_id,
    )
    db.add(notice)
    db.commit()
    db.refresh(notice)

    log_audit_trail(
        db, current_user, action="FNOL_REGISTERED", target=f"FNOL:{fnol_ref}",
        detail={"policy": policy_number, "amount": estimated_amount,
                "queue": triage_queue, "policy_validated": policy_valid}  # no claimant PII in audit detail
    )

    return {
        "message": "First Notice of Loss recorded and assigned to a triage queue.",
        "fnol_reference": fnol_ref,
        "claim_id": notice.claim_id,
        "policy_number": notice.policy_number,
        "policy_status": "Active & Validated" if policy_valid else "Pending Underwriting Lookup",
        "triage_queue": triage_queue,
        "notification_timestamp": notice.recorded_at.isoformat() if notice.recorded_at else None,
        "persisted": True,
        "next_steps": "Submit supporting documents in Claims Management to trigger OCR and AI risk assessment.",
    }

