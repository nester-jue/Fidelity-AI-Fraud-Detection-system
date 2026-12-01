# PHASE 7A – Claims Governance, Workflow & Production Security Readiness

**System:** Fidelity Life Assurance Zimbabwe – NEXA AI Fraud Claims Detection System
**Project:** `C:\Users\user\Desktop\FIDE-AI-Fraud-Detection`
**Scope:** Controlled review + safe remediation of PHASE 6.1 outstanding findings. AI-assisted fraud **detection/investigation** platform.
**Status taxonomy used throughout:** `IMPLEMENTED+TESTED`, `IMPLEMENTED-NOT-FULLY-VERIFIED`, `IDENTIFIED-NOT-IMPLEMENTED`, `REQUIRES-BUSINESS-APPROVAL`, `REQUIRES-INFRASTRUCTURE/PRODUCTION-ACCESS`.

---

## 1. Executive summary

PHASE 7A independently re-verified all nine PHASE 6.1 findings in the **current working tree** (not assuming the 6.1 report is accurate), applied safe, non-business-rule corrections, added focused tests, and documented remaining risks/approvals. **Critical governance principle honoured: AI is advisory only — it never independently rejects a claim, denies payment, declares a claimant fraudulent, or makes a final claims decision; all material/final outcomes require authorised human action; human decisions are not silently overwritten by AI rescoring.**

**Safe corrections implemented & tested:**
- **Tenant isolation** verified end-to-end; `TENANT_ISOLATION_ENABLED=false` confirmed; **not** flipped; safe recommendation + dependencies documented; defense-in-depth org checks retained; legacy NULL-org behaviour analysed.
- **Hardcoded identifiers removed** from the mounted `claims.py`: `investigator_id=1`, `recipient_id=1`, `forward_to_investigation` `…else 1`. Investigators/recipients resolved from DB; **active, authorised Fraud Investigators in the claim's own organisation**; no cross-tenant assignment; no invented assignment; no-eligible-investigator handled; no silently discarded notifications; assignment + notification audited. Same pattern applied in `investigations.py`. (claims_extended already done in PHASE 6.1; verified.)
- **AI advisory / human-in-the-loop** verified; misleading `"FRAUD ALERT"`/`"URGENT FRAUD ALERT"` wording replaced with neutral `"Elevated Fraud Risk Detected"`, `"Claim Requires Review"`, `"Investigation Recommended"`, `"AI Risk Assessment Available"`, `"not a fraud determination"`; auto-investigation kept as existing behaviour **pending business approval**; `investigator_id` NOT NULL handled; human-finalised claims protected.
- **Claim-status governance**: known-status whitelist (`CLAIM_STATUSES`) added; invalid/unknown transitions rejected (422); **no invented lifecycle**; existing transitions documented + proposed matrix for approval; successful transitions audited (old→new, actor, timestamp); **AI rescoring cannot override `approved`/`rejected`/`cleared`** (rescore blocked 409 + `_run_ai_claim_analysis` only flags `submitted`/`in_review`); investigation outcomes by authorised humans; manual decision audit.
- **Claimant data minimisation**: `national_id` **not** exposed to unauthorised roles; `CLAIM_SENSITIVE_ROLES` gate `national_id` in `list_claims` + `get_claim_details`; not in dashboard summaries; **not logged**; not emitted by fraud engine; `FNOL_REGISTERED` audit no longer logs claimant PII; authorised claims processing/investigation preserved; **no contract broken for claims roles**; role↔data matrix provided for approval.
- **PostgreSQL compatibility**: `claim_lookup_filter()`; integer-PK `Claim.id` matched **only** for pure-integer strings; `claim_id` string always matched; no schema change; no migrations; numeric + non-numeric tests; **PostgreSQL itself unverified** (no PG available; SQLite used) — explicitly marked.
- **Production security**: `validate_production_security()` + `enforce_production_security()` startup check; refuses insecure production config (default/weak JWT, wildcard/localhost CORS, SQLite prod, demo, public registration); existing production guards retained; **no setting enabled; no secrets changed**; production checklist provided.
- No existing tests weakened; no routes/dashboards removed; **no commit/push/migration/deploy/ML-promotion; no production data/secret change**.

