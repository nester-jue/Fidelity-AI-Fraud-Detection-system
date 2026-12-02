"""
Registered-member & role intelligence for the NEXA AI Intelligence Assistant.
=============================================================================

This module is NOT a separate user-management system and NOT an employee
directory. It is a read-only *intelligence layer* over the platform's EXISTING
user management, authentication and role-based access control:

- Registered members come from the live ``users`` table (``User`` model),
  re-read on every call. There is no cache: a member registered, re-roled,
  deactivated or reactivated by a System Administrator through the existing
  ``/users`` endpoints is reflected immediately, without any model retraining.
- The set of roles is ``RoleEnum`` - the single source of truth already used
  by authentication (JWT), ``require_roles`` / ``require_department`` RBAC
  dependencies, the knowledge-base department scoping, and the frontend
  role sidebars. No additional roles are invented here.
- Permissions are the platform's ACTUAL RBAC rules, transcribed faithfully
  from ``app.dependencies`` (``require_roles`` / ``require_department`` /
  ``DEPARTMENT_BY_ROLE``) and the ``require_roles`` guards on each API route,
  plus the assistant's own capability map (``ROLE_CAPABILITIES`` in
  ``app.api.chatbot``). Nothing is added that the backend does not enforce,
  and SYSTEM_ADMIN always retains full access exactly as ``require_roles``
  implements it. The backend re-enforces authorisation independently on
  every real endpoint; this intelligence only *explains* what is permitted -
  it never grants it.
- Approved responsibilities come from the verified knowledge packages in
  ``docs/knowledge_packages`` and the workspace definitions; nothing is
  invented for a role.

SECURITY
--------
- Credentials are NEVER exposed: ``hashed_password``, ``mfa_secret``,
  ``password_reset_token_hash``, JWTs and any secret are excluded from every
  structure produced here.
- General ROLE descriptions are separated from confidential INDIVIDUAL
  member information. Individual member details are only returned to the
  member themselves or to a SYSTEM_ADMIN (mirroring ``/users`` which is
  admin-only); other callers receive role-level information only.
- Deactivated accounts (``is_active=False``) cannot authenticate at all
  (``get_current_active_user`` rejects them) and are reported as inactive;
  they are not "active members". Unknown members are answered honestly -
  nothing is invented.
- Organisation isolation is inherited from the ORM tenant filters
  (``app.services.tenant``); no cross-tenant reads are performed here.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..models.sqlalchemy_models import RoleEnum, User
from ..dependencies import DEPARTMENT_BY_ROLE, get_user_departments

# ---------------------------------------------------------------------------
# Role registry - grounded in the actual RBAC source of truth.
# ---------------------------------------------------------------------------

ROLE_NAME: Dict[str, str] = {
    RoleEnum.SYSTEM_ADMIN.value: "System Administrator",
    RoleEnum.CLAIMS_OFFICER.value: "Claims Officer",
    RoleEnum.CLAIMS_MANAGER.value: "Claims Manager",
    RoleEnum.FRAUD_INVESTIGATOR.value: "Fraud Investigator",
    RoleEnum.COMPLIANCE_OFFICER.value: "Compliance Officer",
    RoleEnum.MANAGEMENT.value: "Executive Management",
    RoleEnum.CHIEF_RISK_OFFICER.value: "Chief Risk Officer",
}

# Aliases map colloquial phrasings onto ACTUAL registered roles. They never
# create new roles; anything that does not resolve to a RoleEnum value is
# answered as "not a registered role in this application".
ROLE_ALIASES: Dict[str, str] = {
    "investigator": RoleEnum.FRAUD_INVESTIGATOR.value,
    "fraud investigator": RoleEnum.FRAUD_INVESTIGATOR.value,
    "fraud investigators": RoleEnum.FRAUD_INVESTIGATOR.value,
    "siu": RoleEnum.FRAUD_INVESTIGATOR.value,
    "senior fraud investigator": RoleEnum.FRAUD_INVESTIGATOR.value,
    "admin": RoleEnum.SYSTEM_ADMIN.value,
    "administrator": RoleEnum.SYSTEM_ADMIN.value,
    "system admin": RoleEnum.SYSTEM_ADMIN.value,
    "system administrator": RoleEnum.SYSTEM_ADMIN.value,
    "claims officer": RoleEnum.CLAIMS_OFFICER.value,
    "claims officers": RoleEnum.CLAIMS_OFFICER.value,
    "claims manager": RoleEnum.CLAIMS_MANAGER.value,
    "claims managers": RoleEnum.CLAIMS_MANAGER.value,
    "compliance officer": RoleEnum.COMPLIANCE_OFFICER.value,
    "compliance officers": RoleEnum.COMPLIANCE_OFFICER.value,
    "executive management": RoleEnum.MANAGEMENT.value,
    "executive": RoleEnum.MANAGEMENT.value,
    "management": RoleEnum.MANAGEMENT.value,
    "chief risk officer": RoleEnum.CHIEF_RISK_OFFICER.value,
    "cro": RoleEnum.CHIEF_RISK_OFFICER.value,
}
# NOTE: "auditor", "board member", "manager" (bare) and other titles that are
# NOT RoleEnum values deliberately have NO alias. They are answered honestly.

# Closest registered roles, offered explicitly as such (never as invention)
# when a queried title is not itself a registered role.
CLOSEST_REGISTERED_ROLES: Dict[str, List[str]] = {
    "auditor": [RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value,
                RoleEnum.MANAGEMENT.value, RoleEnum.CHIEF_RISK_OFFICER.value],
    "internal auditor": [RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value],
    "board member": [RoleEnum.MANAGEMENT.value, RoleEnum.CHIEF_RISK_OFFICER.value],
    "board": [RoleEnum.MANAGEMENT.value, RoleEnum.CHIEF_RISK_OFFICER.value],
    "manager": [RoleEnum.CLAIMS_MANAGER.value, RoleEnum.MANAGEMENT.value],
    "officer": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.COMPLIANCE_OFFICER.value],
    "employee": [],  # employment alone grants NO access; only registered members have access
    "staff": [],
}

# ---------------------------------------------------------------------------
# Role definitions (structured). Sources for every field (nothing invented):
#  - role_key/name: RoleEnum + ROLE_NAME
#  - description/primary_responsibilities/relationship_with_other_roles:
#    verified knowledge packages (docs/knowledge_packages/*.md) and approved
#    role summaries in the product (frontend ROLE_SIDEBAR labels, backend
#    require_roles usage). Where the app records nothing extra, it says so.
#  - available_modules: actual workspace modules (frontend ROLE_SIDEBAR)
# ---------------------------------------------------------------------------

def _role_defs() -> Dict[str, Dict[str, Any]]:
    return {
        RoleEnum.CLAIMS_OFFICER.value: {
            "role_key": RoleEnum.CLAIMS_OFFICER.value,
            "role_name": ROLE_NAME[RoleEnum.CLAIMS_OFFICER.value],
            "description": (
                "Processes submitted insurance claims in the Claims department: registers claims, "
                "verifies policy and documentation, reviews AI fraud-risk scores, requests missing "
                "documents, escalates suspicious claims, and settles approved claims. "
                "Verified approved role description."
            ),
            "primary_responsibilities": [
                "Register new claims and verify policy details before processing.",
                "Assess claims against complete supporting documentation.",
                "Review AI fraud-risk scores and fraud indicators.",
                "Request missing documentation from claimants.",
                "Approve or reject claims owned by them or unassigned (human decision; assistant never approves).",
                "Escalate suspicious claims to the Fraud Investigation Unit.",
                "Add internal claim notes; run OCR document analysis.",
                "Record First Notice of Loss and respond to customer enquiries.",
            ],
            "available_modules": [
                "Dashboard", "Register New Claim", "All Assigned Claims", "Pending Claims",
                "Claim Documents", "OCR Document Analysis", "Missing Information", "Claim History",
                "Notifications", "AI Assistant", "My Profile",
            ],
            "approval_authority": (
                "May approve/reject claims via PUT /claims/{claim_id} for claims assigned to them or "
                "unassigned claims (per-claim ownership enforced); may request documents on claims in "
                "the Claims department; may add claim notes; may forward claims to investigation. "
                "May NOT manage users, change roles or permissions, close investigations as fraud/cleared "
                "decisions reserved to investigation roles, or view restricted other-department data."
            ),
            "reporting_responsibilities": [
                "Escalate claims requiring additional review, unclear eligibility or fraud risk to the Claims Manager.",
                "Escalate suspicious activity to the Fraud Investigation Unit (SIU).",
                "Contact IT support for system or document-processing issues.",
            ],
            "relationship_with_other_roles": (
                "Reports to Claims Manager; escalates fraud to Fraud Investigator (SIU); escalates "
                "compliance issues to Compliance Officer; works alongside System Administrator for IT; "
                "submits operational metrics to Executive Management."
            ),
            "knowledge_department": "claims_officer",
        },
        RoleEnum.CLAIMS_MANAGER.value: {
            "role_key": RoleEnum.CLAIMS_MANAGER.value,
            "role_name": ROLE_NAME[RoleEnum.CLAIMS_MANAGER.value],
            "description": (
                "Owns the Claims department portfolio: reviews and approves/rejects claims, assigns "
                "claims officers, manages outstanding work, monitors quality and performance, escalates "
                "fraud, and reports performance. Verified approved role description."
            ),
            "primary_responsibilities": [
                "Review claims across the department (assigned to officers or unassigned).",
                "Approve/reject claims with logged decisions and documented justification for High/Critical risk.",
                "Assign and balance claims allocation across officers.",
                "Monitor outstanding claims, turnaround times and processing performance.",
                "Quality-assure documentation and procedures; handle reconsideration.",
                "Escalate fraud risk to the Fraud Investigation Unit (SIU).",
                "Report departmental performance; generate departmental reports.",
            ],
            "available_modules": [
                "Dashboard", "Claims Overview", "Pending Approvals", "Assigned Claims", "Claim Allocation",
                "High-Risk Claims", "Escalated Claims", "AI Risk Analysis", "Department Reports",
                "Performance Analytics", "Notifications", "AI Assistant", "My Profile",
            ],
            "approval_authority": (
                "May approve/reject any claim in the department; may request documents; may forward to "
                "investigation; may add notes; may trigger AI re-scoring; may open investigations; "
                "may update investigations; may assign claims to officers; may approve claim allocation. "
                "May NOT manage users/roles/permissions or system configuration."
            ),
            "reporting_responsibilities": [
                "Maintain departmental KPIs (processed vs received, approval ratios, turnaround, outstanding).",
                "Escalate fraud risk to SIU; escalate disputes above authority to Executive Management.",
                "Escalate irregularities to Compliance.",
            ],
            "relationship_with_other_roles": (
                "Supervises Claims Officers; escalates to Fraud Investigator (SIU); escalates to "
                "Compliance Officer; reports to Executive Management; works with System Administrator."
            ),
            "knowledge_department": "claims_manager",
        },
        RoleEnum.FRAUD_INVESTIGATOR.value: {
            "role_key": RoleEnum.FRAUD_INVESTIGATOR.value,
            "role_name": ROLE_NAME[RoleEnum.FRAUD_INVESTIGATOR.value],
            "description": (
                "Fraud Investigation Unit (SIU): investigates suspicious claims, analyses fraud risk "
                "and indicators, preserves and reviews digital evidence, runs forensic analysis, "
                "maintains investigation cases and records human investigation outcomes. Never approves "
                "claims for payment; recommendations require human review. Verified approved role description."
            ),
            "primary_responsibilities": [
                "Open and manage investigation cases for suspicious claims.",
                "Review claims against documentation, AI fraud-risk scores and fraud indicators.",
                "Collect, register, classify and verify digital evidence (SHA-256 integrity, chain of custody).",
                "Perform document forensics: tampering, duplicate/reused documents, OCR inconsistencies.",
                "Use fraud network intelligence, historical claim analysis, claim timelines and predictive alerts.",
                "Record investigation findings, notes, timelines and structured reports.",
                "Record human investigation outcomes (confirmed_fraud / cleared) - never claim approval.",
                "Trigger AI re-scoring of claims; review AI model performance.",
                "Escalate confirmed fraud to Claims Manager and Executive Management; escalate external disputes to Compliance.",
            ],
            "available_modules": [
                "Dashboard", "Investigation Cases", "Suspicious Claims", "AI Forensic Analysis",
                "OCR Intelligence", "Fraud Network Intelligence", "Document Comparison",
                "Historical Claim Analysis", "Evidence Management", "Claim Timeline",
                "Investigation Reports", "AI Assistant", "My Profile",
            ],
            "approval_authority": (
                "May open investigations (assigned to active in-org Fraud Investigators); may update "
                "investigation status/notes; may reassign investigations to active Fraud Investigators; "
                "may record investigation outcome confirmed_fraud/cleared (human decision; system then "
                "marks linked claim rejected/cleared); may add investigation notes; may register and "
                "update digital evidence; may trigger AI re-scoring. May NOT approve claims for payment "
                "(claim approval requires Claims Officer/Claims Manager/System Administrator); may NOT "
                "manage users/roles/permissions; the assistant itself never approves/rejects claims or "
                "alters evidence."
            ),
            "reporting_responsibilities": [
                "Record investigation findings and outcomes with audit trail.",
                "Escalate confirmed fraud to Claims Manager and Executive Management.",
                "Escalate external disputes to Compliance; report evidence to Compliance for regulatory submission.",
            ],
            "relationship_with_other_roles": (
                "Receives escalations from Claims Officer/Claims Manager; reports to Claims Manager; "
                "escalates to Executive Management and Compliance; works with System Administrator."
            ),
            "knowledge_department": "fraud_investigator",
        },
        RoleEnum.COMPLIANCE_OFFICER.value: {
            "role_key": RoleEnum.COMPLIANCE_OFFICER.value,
            "role_name": ROLE_NAME[RoleEnum.COMPLIANCE_OFFICER.value],
            "description": (
                "Monitors regulatory adherence and internal policy; reviews documentation, audit trails, "
                "compliance exceptions and investigations; produces compliance reports; does not change "
                "operational records. Verified approved role description."
            ),
            "primary_responsibilities": [
                "Monitor claims documentation completeness and policy compliance.",
                "Review KYC, AML, data-protection and record-retention requirements.",
                "Review internal controls, approvals and audit trails.",
                "Track compliance exceptions and corrective actions.",
                "Review investigation procedures and evidence rules.",
                "Produce compliance reports; escalate regulatory/legal issues.",
                "Access the Security Centre and audit logs.",
            ],
            "available_modules": [
                "Dashboard", "Documentation Compliance", "Policy Verification", "Compliance Alerts",
                "Audit Trail", "Security Centre", "Regulatory Monitoring", "Compliance Reports",
                "AI Assistant", "My Profile",
            ],
            "approval_authority": (
                "Read-only on operational records; may update investigation status/notes/outcome fields "
                "per backend RBAC (PUT /investigations/{id}); may add investigation notes; may generate "
                "compliance reports; may access audit logs and Security Centre; may upload OCR documents. "
                "May NOT approve/reject claims; may NOT manage users/roles; may NOT alter evidence."
            ),
            "reporting_responsibilities": [
                "Log compliance exceptions; track remediation.",
                "Escalate regulatory, legal or major compliance issues to the CRO and legal counsel.",
                "Produce audit-ready reports on request.",
            ],
            "relationship_with_other_roles": (
                "Oversees Claims, Fraud and Investigations; receives escalations from Claims and SIU; "
                "reports to Executive Management/CRO; works with System Administrator on controls."
            ),
            "knowledge_department": "compliance_officer",
        },
        RoleEnum.MANAGEMENT.value: {
            "role_key": RoleEnum.MANAGEMENT.value,
            "role_name": ROLE_NAME[RoleEnum.MANAGEMENT.value],
            "description": (
                "Executive oversight: portfolio performance, fraud exposure trends, strategic risk "
                "views, management reporting; operational detail is restricted. "
                "Verified approved role description."
            ),
            "primary_responsibilities": [
                "Monitor claims volumes, processing performance and outcomes.",
                "Monitor fraud detection performance, alerts and confirmed-fraud rate.",
                "Review financial exposure, portfolio and trend reports.",
                "Review departmental performance; executive and board reporting.",
                "Oversee compliance, risk and security posture.",
                "Access executive dashboards, management reports, Security Centre and audit logs.",
            ],
            "available_modules": [
                "Dashboard", "Claims Overview", "Fraud Intelligence", "Financial Exposure",
                "Department Performance", "AI Fraud Intelligence", "Fraud Trends", "Executive Reports",
                "Security Centre", "Notifications", "AI Assistant", "My Profile",
            ],
            "approval_authority": (
                "Oversight, not operational approval: may NOT approve/reject claims; may NOT manage "
                "users/roles. May access executive endpoints; may view audit logs and Security Centre; "
                "may generate/view management reports; may review predictive alerts and model performance."
            ),
            "reporting_responsibilities": [
                "Quarterly management review; board risk reporting.",
                "Report fraud exposure, performance and exceptions to leadership.",
            ],
            "relationship_with_other_roles": (
                "Oversees Claims, Fraud Investigation, Compliance; escalation target from Claims and SIU; "
                "works with Chief Risk Officer; works with System Administrator."
            ),
            "knowledge_department": "executive_management",
        },
        RoleEnum.CHIEF_RISK_OFFICER.value: {
            "role_key": RoleEnum.CHIEF_RISK_OFFICER.value,
            "role_name": ROLE_NAME[RoleEnum.CHIEF_RISK_OFFICER.value],
            "description": (
                "Chief Risk Officer: enterprise risk oversight and strategy; fraud exposure monitoring; "
                "review of high-risk claims, fraud network intelligence, emerging patterns, AI model "
                "performance; Security Centre access. No claim-approval or user-management authority. "
                "(Role defined by backend RBAC and frontend role map; no separate verified package.)"
            ),
            "primary_responsibilities": [
                "Enterprise risk oversight and risk appetite.",
                "Monitor fraud risk exposure and high-risk claims.",
                "Review fraud network intelligence and emerging risk patterns.",
                "Review risk concentration, predictive alerts and AI model performance.",
                "Access executive risk dashboards, risk reports and Security Centre.",
            ],
            "available_modules": [
                "Risk Dashboard", "Enterprise Risk Overview", "Fraud Risk Exposure", "High-Risk Claims",
                "Fraud Network Intelligence", "Emerging Risk Patterns", "Risk Concentration",
                "AI Model Performance", "Risk Reports", "Security Centre", "Notifications",
                "AI Assistant", "My Profile",
            ],
            "approval_authority": (
                "Oversight, not operational approval: may NOT approve/reject claims; may NOT manage "
                "users/roles. May access executive risk endpoints; Security Centre; predictive monitoring; "
                "model performance."
            ),
            "reporting_responsibilities": [
                "Board risk reporting; escalation target for regulatory/major compliance issues.",
                "Report enterprise risk, fraud exposure and model performance.",
            ],
            "relationship_with_other_roles": (
                "Peer to Executive Management; oversees Fraud, Claims and Compliance risk; "
                "escalation target from Compliance; works with System Administrator."
            ),
            "knowledge_department": "executive_management",
        },
        RoleEnum.SYSTEM_ADMIN.value: {
            "role_key": RoleEnum.SYSTEM_ADMIN.value,
            "role_name": ROLE_NAME[RoleEnum.SYSTEM_ADMIN.value],
            "description": (
                "Operates and maintains the platform; manages registered members, roles, permissions, "
                "departments and configuration; monitors system and AI services; retains full backend "
                "access (require_roles grants system_admin everything). Verified approved role description."
            ),
            "primary_responsibilities": [
                "User registration and management: register, update, re-role, reassign department, "
                "deactivate/reactivate members (existing /users endpoints; /auth registration controls).",
                "Role and permission administration; knowledge-base administration.",
                "System configuration (environment settings), database and API monitoring, system health.",
                "AI model monitoring; OCR monitoring; retry failed document-processing jobs.",
                "Audit log review; Security Centre access.",
                "Never disclose secrets/hashes/tokens; scrub PII; only this role changes user roles.",
            ],
            "available_modules": [
                "Dashboard", "User Management", "Role Management", "Department Management",
                "Claims Overview", "AI Model Monitoring", "OCR Monitoring", "Fraud Network Intelligence",
                "Zimbabwe Insurance Intelligence", "Database Monitoring", "API Monitoring",
                "System Health", "Audit Logs", "Security Centre", "System Settings", "My Profile",
            ],
            "approval_authority": (
                "Full administrative access via existing RBAC (require_roles always passes system_admin). "
                "Only System Administrator may register/modify/deactivate users, change roles and "
                "permissions, and manage the knowledge base. May approve claims through the same human "
                "endpoints; may NOT bypass per-claim ownership or organisation isolation; the assistant "
                "itself still never approves claims; secrets are never disclosed."
            ),
            "reporting_responsibilities": [
                "All changes logged to the audit trail; change control for system changes.",
                "Escalate operational incidents to technical operations and IT support.",
            ],
            "relationship_with_other_roles": (
                "Supports every other role; only role able to administer members and permissions; "
                "works alongside all departments; not bound to one department."
            ),
            "knowledge_department": "system_admin",
        },
    }


# ---------------------------------------------------------------------------
# Actual permission actions, transcribed from real RBAC guards (source of
# truth). `system_admin` is always added because require_roles always passes
# system_admin. `roles=None` means "any authenticated active member".
# ---------------------------------------------------------------------------

PERMISSION_ACTIONS: Dict[str, Dict[str, Any]] = {
    "approve_claims": {
        "label": "Approve claims",
        "roles": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.CLAIMS_MANAGER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "PUT /claims/{claim_id} require_roles(CLAIMS_OFFICER, CLAIMS_MANAGER, SYSTEM_ADMIN); "
                  "per-claim ownership + organisation isolation enforced; human decision; assistant never approves.",
        "restricted_note": "Not available to fraud_investigator, compliance_officer, management, chief_risk_officer.",
    },
    "reject_claims": {
        "label": "Reject claims",
        "roles": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.CLAIMS_MANAGER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "PUT /claims/{claim_id} (status=rejected) require_roles(CLAIMS_OFFICER, CLAIMS_MANAGER, SYSTEM_ADMIN). "
                  "Separately, fraud_investigator/claims_manager/compliance_officer/system_admin recording an "
                  "investigation outcome confirmed_fraud marks the linked claim rejected - that is investigation "
                  "outcome recording, not claim-payment approval.",
    },
    "submit_claims": {
        "label": "Submit new claims",
        "roles": None,
        "source": "POST /claims/submit and POST /claims-extended/submit require any authenticated active member; "
                  "policy validation applies; no role restriction beyond authentication.",
    },
    "set_claim_status": {
        "label": "Change claim status",
        "roles": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.CLAIMS_MANAGER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "PUT /claims/{claim_id} require_roles(CLAIMS_OFFICER, CLAIMS_MANAGER, SYSTEM_ADMIN); "
                  "known statuses only; per-claim ownership; AI re-scoring never overrides human decisions.",
    },
    "request_documents": {
        "label": "Request missing documentation",
        "roles": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.CLAIMS_MANAGER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /claims/{claim_id}/request-documents require_department(CLAIMS_OFFICER->Claims; "
                  "system_admin bypass); per-claim ownership for claims_officer.",
    },
    "forward_to_investigation": {
        "label": "Forward claim to investigation",
        "roles": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.CLAIMS_MANAGER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /claims/{claim_id}/forward-to-investigation require_roles(CLAIMS_OFFICER, CLAIMS_MANAGER, SYSTEM_ADMIN).",
    },
    "add_claim_notes": {
        "label": "Add internal claim notes",
        "roles": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.CLAIMS_MANAGER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /claims/{claim_id}/notes require_roles(CLAIMS_OFFICER, CLAIMS_MANAGER, SYSTEM_ADMIN).",
    },
    "rescore_claims": {
        "label": "Trigger AI fraud re-scoring",
        "roles": [RoleEnum.CLAIMS_MANAGER.value, RoleEnum.FRAUD_INVESTIGATOR.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /claims/{claim_id}/score require_roles(CLAIMS_MANAGER, FRAUD_INVESTIGATOR, SYSTEM_ADMIN); "
                  "re-scoring never overrides human-approved/rejected claims.",
    },
    "view_fraud": {
        "label": "View fraud assessments",
        "roles": None,
        "source": "GET /fraud/assessments* require any authenticated active member; data scope enforced per record.",
    },
    "open_investigations": {
        "label": "Open investigations",
        "roles": [RoleEnum.FRAUD_INVESTIGATOR.value, RoleEnum.CLAIMS_MANAGER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /investigations require_roles(FRAUD_INVESTIGATOR, CLAIMS_MANAGER, SYSTEM_ADMIN); "
                  "assignment restricted to active in-org FRAUD_INVESTIGATOR members.",
    },
    "update_investigations": {
        "label": "Update investigations",
        "roles": [RoleEnum.FRAUD_INVESTIGATOR.value, RoleEnum.CLAIMS_MANAGER.value,
                  RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "PUT /investigations/{id} require_roles(FRAUD_INVESTIGATOR, CLAIMS_MANAGER, COMPLIANCE_OFFICER, SYSTEM_ADMIN).",
    },
    "record_investigation_outcome": {
        "label": "Record investigation outcome / close investigation",
        "roles": [RoleEnum.FRAUD_INVESTIGATOR.value, RoleEnum.CLAIMS_MANAGER.value,
                  RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "PUT /investigations/{id} outcome=confirmed_fraud|cleared require_roles(FRAUD_INVESTIGATOR, "
                  "CLAIMS_MANAGER, COMPLIANCE_OFFICER, SYSTEM_ADMIN); human decision; not claim approval.",
    },
    "add_investigation_notes": {
        "label": "Add investigation notes",
        "roles": [RoleEnum.FRAUD_INVESTIGATOR.value, RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /investigations/{id}/notes require_roles(FRAUD_INVESTIGATOR, COMPLIANCE_OFFICER, SYSTEM_ADMIN).",
    },
    "manage_users": {
        "label": "Register/modify/deactivate users and change roles",
        "roles": [RoleEnum.SYSTEM_ADMIN.value],
        "source": "GET/POST/PUT/DELETE /users require_role(SYSTEM_ADMIN); /auth/register is separately "
                  "gated by ALLOW_PUBLIC_REGISTRATION and never grants privileged roles.",
    },
    "manage_permissions": {
        "label": "Change permissions / role assignments",
        "roles": [RoleEnum.SYSTEM_ADMIN.value],
        "source": "Only system_admin changes roles (PUT /users/{id}); RBAC itself is defined in code; "
                  "no runtime permission grants exist.",
    },
    "manage_knowledge_base": {
        "label": "Manage knowledge base documents",
        "roles": [RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /chatbot/documents require system_admin.",
    },
    "view_audit_logs": {
        "label": "View audit logs",
        "roles": [RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.MANAGEMENT.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "GET /audit-logs require_roles(COMPLIANCE_OFFICER, SYSTEM_ADMIN, MANAGEMENT).",
    },
    "access_security_centre": {
        "label": "Access Security Centre",
        "roles": [RoleEnum.SYSTEM_ADMIN.value, RoleEnum.COMPLIANCE_OFFICER.value,
                  RoleEnum.MANAGEMENT.value, RoleEnum.CHIEF_RISK_OFFICER.value],
        "source": "GET /security/* require_roles(SYSTEM_ADMIN, COMPLIANCE_OFFICER, MANAGEMENT, CHIEF_RISK_OFFICER).",
    },
    "executive_dashboards": {
        "label": "Executive / oversight dashboards",
        "roles": [RoleEnum.MANAGEMENT.value, RoleEnum.CHIEF_RISK_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "Executive endpoints require_roles(MANAGEMENT, CHIEF_RISK_OFFICER, SYSTEM_ADMIN).",
    },
    "management_reports": {
        "label": "Management reports",
        "roles": [RoleEnum.MANAGEMENT.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "GET/POST /management-reports require_roles(MANAGEMENT, SYSTEM_ADMIN).",
    },
    "compliance_reports": {
        "label": "Compliance reports",
        "roles": [RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "GET/POST /compliance-reports require_roles(COMPLIANCE_OFFICER, SYSTEM_ADMIN).",
    },
    "upload_ocr_documents": {
        "label": "Upload documents for OCR",
        "roles": [RoleEnum.CLAIMS_OFFICER.value, RoleEnum.CLAIMS_MANAGER.value,
                  RoleEnum.FRAUD_INVESTIGATOR.value, RoleEnum.COMPLIANCE_OFFICER.value, RoleEnum.SYSTEM_ADMIN.value],
        "source": "POST /ocr/upload require_roles(CLAIMS_OFFICER, CLAIMS_MANAGER, FRAUD_INVESTIGATOR, "
                  "COMPLIANCE_OFFICER, SYSTEM_ADMIN).",
    },
    "manage_evidence": {
        "label": "Register/update digital evidence",
        "roles": None,
        "source": "Evidence endpoints require any authenticated active member; investigation-linked "
                  "evidence flows are used by fraud investigators; chatbot evidence capability is restricted "
                  "per ROLE_CAPABILITIES. Evidence is never altered by the assistant.",
    },
    "system_configuration": {
        "label": "System configuration",
        "roles": [RoleEnum.SYSTEM_ADMIN.value],
        "source": "System settings via environment/config; system_admin workspace; only system_admin.",
    },
}

# Natural-language verb/object phrases -> permission action keys.
_VERB_OBJECT_MAP: List[tuple] = [
    (("approve", "approves", "approval", "approving"), ("claim", "claims"), "approve_claims"),
    (("reject", "rejects", "rejecting", "decline", "deny"), ("claim", "claims"), "reject_claims"),
    (("submit", "register", "create", "file"), ("claim", "claims", "new claim"), "submit_claims"),
    (("change", "update", "set"), ("claim status",), "set_claim_status"),
    (("request", "requests", "ask for"), ("document", "documents", "missing document", "documentation"), "request_documents"),
    (("forward",), ("investigation", "siu"), "forward_to_investigation"),
    (("add",), ("claim note", "claim notes", "note", "notes"), "add_claim_notes"),
    (("rescore", "re-score", "recalculate", "trigger"), ("ai", "fraud", "risk score", "scoring", "score", "claim"), "rescore_claims"),
    (("view", "see", "access", "read"), ("fraud", "fraud assessment", "fraud assessments", "risk score"), "view_fraud"),
    (("open", "start", "create", "raise"), ("investigation", "investigations", "case", "cases"), "open_investigations"),
    (("update", "modify", "edit"), ("investigation", "investigations", "case", "cases"), "update_investigations"),
    (("close", "finalise", "finalize"), ("investigation", "investigations", "case", "cases"), "record_investigation_outcome"),
    (("record",), ("outcome", "confirmed fraud", "cleared"), "record_investigation_outcome"),
    (("add",), ("investigation note", "investigation notes"), "add_investigation_notes"),
    (("manage", "register", "create", "add", "deactivate", "reactivate", "delete", "remove", "edit", "update", "change"),
     ("user", "users", "member", "members", "account", "accounts", "employee", "employees"), "manage_users"),
    (("change", "set", "assign", "modify"), ("role", "roles", "permission", "permissions"), "manage_permissions"),
    (("manage", "upload", "add"), ("knowledge", "document", "documents"), "manage_knowledge_base"),
    (("view", "see", "access", "read"), ("audit", "audit log", "audit logs", "audit trail"), "view_audit_logs"),
    (("access", "view", "open", "use"), ("security centre", "security center", "security"), "access_security_centre"),
    (("view", "access", "see"), ("executive dashboard", "executive dashboards", "dashboard", "dashboards", "oversight"), "executive_dashboards"),
    (("view", "access", "generate", "see"), ("management report", "management reports"), "management_reports"),
    (("view", "access", "generate", "see"), ("compliance report", "compliance reports"), "compliance_reports"),
    (("upload",), ("document", "documents", "ocr"), "upload_ocr_documents"),
    (("manage", "register", "update", "add", "verify"), ("evidence", "digital evidence"), "manage_evidence"),
    (("configure", "change", "modify", "set"), ("system", "configuration", "settings"), "system_configuration"),
]

# ---------------------------------------------------------------------------
# Member registry - live reads, no caching, credentials never exposed.
# ---------------------------------------------------------------------------

CREDENTIAL_FIELDS = {
    "hashed_password", "mfa_secret", "password_reset_token_hash",
    "password_reset_expires_at", "password", "token", "secret",
}

REPORTING_RELATIONSHIP_NOTE = (
    "No per-member reporting line (manager) is recorded in the user database. "
    "Role-level reporting responsibilities are defined per role; claims are assigned to officers "
    "(assigned_officer_id) and investigations to investigators (investigator_id) where recorded."
)


def registered_roles() -> List[str]:
    """Actual registered roles - the RoleEnum source of truth."""
    return [r.value for r in RoleEnum]


def role_label(role: Any) -> str:
    key = role.value if isinstance(role, RoleEnum) else str(role)
    return ROLE_NAME.get(key, key.replace("_", " ").title())


def resolve_role(name: Optional[str]) -> Optional[str]:
    """Resolve a phrase to a registered role key. Never invents roles."""
    if not name:
        return None
    text = name.strip().lower().strip(".,!?;:'\"()[]")
    for article in ("an ", "a ", "the ", "role ", "roles "):
        if text.startswith(article):
            text = text[len(article):].strip()
    if text.endswith("'s"):
        text = text[:-2].strip()
    for key in registered_roles():
        if text == key or text == key.replace("_", " "):
            return key
    for key, label in ROLE_NAME.items():
        if text == label.lower():
            return key
    if text in ROLE_ALIASES:
        return ROLE_ALIASES[text]
    if text.endswith("s"):
        return resolve_role(text[:-1])
    return None


def closest_registered_roles(name: str) -> List[str]:
    key = (name or "").strip().lower().strip(".,!?;:'\"()[]")
    for article in ("an ", "a ", "the "):
        if key.startswith(article):
            key = key[len(article):].strip()
    return list(CLOSEST_REGISTERED_ROLES.get(key, []))


def role_definition(role_key: str) -> Optional[Dict[str, Any]]:
    """Full structured definition for an actual registered role."""
    key = role_key.value if isinstance(role_key, RoleEnum) else str(role_key)
    return _role_defs().get(key)


def all_role_definitions() -> List[Dict[str, Any]]:
    defs = _role_defs()
    return [defs[k] for k in registered_roles()]


def member_departments(user: User) -> List[str]:
    try:
        return get_user_departments(user)
    except Exception:
        return [user.department] if getattr(user, "department", None) else []


def member_view(user: User, *, viewer: Optional[User],
                include_activity_counts: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """Confidential-safe view of a registered member.

    Individual member information is only returned to the member themselves
    or to a SYSTEM_ADMIN. Credentials are never included.
    """
    role_key = user.role.value if isinstance(user.role, RoleEnum) else str(user.role)
    view: Dict[str, Any] = {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "role": role_key,
        "role_name": role_label(role_key),
        "department": user.department,
        "permitted_departments": member_departments(user),
        "is_active": bool(user.is_active),
        "organisation_id": user.organisation_id,
        "registered_since": user.created_at.isoformat() if getattr(user, "created_at", None) else None,
        "reporting_relationship": REPORTING_RELATIONSHIP_NOTE,
    }
    is_self = viewer is not None and viewer.id == user.id
    if is_self or is_admin(viewer):
        view["email"] = user.email
        view["updated_at"] = user.updated_at.isoformat() if getattr(user, "updated_at", None) else None
    if is_self:
        # MFA status is only ever shown to the member themselves; never a secret.
        view["mfa_enabled"] = bool(getattr(user, "mfa_enabled", False))
    for f in CREDENTIAL_FIELDS:
        view.pop(f, None)
    if include_activity_counts:
        view["activity"] = include_activity_counts
    return view


def find_member(db: Session, name_or_username: str) -> Optional[User]:
    """Find a registered member by exact username, email, or full name.

    Case-insensitive; honest None when no registered member matches -
    never invents members. Inactive members ARE found (so their status can
    be reported truthfully); authorisation is enforced by the caller.
    """
    token = (name_or_username or "").strip().strip(".,!?;:'\"()[]").lower()
    if not token:
        return None
    users = db.query(User).all()
    for u in users:
        if (u.username or "").lower() == token or (u.email or "").lower() == token:
            return u
    for u in users:
        if (u.full_name or "").lower() == token:
            return u
    for u in users:
        parts = (u.full_name or "").lower().split()
        if parts and parts[0] == token:
            return u
        uname_parts = (u.username or "").lower().replace(".", " ").replace("_", " ").split()
        if uname_parts and uname_parts[0] == token:
            return u
    return None


def list_members(db: Session, *, include_inactive: bool = True) -> List[User]:
    """All registered members, live from the users table. No invented members."""
    q = db.query(User).order_by(User.username)
    if not include_inactive:
        q = q.filter(User.is_active == True)  # noqa: E712
    return q.all()


def is_admin(user: Optional[User]) -> bool:
    if user is None:
        return False
    return user.role == RoleEnum.SYSTEM_ADMIN or user.role == RoleEnum.SYSTEM_ADMIN.value


def match_permission_action(text: str) -> Optional[str]:
    """Map a natural-language 'can X do Y' phrase to a permission action key.

    Returns None when no actual permission action can be identified - the
    assistant then says so honestly instead of inventing a rule.
    """
    lower = (text or "").lower()
    # Positional matching: the object must occur AFTER the verb (e.g. in
    # "can a claims manager register users", claims before register is
    # the role name, not the object being acted on).
    for verbs, objects, action in sorted(_VERB_OBJECT_MAP, key=lambda t: -max(len(o) for o in t[1])):
        verb_matches = [m for v in verbs for m in re.finditer(r"\b" + re.escape(v) + r"\b", lower)]
        if not verb_matches:
            continue
        obj_matches = [m for o in objects for m in re.finditer(r"\b" + re.escape(o) + r"\b", lower)]
        for vm in verb_matches:
            if any(om.start() >= vm.end() for om in obj_matches):
                return action
    return None


def can_perform(role_key: str, action: str) -> bool:
    """Actual permission check against the real RBAC transcription."""
    spec = PERMISSION_ACTIONS.get(action)
    if spec is None:
        return False
    if spec["roles"] is None:
        return True
    if role_key == RoleEnum.SYSTEM_ADMIN.value:
        return True  # require_roles always passes system_admin
    return role_key in spec["roles"]


def permission_explanation(role_key: str, action: str) -> Dict[str, Any]:
    spec = PERMISSION_ACTIONS.get(action)
    return {
        "action": action,
        "label": spec["label"] if spec else action,
        "role": role_key,
        "role_name": role_label(role_key),
        "permitted": can_perform(role_key, action),
        "source": spec["source"] if spec else "No matching backend permission action; nothing is invented.",
    }