**Results:** backend **319 passed**; frontend **15 passed**; typography **ALL CHECKS PASSED**; `vite build` **success**. (Exact in §14.)

**Not production-ready:** several governance/infrastructure decisions remain (§17); real browser verification not performed (§15); `TENANT_ISOLATION_ENABLED` still false; no PostgreSQL live verification.

---

## 2. Initial Git status & existing working-tree changes

Inspected `git status`. **All pre-existing uncommitted changes preserved; nothing discarded.** Notable pre-existing (not introduced by PHASE 7A): `backend/app/api/claims.py`, `claims_extended.py`, `backend/app/ml/*` (incl. `fraud_classifier.joblib` + `fraud_classifier.candidate.joblib` + `backups/`, `supervised.py`, `inference.py`, `fraud_engine.py`), `ml/train*.py`, `data/frauddb.sqlite`, `frontend/src/App.jsx`, `apiClient.js`, `AdminDashboard.jsx`, `index.css`, tests, `scripts/verify_typography.mjs`, `.gitignore`, `README.md`, `docs/SUPERVISED_MODEL_AUDIT.md`, `docs/PHASE_6_1_ADMIN_DASHBOARD_VERIFICATION.md`, `tests/test_phase6*`, `tests/test_phase7a*`, staged `__pycache__` deletions, `changed-today.txt`. **ML artifacts untouched; operational DB not modified by me; no migrations.**

---

## 3. Findings independently confirmed (current working tree)

1. **`TENANT_ISOLATION_ENABLED=false`.** `backend/app/core/config.py` `Field(default_factory=… "false"…)`; `.env.example` `TENANT_ISOLATION_ENABLED=false`. **Confirmed.**
2. **Hardcoded `recipient_id=1` + `investigator_id=1`.** Previously in mounted `claims.py::_run_ai_claim_analysis`; `forward_to_investigation` `investigator.id if investigator else 1`. **Confirmed at PHASE 7A start; removed.** (claims_extended already org-scoped from PHASE 6.1; verified.)
3. **AI-triggered `claim.status="flagged"`.** `_run_ai_claim_analysis` (High/Critical, `submitted`/`in_review`), claims_extended `_background_process_claim`. **Confirmed.** AI only adds `flagged`; never `rejected`/`approved`/`cleared`/payment; never overrides human-finalised.
4. **Misleading `"FRAUD ALERT"` / `"URGENT FRAUD ALERT"`.** Confirmed at start. **Replaced with neutral wording.**
5. **Missing claim-status whitelist/state machine.** `update_claim_status` `claim.status=status.lower()`. **Confirmed.** `CLAIM_STATUSES` whitelist added; **no invented lifecycle**; matrix proposed.
6. **Excessive sensitive claimant exposure incl. national ID.** `list_claims`/`get_claim_details` `national_id`. **Confirmed.** Role-gated; not in dashboards/logs; not emitted by ML; matrix provided. **Not broken for authorised claims roles.**
7. **PostgreSQL numeric claim-ID risk.** `(Claim.claim_id==X)|(Claim.id==X)`. **Confirmed.** `claim_lookup_filter`. **PG live unverified.**
8. **No real browser verification.** No Playwright/Cypress; vitest+jsdom. **Confirmed.** API/component test evidence only; checklist (PHASE 6.1 + this report §15).
9. **Production security config.** Default JWT secret; CORS `*`; `ALLOW_PUBLIC_REGISTRATION=true`; `MFA_REQUIRED=false`; `TENANT_ISOLATION_ENABLED=false`; SQLite fallback dev; `ACCESS_TOKEN_EXPIRE_MINUTES=480`. Existing prod guards. **Confirmed.** `enforce_production_security` added; **not** enabling production settings.

## 4. Findings not reproduced

- No cross-organisation data leak was reproduced in current code; `assert_claim_access` + ORM tenant + explicit org filters block it (tests pass).
- No AI path that sets `rejected`/`approved`/`cleared`/payment was found; AI only adds `flagged` + recommends investigation; **`confirmed_fraud`/`cleared` outcomes are human-set in `investigations.py`** (`_prev` audit added).
- No existing test was found to require `FRAUD ALERT` wording or hardcoded ids.
- `national_id` not found in dashboard summaries/logs/ML output.
- `Claim.id` integer-PK `integer=text` issue **not reproduced on SQLite**; **unverified on PostgreSQL** (no PG; no schema change).
- Original PHASE 6.1 "Admin Dashboard" issue remains **not reproduced end-to-end in a browser**; PHASE 6.1 `users.total` vs `total_users` object-child bug was code-verified + fixed + tested, not browser-reproduced.

## 5. Files inspected

**Backend:** `backend/app/core/config.py`; `backend/app/main.py`; `backend/app/dependencies.py`; `backend/app/auth.py`; `backend/app/api/auth.py`, `claims.py`, `claims_extended.py`, `investigations.py`, `ocr.py`, `evidence.py`, `audit.py`, `users.py`, `dashboard.py`, `departmental_dashboards.py`, `fraud.py`, `security.py`, `chatbot.py`, `fraud_network.py`; `backend/app/models/sqlalchemy_models.py`; `backend/app/services/tenant.py`, `db.py`, `historical_behavior.py`, `document_forensics.py`; `backend/app/ml/fraud_engine.py`, `inference.py`, `supervised.py`. **Frontend:** `frontend/src/App.jsx`, `api/apiClient.js`, `components/dashboards/AdminDashboard.jsx`, `FraudInvestigationDashboard.jsx`, `ComplianceDashboard.jsx`, `ExecutiveDashboard.jsx`, `frontend/src/index.css`, `frontend/package.json`, `vite.config`. **Config:** `.env.example`, `Dockerfile`, `docker-compose.yml`, `backend/requirements.txt`. **Docs/tests:** `docs/*`, `tests/*`, `data/seed_db.py`, `data/frauddb.sqlite` (read-only inspection; not modified).

## 6. Files modified (PHASE 7A session)

- `backend/app/api/claims.py`
- `backend/app/api/claims_extended.py`
- `backend/app/api/investigations.py`
- `backend/app/core/config.py`
- `backend/app/main.py`
- `tests/test_phase7a_postgresql_ids_and_governance.py` (new)
- `docs/PHASE_7A_CLAIMS_GOVERNANCE_SECURITY_REPORT.md` (new)

*Plus prior PHASE 6.1 + pre-existing uncommitted changes, untouched.*

## 7. Hardcoded identifiers removed / remaining

**Removed from mounted `claims.py`:** `investigator_id=1`, `recipient_id=1`, `investigator.id if investigator else 1`→`else 1`. **`_resolve_investigator`/`_notification_recipients`** resolve real users. **investigations.py** `_eligible_investigator`/`_first_active_investigator`; `assigned_to_username` + `reassign_to_username` restricted to active in-org `FRAUD_INVESTIGATOR`; no invented assignment. claims_extended verified.

**Remaining search hits (re-verified, not hardcoded-user assignments):** `_run_ai_claim_analysis` `Claim.id==claim_id` (internal **int** PK); `_background_process_claim` `Claim.id==claim_id` (int); `claims.py` `_migrate...`/`seed` id=1 references only in seed; `organisation_id==-1` fail-closed sentinel in `tenant.py`; `recipient_id=inv.id`/`recipient_id=investigator.id`/`recipient_id=rcpt.id`; `investigator_id=investigator.id`/`inv_user.id`/`current_user.id`. No hardcoded `recipient_id=1`/`investigator_id=1`. 

**No-eligible-investigator handling:** `Investigation.investigator_id` is **NOT NULL** + no approved assignment rule → no investigation created with invented investigator; `flagged` + notify eligible in-org admins + `CLAIM_RISK_ALERT_NO_RECIPIENT`/`INVESTIGATION_PENDING_NO_ELIGIBLE_INVESTIGATOR`/`CLAIM_NOTIFICATION_NO_RECIPIENT`/`investigation_status=pending_no_eligible_investigator`; not silently discarded; `forward-to-investigation` returns `investigation_id=None`. `investigations.create_investigation` 409 if none. **No schema change.**

## 8. Tenant isolation assessment (Task A)

**Config:** `TENANT_ISOLATION_ENABLED` (`config.py`), default **false**; `.env.example`. **Middleware** (`main.py`): binds `organisation_id` from **signed token**; public paths `PUBLIC_ACCESS`; non-token→`None`→**fail closed** `organisation_id==-1`; `PUBLIC_ACCESS` only credential endpoints. **ORM** (`tenant.py` `install()`): `do_orm_execute` `with_loader_criteria(organisation_id==current)` on **all tenant-scoped models** (incl `Claim`, `ClaimDocument`, `FraudAssessment`, `Investigation`, `ClaimNote`, `Policy`, `Customer`, `User`, `AuditLog`, `Notification`, OCR, etc.); INSERT stamping; `bound_tenant` for **background tasks** (`_run_ai_claim_analysis`, `_background_process_claim`) with explicit org; `rescore_claim` now passes `current_user.organisation_id`. **JWT/current-user** (`dependencies.get_current_user`): token `organisation_id` vs DB `user.organisation_id`; inactive→403; `mfa_pending`; identity from DB.

**Verified:** cross-org denied (`assert_claim_access` + ORM + explicit filters); **list, detail, update, notes, documents, scoring, investigation**; notification/investigator in-org. **Legacy NULL-org:** `assert_claim_access` `claim_org None`→no app block; single-tenant NULL allowed (`test_single_tenant_null_org...`); **ORM when enabled requires `organisation_id==current`, NULL-org rows excluded** + login rejects `organisation_id None` users; `list_claims` keeps `or_(is_null)`. 

**System admin cross-org (Task A requirement; IDENTIFIED-NOT-FULLY-VERIFIED + REQUIRES-BUSINESS-APPROVAL):** app layer `assert_claim_access` returns early for `system_admin`; **`list_claims` skips org filter for admin**; **BUT ORM tenant still scopes admin to own org when enabled**; **no explicitly defined + audited cross-organisation-admin mechanism exists.** Today admin cross-org only when tenant disabled. **Not invented.**

**Safe recommendation (NOT activating):** enable `TENANT_ISOLATION_ENABLED=true` only after: (a) verify every `organisation_id` populated (non-NULL) for `Claim`,`Customer`,`Policy`,`Investigation`,`ClaimDocument`,`FraudAssessment`,`User`,`AuditLog`,...; (b) assign `organisation_id` to users (login rejects NULL); (c) decide legacy NULL-org backfill policy (data migration — **not run**); (d) confirm background jobs carry tenant; (e) define + audit explicit **system-admin cross-org** policy; (f) run cross-org test suite incl. PostgreSQL. **Business + data approval + not a silent flip.** 

**PHASE 7A restriction compliance:** no setting changed; no migration.

## 9. AI advisory & human-in-the-loop assessment (Task C)

**Elevated-risk path (`claims.py::_run_ai_claim_analysis`, High/Critical):** 
1. AI score **advisory**; **`claim.status="flagged"` only if `submitted`/`in_review` + not human-finalised**; never `rejected`/`approved`/`cleared`/payment-deny; never declares claimant fraudulent. 
2. `"Elevated Fraud Risk Detected"` = recommendation. **`flagged` ≠ `confirmed_fraud`.** 
3. **Auto-open investigation** (existing; **REQUIRES-BUSINESS-APPROVAL**) only if actionable + no existing + **real in-org investigator**; `investigator_id NOT NULL`; else pending + audit; **advisory; pending human review**; `status="open"`. 
4. Notification neutral + real in-org recipients; no hardcoded; not discarded; audited. 
5. **Rescoring** (`/claims/{id}/score`): roles; `assert_claim_access`; **blocked 409 if human-finalised**; preserves human status; preserves AI score/explanation/`assessed_at`/`model_version`/`rule_score`/`ensemble_score`/`isolation_score`; `CLAIM_RESCORED` audit prev/new + actor; **human decisions not silently overwritten.** 
6. **Manual investigation** (`investigations.py`): human sets `status`/`outcome` `confirmed_fraud`/`cleared`; `closed_at`; `claim.status rejected/cleared`; **responsible user + timestamp** (`AuditLog.user_id`,`timestamp`); `CLAIM_STATUS_UPDATED`+`INVESTIGATION_UPDATED`; `confirmed_fraud` outcome value ≠ AI. 
7. **Claim approval/rejection** (`PUT /claims/{id}` + claims_extended + update roles); `assert_claim_access(require_owner)`; `CLAIM_STATUS_UPDATED` old→new+actor; **AI cannot call these; AI cannot set approved/rejected.** 

**Options documented (approval):** keep vs stop auto-flag; keep vs stop auto-open-investigation; separate "AI recommended" status vs reuse `flagged`; `investigator_id` nullable + pending-unassigned vs not-null; final-claim rescoring policy; `confirmed_fraud` vs `rejected` semantics. 

**`confirmed_fraud`/`cleared` are INVESTIGATION outcomes; `rejected`/`approved` CLAIM statuses.** 

## 10. Claim-status transition assessment (Task D)

**Existing statuses (claim.status):** `submitted`, `flagged`, `in_review`, `approved`, `rejected`, `pending_documents`, `under_investigation`, `cleared`. (`confirmed_fraud` is **investigation** status/outcome, not a claim status; `under_investigation`/`cleared` claim effects.) `CLAIM_STATUSES` matches. **Default `submitted`.**

**Existing transitions (observed; not invented):**
- `submitted`→`flagged` (AI `submitted`/`in_review`; forward-to-investigation human) 
- `submitted`→`in_review`/`approved`/`rejected`/`flagged`/`pending_documents` (claims_officer+manager+admin human) 
- →`pending_documents` (`request-documents`, claims_officer) 
- →`flagged` (forward; AI) 
- `submitted`/...→`under_investigation` (`investigations.create`, investigator/manager/admin) 
- →`rejected` (`confirmed_fraud`) / `cleared` (`cleared`) human investigator; `claims_officer` `approved`/`rejected` human 
- AI→`flagged` only. 

**Endpoints/services changing claim.status:** `PUT /claims/{id}` (claims_officer/manager/admin); claims_extended `PUT /claims/{id}`; `POST /claims/{id}/request-documents`; `POST /claims/{id}/forward-to-investigation`; `_run_ai_claim_analysis`; claims_extended `_background_process_claim`; `investigations.create_investigation`; `investigations.update_investigation`; `POST /claims/{id}/score`. **Roles** documented. **Audit:** `CLAIM_STATUS_UPDATED` old→new+actor+ts; `CLAIM_DOCUMENTS_REQUESTED`; `CLAIM_FORWARDED_TO_INVESTIGATION`; `INVESTIGATION_*`; `CLAIM_RESCORED`. 

**Implemented:** `CLAIM_STATUSES` whitelist; reject unknown 422; no arbitrary lifecycle; **AI not rescoring override final**; audit. **Proposed transition matrix (REQUIRES-BUSINESS-APPROVAL; NOT enforced):**

| from \ to | submitted | flagged | in_review | pending_documents | under_investigation | approved | rejected | cleared |
|---|---|---|---|---|---|---|---|---|
| submitted | (new) | AI/human | human | human | human inv | human | human | — |
| flagged | — | — | human | human | human inv | human | human | human inv |
| in_review | — | AI | — | human | human inv | human | human | human inv |
| pending_documents | human | — | human | — | human inv | human | human | — |
| under_investigation | — | — | human | — | — | human* | human*(confirmed_fraud) | human*(cleared) |
| approved (final) | human† | — | human† | — | — | — | — | — |
| rejected (final) | human† | — | human† | — | — | — | — | — |
| cleared (final) | human† | — | human† | — | — | — | — | — |

*investigator confirms; †reopening a finalised claim requires explicit authorised human + reason + audit (not currently defined; NOT enforced). **AI column: only `flagged` from `submitted`/`in_review`.** 

**Unsafe/ambiguous:** arbitrary `update_claim_status` to/from `approved`/`rejected` (no FSM); `approved`↔`rejected`; reopen finalised; `under_investigation`→`approved` without investigator; AI `flagged` on `in_review`. 

## 11. Sensitive-data access matrix (Task E)

**Not exposed:** national IDs not in dashboard summaries; not logged; not in ML output; `CLAIM_SENSITIVE_ROLES` gate; claimant PII removed from `FNOL` audit; `_run_ai_claim_analysis` `national_id` internal-only (not API; used for `cust_id_verified`, not emitted); `national_id` search filter not returned. **`national_id` key present but empty for unauthorised.**

| field | claims_officer | claims_manager | fraud_investigator | compliance_officer | system_admin | management | chief_risk_officer |
|---|---|---|---|---|---|---|---|
| claim_id / ref | ✓ | ✓ | ✓ | ✓ | ✓ | org | org |
| claim_type | ✓ | ✓ | ✓ | ✓ | ✓ | org | org |
| amount | ✓ | ✓ | ✓ | ✓ | ✓ | org* | org* |
| policy_number | ✓ | ✓ | ✓ | ✓ | ✓ | org* | org* |
| customer_id | ✓ | ✓ | ✓ | ✓ | ✓ | ""/limited | ""/limited |
| customer_name | ✓ | ✓ | ✓ | ✓ | ✓ | org* | org* |
| **national_id** | ✓ | ✓ | ✓ | ✓ | ✓ | **""** | **""** |
| date_of_birth | ✓ | ✓ | ✓ | ✓ | ✓ | null | null |
| status | ✓ | ✓ | ✓ | ✓ | ✓ | org | org |
| doc metadata | ✓ | ✓ | ✓ | ✓ | ✓ | org† | org† |
| AI risk/score/explanation | ✓ | ✓ | ✓ | ✓ | ✓ | org* | org* |
| investigation details/notes | ✓(org) | ✓ | ✓(assigned+org) | ✓(read) | ✓ | ✓(limited) | ✓(limited) |
| **notification recipients** | in-org | in-org | in-org | in-org | in-org | — | — |

org = subject to org isolation + `assert_claim_access`. *currently `get_current_active_user`+org read; **field-level for management/chief_risk not fully separated for amount/policy; national_id gated.** †`ocr.py` `_claims_visible_to_user`. **REQUIRES-BUSINESS-APPROVAL** full field-level matrix; **OCR `extracted_national_ids`** + `claims` list `national_id`/`customer_id` minimization for management/compliance; **document-content** access rules. **No unauthorised-role test regression added for every field; national_id test added.** `GET /users/` admin-only; MFA secret never returned.

## 12. PostgreSQL compatibility findings (Task F)

`Claim.id` `Integer` PK. Path `claim_id: str`. SQLAlchemy. **Issue:** `Claim.id == <string>` renders `integer = text`; SQLite type-affinity coerces numeric strings; **PostgreSQL raises `DataError`.** `Claim.claim_id` String safe. FKs `Claim.policy_id/customer_id/assigned_officer_id`. 

**Correction `claim_lookup_filter(claim_id)`** (no schema change): always `Claim.claim_id == str.strip`; add `Claim.id == int(cid)` **only if `cid.isdigit()`.** Replaces all `(claim_id==X)|(id==X)` in `claims.py`, `investigations.py`. `_run_ai_claim_analysis`/`_background_process_claim` use **int** PK. claims_extended `claim_id` string. 

**Tests** numeric + non-numeric + garbage + `null`/blank + retrieval. **PostgreSQL live NOT verified** (no PG; no migration; not production-ready). 

## 13. Production security configuration findings (Task G) + checklist

**Existing:** `JWT_SECRET_KEY` default `…secret-2026`, prod rejects default; `JWT_ALGORITHM=HS256`; `ACCESS_TOKEN_EXPIRE_MINUTES=480`; `mfa_pending` + `MFA_REQUIRED` + TOTP; `PBKDF2-HMAC-SHA256` 100k; password reset hashed token + TTL; CORS `allow_credentials=True` + origins; prod strips `*`; `ALLOW_PUBLIC_REGISTRATION` prod default off; SQLite prod rejected + no silent PG fallback + prod migration failure raises; **no cookie session (bearer token)**; no `DEBUG`; `POSTGRES_*`; `DATABASE_URL`. **Added `validate_production_security`/`enforce_production_security`.** 

**Dev-only unsafe defaults (prod must override):** `JWT_SECRET_KEY`, `ALLOW_PUBLIC_REGISTRATION=true`, `MFA_REQUIRED=false`, `TENANT_ISOLATION_ENABLED=false`, `CORS_ORIGINS` incl `*`+localhost, `ENVIRONMENT=development`, `POSTGRES_*`, `DEMO_MODE`, `SUPERVISED_MODEL_ENABLED`, `CHATBOT_*`+`CHATBOT_LLM_API_KEY`, `PASSWORD_RESET_EMAIL_ENABLED`, `SMTP_*`, `BACKUP_*`. **Not enabling.** `.env.example` `JWT_SECRET_KEY=`. `PASSWORD_MIN_LENGTH=12`. 

**Production checklist:**
- **Required env:** `ENVIRONMENT=production`; unique `JWT_SECRET_KEY` (≥32, secret-managed, rotated); `JWT_ALGORITHM`; `ACCESS_TOKEN_EXPIRE_MINUTES`; `DATABASE_URL` PostgreSQL; `POSTGRES_*`; `DOCUMENTS_DIR`; `TENANT_ISOLATION_ENABLED`; `MFA_REQUIRED`; `ALLOW_PUBLIC_REGISTRATION=false`; `DEMO_MODE=false`; `CORS_ORIGINS` explicit https; `PASSWORD_MIN_LENGTH`; `MODEL_*`; `ORGANIZATION`.
- **Secret mgmt:** no committed secrets; vault/KMS; rotation; `JWT_SECRET_KEY`; DB creds; `SMTP_*`; `CHATBOT_LLM_API_KEY`; TOTP secrets encrypted; password reset not logged. 
- **Tenant:** `TENANT_ISOLATION_ENABLED=true` after data verify + migration + approval (§8). 
- **MFA:** `MFA_REQUIRED=true`; enforce admin/investigator/compliance; `mfa_pending` cannot read business data; TOTP. 
- **DB security:** PostgreSQL; TLS; least-privilege role; no SQLite prod; backups + `BACKUP_*` verified; no auto-migration in prod (fail closed); separate secrets. 
- **CORS:** explicit https origins; no `*`; `allow_credentials` + matching origins. 
- **Logging/audit:** no PII/national IDs/credentials/doc contents in logs; `AuditLog` retained; `CLAIM_STATUS_UPDATED`; `INVESTIGATION_*`; `CLAIM_RISK_ALERT_*`; no silent notification drop; log retention. 

**REQUIRES-INFRASTRUCTURE/PRODUCTION-ACCESS; not verified here.**

## 14. Tests executed & exact results

Run in project venv. **No migrations; no PG; ephemeral SQLite (`tests/conftest.py`); no production data; no weakened tests; no commit/push.**

- `python -m pytest tests/ -q` → **319 passed, 1 warning** (`StarletteDeprecationWarning`, non-failing). Incl. **test_phase61_claims_authorization** (11), **test_phase61_claims_authorization_http** (16), **test_phase7a_postgresql_ids_and_governance** (14), **test_departmental_scoping**, **test_departmental_upgrades**, **test_security_hardening**, **test_enterprise_operations** (tenant), **test_claim_timeline**, **test_evidence**, **test_phase4_policy_validation**, **test_supervised_ml_audit**, **test_system**.
- Frontend `npx vitest run` → **15 passed / 4 files** (incl. AdminDashboard 4, apiClient 7; pre-existing jsdom `navigation` stderr non-failing).
- `npm run build` (frontend) → **success** (Vite 5, 1487 modules).
- `node scripts/verify_typography.mjs` → **ALL CHECKS PASSED**.
- `python -m py_compile` all changed backend files → success.

**Not executed:** real browser E2E; **PostgreSQL live**; production deploy; migration; ML retraining/promotion. **No test weakened.**

## 15. Browser verification results (Task I)

**NOT performed in a real browser.** No Playwright/Cypress infra; vitest+jsdom **component/API-client** evidence only (`AdminDashboard`, `apiClient`, `SecurityCentre`, `NexaLandingPage`, PHASE 6.1 claims tests). **Do not claim browser-verified.** Frontend screens inspected: claims list/detail `App.jsx`; `FraudInvestigationDashboard` investigation assignment + AI risk; role-specific dashboards + `getSidebar` + role guard; `AdminDashboard` stats; `apiCall` 401/403; `api.listClaims/getClaim/updateClaim/listInvestigations/...`. **PHASE 6.1 `docs/PHASE_6_1_ADMIN_DASHBOARD_VERIFICATION.md` manual checklist** applies; PHASE 7A adds: verify claims list/detail national_id gating by role; investigation no-eligible-investigator pending; neutral notification wording; AI not auto-reject; `CLAIM_STATUS_UPDATED` audit; unauthorised + cross-org 403; expired token 401; MFA. **REQUIRES-INFRASTRUCTURE.**

## 16. Outstanding technical risks

- `TENANT_ISOLATION_ENABLED=false`; NULL-org legacy; admin ORM scoping; no audited cross-org admin. 
- **Auto-`flagged` + auto-open investigation + notification** existing; `flagged` wording; `investigator_id NOT NULL`; no pending-unassigned column. 
- **No full status FSM**; `update_claim_status` reopen finalised not restricted; `CLAIM_STATUSES` whitelist only. 
- `claims.py::_run_ai_claim_analysis` `recipient` admin+investigator vs investigator-only; auto investigation + notification + `flagged`. 
- `national_id` `list_claims`/`get_claim_details` gated but key present empty; `customer_id`/`policy_number`/`amount` management; **OCR `extracted_national_ids`**; `ocr._claims_visible_to_user`. 
- **PostgreSQL unverified**; `_migrate_schema` app-level `ALTER TABLE` (not run by me; prod fail-closed; not migration approval). 
- `claims_extended` **not mounted** in `main.py`. 
- Sensitive `get_claim_details`; `GET /claims/{id}` `national_id` search. 
- **PHASE 6.1 `_migrate_schema`** app startup; not part of my changes. 
- No real browser; no PG; no production. `confirmed_fraud` human + audit. 

## 17. Business approvals still required

1. `TENANT_ISOLATION_ENABLED` enablement + data verify + NULL-org backfill + admin cross-org policy. 
2. `MFA_REQUIRED` + which roles + session length. 
3. Claim-status **transition matrix** (§10). 
4. **Auto-`flagged` + auto-open-investigation** approval; `flagged` semantics; pending-unassigned (`investigator_id` nullable) vs no-investigation; assignment rules; notification recipients; neutral wording. 
5. **`confirmed_fraud` vs `rejected`; `cleared`; finalised-claim reopening; rescoring finalised.** 
6. **Field-level data-access matrix** (§11) incl. `national_id`, `customer_id`, `policy_number`, `amount`, contact, doc metadata, AI/investigation; OCR `extracted_national_ids`. 
7. `system_admin` cross-org + audit. 
8. Claim-policy coverage rules (`validate_claim_against_policy`) unchanged. 
9. Production infra/secrets; `JWT_SECRET_KEY`; DB; CORS; backups; logging. 
10. Mounting `claims_extended`. 

## 18. Recommended next phase

**Stop PHASE 7A. Do not start PHASE 7B.** No commit/push/migration/deploy/ML-promotion. Next phase (only after approvals §17): implement approved status FSM; enable tenant isolation with verified data + NULL-org plan + audited admin cross-org; resolve pending-unassigned investigator (nullable + migration approval); real browser E2E; **PostgreSQL live verification**; MFA production rollout; production env/secret hardening; sensitive-field minimisation per matrix; `confirmed_fraud`/`rejected` semantics. **Keep AI advisory; human-in-the-loop.**

---

### Status summary

- **IMPLEMENTED+TESTED:** hardcoded-id removal; in-org active investigator; no-eligible handling; no notification discard; neutral wording; advisory AI; `flagged` only submitted/in_review + not final; auto-investigation only with real investigator + audit; `CLAIM_STATUSES`; audit transitions; `national_id` gating; PG `claim_lookup_filter`; `enforce_production_security`. 
- **IMPLEMENTED-NOT-FULLY-VERIFIED:** tenant-isolation safety for enabling; PostgreSQL; admin cross-org; full field matrix; `_migrate_schema`. 
- **IDENTIFIED-NOT-IMPLEMENTED:** full status FSM; reopen-final; `confirmed_fraud` vs `rejected`; pending-unassigned column; claims_extended mounting; OCR `extracted_national_ids` minimisation. 
- **REQUIRES-BUSINESS-APPROVAL:** §17. 
- **REQUIRES-INFRASTRUCTURE/PRODUCTION-ACCESS:** real browser; PostgreSQL; production secrets/env; `TENANT_ISOLATION_ENABLED=true`; `MFA_REQUIRED`; backups.
