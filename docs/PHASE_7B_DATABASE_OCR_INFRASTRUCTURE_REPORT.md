# PHASE 7B — DATABASE, OCR AND INFRASTRUCTURE VALIDATION

**System:** Fidelity Life Assurance Zimbabwe – NEXA AI Fraud Claims Detection System
**Project:** `C:\Users\user\Desktop\FIDE-AI-Fraud-Detection`
**Phase:** PHASE 7B (follows PHASE 7A). Inspection + safe remediation + documentation.
**Date:** 2026-12-01
**Scope:** Database architecture, initialisation, SQLite/PostgreSQL compatibility, Alembic readiness, seeding, OCR pipeline, document storage/upload security, national-ID protection, tenant-isolation readiness, backup/recovery, Docker/infrastructure, automated testing.

**Status taxonomy (every finding is classified):**
`Verified and working` · `Implemented and tested` · `Implemented but not fully verified` · `Identified but not implemented` · `Requires business approval` · `Requires infrastructure access`.

**Hard restrictions honoured:** no commit/push; no deploy; **no migrations executed** (by me); no operational-database changes; no production claim/policy records modified; no invented DB records/policy; ML production artifact `backend/app/ml/models/fraud_classifier.joblib` **not** promoted/replaced/overwritten; production credentials/secrets unchanged; `TENANT_ISOLATION_ENABLED` **unchanged (`false`)**; no tenant isolation enabled; no PHASE 8. All pre-existing uncommitted changes preserved. No tests weakened or deleted; no functionality removed. Operational `data/frauddb.sqlite` checksum `425f059b1318e6ab99cc2603a5427b13` before and after; `fraud_classifier.joblib` checksum `210a284684b52a3b4560022e0993ffd4` before and after. All inspection on read-only copies; all execution tests on **isolated temporary databases**, never `data/frauddb.sqlite`.

**Important caveat:** a passing test suite is not proof of production readiness. SQLite tests are not PostgreSQL tests. **PostgreSQL was NOT tested** (no server/binary in this environment; see §5). **Backup restoration was tested only for SQLite on isolated temporary copies; PostgreSQL backup/restore was NOT tested; no disaster-recovery rehearsal occurred** (see §13).

---

## 1. Executive summary

PHASE 7B independently re-inspected the current working tree, applied a small set of **safe, additive** corrections, added 30 focused tests, ran the full mandated test suites, and documents a large body of verified findings plus unresolved risks. **AI remains advisory only; no claim is auto-approved/rejected on OCR results or OCR confidence; human verification is required.**

**Core technical conclusions:**
- **Database default:** `DATABASE_URL` if set, else **PostgreSQL** (`postgresql+psycopg://POSTGRES_USER:POSTGRES_PASSWORD@POSTGRES_HOST:POSTGRES_PORT/POSTGRES_DB`); in **non-production**, if PostgreSQL is unreachable, **silent fallback to local SQLite `data/frauddb.sqlite`**; in production SQLite is **refused** and PG-connect failure **fails closed**. `POSTGRES_*` ship with insecure `postgres`/`postgres` defaults. **There is no `backend/app/database.py`.** `backend/app/database.py` named in the task does not exist; DB setup is `backend/app/services/db.py`. Alembic lives at top-level `alembic/`, not `backend/alembic/`. (`Verified`.)
- **SQLAlchemy abstraction** is used throughout (no raw SQL in app code; one raw `ALTER TABLE` in `_migrate_schema`; `func.*`; no `exec_driver_sql`; no `engine.execute`). A handful of **non-portable patterns** are **not** PostgreSQL-safe (see §4/§5). (`Verified` for SQLite; `Identified but not implemented` for PG fixes; **PG not tested**.)
- **Foreign keys are DECLARED but NOT ENFORCED on SQLite** (`PRAGMA foreign_keys` default OFF per connection; no `PRAGMA foreign_keys=ON`); **verified orphan insert succeeds**. Operational DB currently has **0 FK violations + `integrity_check=ok`**. **PostgreSQL enforces FKs by default.** My attempt to enable `PRAGMA foreign_keys=ON` was **reverted** because it broke existing tests that construct orphan rows and could affect operational writes; **finding documented, not implemented.** (`Verified` non-enforcement on SQLite; `Identified but not implemented`.)
- **Transactions:** `SessionLocal(autocommit=False, autoflush=False)`; `get_db` yields + closes; **no auto-commit**; endpoints/services call `db.commit()`; rollback in `_run_ai_claim_analysis`. **BUT `log_audit_trail` calls `db.commit()`**, which **commits the caller's pending session** (verified: caller `rollback()` cannot undo) — **transaction atomicity is not guaranteed**; partial commits possible in elevated-risk flow. **`get_db` now explicitly `db.rollback()`s on exception** (`Implemented and tested`); `log_audit_trail` issue **documented, not changed**. `_migrate_schema` swallows non-production errors; `init_db()` auto-creates + auto-adds nullable columns on startup **outside Alembic**. (`Verified`.)
- **Sessions** are closed (`get_db` finally; background tasks `SessionLocal()` + `db.close()`; `log_audit_trail` rollback; `claims_extended` closes). (`Verified`.)
- **Background jobs** use `SessionLocal()` (same `engine`/`get_database_url`), `tenant_service.bound_tenant(organisation_id)`, fresh session, `commit`/`rollback`/`close`. `claims_extended` not mounted. (`Verified`.)
- **Tenant model:** `organisations` table + nullable `organisation_id` on most tables; app-level `assert_claim_access` + ORM `tenant.py` `with_loader_criteria`; `TENANT_ISOLATION_ENABLED=false`. **Operational data is NOT tenant-ready** (see §12). **Not enabled.**
- **OCR pipeline is a "best-effort" extraction layer, NOT production-grade.** Honest flags + `processing_status`, SHA-256, confidence, `missing_fields`, `has_date_mismatch`, manual verification/correction, audit. **But** PDF extraction returns a **placeholder** (real `pdf_text_extractor.extract_pdf_text` is NOT used by the OCR pipeline); confidence is **hardcoded**; OCR **errors are swallowed** to `failed`; `known_hashes` **duplicate detection is broken**; national IDs stored/exposed in multiple places; **no malware scanning**. (`Verified`.)
- **Document upload:** `POST /claims/submit` (documents) + `POST /ocr/upload`. Filename sanitisation (`os.path.basename`, prefix, UUID) + **path-traversal safe**; **no executable serving** (documents not mounted; no download endpoint); `MAX_DOCUMENT_SIZE_MB=20` **only on `/ocr/upload`**; `/claims/submit` has **no size limit, no type/MIME/content validation, reads whole file in memory**; **`/ocr/upload` type check is `or` (not `and`) + no content sniffing**; no per-file quota; no temp cleanup guarantee; **no malware scanning**; ownership + (now) org checks on OCR; **evidence API has NO org/role checks + user-supplied `file_path` → arbitrary local file read + SHA-256 oracle**. (`Verified`.)
- **National-ID protection is PARTIAL.** `claims.py` gates `national_id` by `CLAIM_SENSITIVE_ROLES` + `_can_view_sensitive_claimant`; dashboard minimised. **BUT** `lookup.py /customers`, `forensics.py`, `fraud_network.py`, `historical_behavior.py`, `chatbot.py`, `document_forensics`, `OCRDocument.extracted_national_ids`, `Customer.national_id`, `Claim.beneficiary_nin`, `ClaimBeneficiaryChange.beneficiary_nin`, `FraudNetworkNode.national_id`, `OCR` `raw_text`, `chat_messages`, `OCR_FIELD_CORRECTED` audit, `document_forensics` expose national IDs to roles not in `CLAIM_SENSITIVE_ROLES`. **No encryption at rest.** Empty national IDs common (**73/82 customers NULL**) + empty adds **+12 `UNVERIFIED_NATIONAL_IDENTITY`**. (`Verified`.)
- **Backup/recovery:** `scripts/backup_db.py` (SQLite **online backup** + `PRAGMA integrity_check` + SHA-256 manifest; PostgreSQL `pg_dump` custom + `pg_restore --list`); `scripts/verify_backup.py`; `scripts/restore_db.py` (checksum verify; **production guard `--confirm-production`**; SQLite restore; PG `pg_restore --clean --if-exists`). **Not automated/scheduled.** Backups contain **full sensitive data**, **not encrypted**, output dir `backups/` + default `ROOT/backups`, **NOT in `.gitignore`.** **SQLite restoration tested on isolated copies; PG backup/restore NOT tested; `pg_dump`/`pg_restore` not present.** **PostgreSQL backup likely broken for SQLAlchemy `+psycopg` URLs** + credentials-in-argv. `BACKUP_VERIFICATION_CONFIGURED`/`BACKUP_LAST_VERIFIED_AT` are **manual flags**. **No DR readiness claimed.** (`Verified` SQLite; `Identified`; `Requires infrastructure access`.)
- **Docker/infra:** single `Dockerfile` (python:3.11-slim, **root, no `.dockerignore`, `COPY backend/`, no secrets-exclusion, no `USER`, `MODEL_DIR` unused**, `psycopg2-binary`+`psycopg`, Tesseract **NOT installed**, `ml/` not copied, `EXPOSE 8010`, `uvicorn 0.0.0.0`). `docker-compose.yml` **postgres:15-alpine + `postgres`/`postgres` + DB port `5433:5432` exposed + no healthchecks + `depends_on` not `service_healthy` + insecure `JWT_SECRET_KEY` default + no restart**. `.gitignore` doesn't ignore `backups/`, `*.sqlite`, `data/documents`, `*.dump`. **Production hardening exists in app** (`enforce_production_security`, JWT/CORS/PG guards) but **not in infra**. `/health` is **static** (not readiness; `/security/overview` does `SELECT 1`). **CORS dev default includes `*` + credentials** (Starlette echoes origin; production strips `*`). No real `.env` in repo; `.env.example`. CI uses ephemeral SQLite + `ci-only-secret`. **No PG CI.** (`Verified`.)
- **Safe corrections implemented & tested:** `get_db` rollback-on-exception; **`data/seed_db.py` idempotency** (was `IntegrityError` on 2nd run; now no-op, no overwrite); **OCR org isolation** (`_claims_visible_to_user` org filter + `get_ocr_document` org check; single-tenant NULL-org unaffected; nothing invented); +30 tests. **A SQLite `PRAGMA foreign_keys=ON` change was tried and reverted** (not safe against current tests/operational; documented).

**Results:** backend **349 passed, 2 warnings**; frontend **15 passed / 4 files**; `npm run build` **success** (Vite 5.4.21, 1487 modules); `node scripts/verify_typography.mjs` **ALL CHECKS PASSED**. **PostgreSQL NOT tested.** **Migration execution not performed by me** (one pre-existing test runs `alembic upgrade head` on a disposable temp SQLite DB; see §6). **Not production-ready.**

---

## 2. Initial Git status

Captured before any change. Branch `main`, up to date with `origin/main`. **No commits/pushes performed.**

**Staged (to-be-committed) pre-existing:** deletions of many tracked `__pycache__/*.pyc`; `changed-today.txt` deleted.

**Pre-existing unstaged modifications (preserved, not touched by me):** `.gitignore`, `README.md`, `backend/app/api/claims.py`, `backend/app/api/claims_extended.py`, `backend/app/api/investigations.py`, `backend/app/core/config.py`, `backend/app/main.py`, `backend/app/ml/fraud_engine.py`, `backend/app/ml/inference.py`, `backend/app/ml/models/fraud_classifier.joblib`, `backend/app/ml/supervised.py`, `data/frauddb.sqlite`, `frontend/src/App.jsx`, `frontend/src/api/apiClient.js`, `frontend/src/components/dashboards/AdminDashboard.jsx`, `frontend/src/index.css`, `frontend/src/test/apiClient.test.js`, `ml/train.py`, `ml/train_supervised.py`, `scripts/verify_typography.mjs`, `tests/test_phase4_data_assistance.py`, `tests/test_supervised_ml_audit.py`.

**Pre-existing untracked:** `backend/app/ml/models/backups/`, `backend/app/ml/models/fraud_classifier.candidate.joblib`, `docs/PHASE_6_1_ADMIN_DASHBOARD_VERIFICATION.md`, `docs/PHASE_7A_CLAIMS_GOVERNANCE_SECURITY_REPORT.md`, `docs/SUPERVISED_MODEL_AUDIT.md`, `frontend/src/test/AdminDashboard.test.jsx`, `tests/test_phase4_policy_validation.py`, `tests/test_phase5_training_pipeline.py`, `tests/test_phase61_claims_authorization.py`, `tests/test_phase61_claims_authorization_http.py`, `tests/test_phase7a_postgresql_ids_and_governance.py`, plus a stray `UsersuserAppDataLocalTempopencodefidelity-site.html`, `changed-today.txt`. **ML artifacts untouched; operational DB not modified.** Also `data/documents/*` and `data/frauddb.sqlite` are **tracked in Git** (notable; §9/§14).

**My additions (PHASE 7B):** `backend/app/services/db.py` (get_db rollback), `backend/app/api/ocr.py` (org isolation), `data/seed_db.py` (idempotency), `tests/test_phase7b_database_ocr_infrastructure.py` (new, 30 tests), `docs/PHASE_7B_DATABASE_OCR_INFRASTRUCTURE_REPORT.md`. `tests/conftest.py` is modified in the working tree (additive `Organisation` import + seeds organisations `1`/`2` in the ephemeral test DB; **does not weaken tests**; verify provenance against your own baseline — it is not relied upon by my added tests; my FK-pragma experiment that motivated it was reverted). Junk temp files created during inspection were removed.

---

## 3. Database architecture findings

**Location of truth:** `backend/app/services/db.py`. **No `backend/app/database.py`.** Models `backend/app/models/sqlalchemy_models.py` (SQLAlchemy `declarative_base`, 30 mapped classes / **29 tables**). `backend/app/models/pydantic_models.py` separate (API). No `backend/app/models/__init__` re-export issues; `init_db` imports `sqlalchemy_models`. **No `database.py`.** (`Verified`.)

**Default database:** `get_database_url()`. `DATABASE_URL` (non-empty) wins; production + sqlite `DATABASE_URL` → `RuntimeError`. Else **PostgreSQL** `postgresql+psycopg://{POSTGRES_USER}:{POSTGRES_PASSWORD}@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}`. `POSTGRES_USER=postgres`, `POSTGRES_PASSWORD=postgres`, `POSTGRES_HOST=localhost`, `POSTGRES_PORT=5432`, `POSTGRES_DB=frauddb` (insecure defaults; password never printed by app; **`.env.example` ships `postgres`**). **Non-production fallback:** on any connect error → **SQLite `data/frauddb.sqlite`**. Production: refuses silent SQLite + raises. (`Verified`.)

**Both SQLite and PostgreSQL "supported"** in code (`postgresql+psycopg`, `psycopg`, `psycopg2-binary`, `sqlite`), but **SQLite is explicitly banned in production** and **PostgreSQL live behaviour is unverified here** (§5). The shipped operational `data/frauddb.sqlite` is **SQLite**, and it is **tracked in Git**. (`Verified`; PG `Unverified`.)

**Engine:** `create_engine`; `pool_pre_ping=True`, `connect_timeout=2` (PG); SQLite `check_same_thread=False`; no `pool_size`/`max_overflow` tuning; no `pool_recycle`; no SSL/TLS args for PG; no `application_name`; `echo=False`. `connect_timeout=2` is aggressive. No `native_enum` override; `Enum(RoleEnum)` `native_enum=True` (**PG native `roleenum`, members stored by NAME** `SYSTEM_ADMIN`/`CLAIMS_OFFICER`/...; `.value` `system_admin`... used in JWT/API; **not PG-tested**). (`Verified` rendering; PG `Unverified`.)

**Session:** `sessionmaker(autocommit=False, autoflush=False, bind=engine)`; `get_db` `try/yield/except-rollback/finally-close`. **No automatic commit.** `log_audit_trail` `db.add; db.commit()`. (`Verified`.)

**Transactions & rollback:** `db.commit()` explicit; `_run_ai_claim_analysis` `try/except db.rollback()/finally db.close()`; `log_audit_trail` `try/commit/except db.rollback()`. **`get_db` now rolls back on exception.** **Caveat:** `log_audit_trail`'s `db.commit()` **commits caller-pending work** + is called mid-flow → **no global atomicity**; `_run_ai_claim_analysis` can commit `flagged`+assessment before notifications/investigation, then a later `rollback()` won't undo committed parts. **`log_audit_trail` swallows its own exceptions.** **Recommendation (not implemented):** make audit write flush-only within caller's transaction or use a savepoint/separate session; commit once at end. (`Verified`; `Identified but not implemented`.)

**Sessions closed:** `get_db` finally; background `db.close()`; `_run_ai_claim_analysis` close; `bootstrap_tenant` close; `seed_database` `db.close()` (not in `finally`!); `claims_extended` close; `evidence` uses request-scoped `get_db`. **`data/seed_db.py` `db.close()` only at end + no rollback; on exception session not closed.** **`evidence.verify_all_integrity` `db.commit()`s.** (`Verified`.)

**Foreign keys & constraints:** FKs declared (`ForeignKey(...)`), unique (`claim_id`, `policy_number`, `username`, `email`, `customer_id`, `slug`, `fnol_reference`, `reference`, `claims.fraud_assessments.claim_id unique`, etc.), `nullable`, `PrimaryKey`, `CHECK` via `Enum`. **SQLite does NOT enforce FKs** (`PRAGMA foreign_keys=0`; orphan insert verified; operational `foreign_key_check`=0). **PostgreSQL enforces.** **`_migrate_schema` adds nullable columns WITHOUT adding a `ForeignKey`** on legacy tables; `organisation_id` on a fresh DB has FK; on a pre-existing DB added as plain `INTEGER`. `organisation_id` FK to `organisations.id`. `claims.assigned_officer_id→users`, `policy_id→policies`, `customer_id→customers`. `ON DELETE`/`CASCADE`: only ORM-level `cascade="all, delete-orphan"` (Claim→documents/beneficiary_changes; KnowledgeDocument→chunks; OCRDocument→corrections); **no DB-level `ondelete`.** `NOT NULL` investigator etc. (`Verified`; PG `Unverified`.)

**Concurrency:** no `with_for_update`, no `SKIP LOCKED`, no optimistic version column, no serialization-level setting; SQLite `check_same_thread=False`; `pool_pre_ping`. Concurrent updates rely on last-write-wins; `log_audit_trail` extra commits widen races. **No PG isolation tested.** (`Verified`; `Identified`.)

**Tenant/organisation model:** `Organisation(id,name unique,slug unique,is_active,created_at)`; `organisation_id` nullable `Integer FK→organisations.id` on most tables; `tenant.py`; see §12. `Enquiry` has no `organisation_id`. `Organisation` not itself tenant-scoped. (`Verified`.)

**Hardcoded paths/credentials:** `data/frauddb.sqlite` fallback path; `DOCUMENTS_DIR` default `data/documents`; `SAMPLE_CLAIM_DOCUMENTS_DIR`; `MODEL_DIR` `ml/models` (**unused**); supervised `backend/app/ml/models/fraud_classifier.joblib`; `FRAUD_MODEL_PATH`; JWT default secret `fidelity-life-nexa-fraud-detection-secret-2026` (prod-guarded); `POSTGRES_*` `postgres`; `.env.example`; compose `postgres`/`postgres`, `local-development-only-change-me`, ports `8010`,`5174`,`5433`,`5432`; `sqlite:////tmp/nexa-ci.sqlite`, `ci-only-secret` CI; seed hardcoded `AdminPass123!`/etc + synthetic national IDs; `seed_db.py` `investigator_id=1` fallback + `recipient_id=1`; `tenant.py` `organisation_id==-1`. **No production secret values are reproduced here.** (`Verified`.)

**SQLAlchemy abstractions:** app code uses ORM `query`/`select`; no raw SQL strings in app; `func.*`; `.ilike`; `or_/and_`; `in_/is_/isnot`; one raw `ALTER TABLE` in `_migrate_schema`; `alembic` uses `Base.metadata.create_all`. **`getattr(policy,"coverage_amount",...)`** references a **non-existent column** (`Policy` has no `coverage_amount`; seed `setattr` no-op; **`UNKNOWN→None`, no coverage limit enforced**). (`Verified`.)

---

## 4. SQLite compatibility findings

Verified on **isolated temporary SQLite** + inspection. **The operational DB is SQLite.** (`Verified`; nothing modified.)

**Works:** `create_all`+`_migrate_schema`; `_migrate_schema` additive; `Enum` stored name + `CHECK`; `JSON` stored as TEXT + serialized; booleans `0/1`; `utc_now`; `NULL`; `ilike`→`LIKE` (case-insensitive ASCII in SQLite); `or_/in_/is_`; `func.*`; `Serial→INTEGER PRIMARY KEY`→`AUTOINCREMENT`-ish; `claim_lookup_filter` numeric-only matching; **numeric-string `Claim.id==int`** coerced by SQLite affinity (works on SQLite, **fails on PG** §5). `PRAGMA integrity_check`. `sqlite3.backup`. (`Verified`.)

**SQLite-specific / divergent:** `check_same_thread=False`; **`PRAGMA foreign_keys` OFF** (not enforced; PG enforces); `LIKE`/`ILIKE` case-insensitivity differences + `ilike` **unescaped `%`/`_`**; `Boolean` truthiness; `DATETIME` stores naive UTC string (`timestamp without time zone` PG); **no `CREATE TYPE` enum** (CHECK on SQLite vs native on PG); `func.date` semantics; no `JSONB`; no real `Decimal`/`NUMERIC` (Float); **`_migrate_schema` raw `ALTER TABLE ... ADD COLUMN`** `type_sql` compiled per dialect; **`_migrate_schema` non-production swallows errors.** (`Verified`.)

**Financial:** `Claim.amount = Float`, `FirstNoticeOfLoss.estimated_amount = Float`, `func.sum(Claim.amount)`, `func.avg`, `func.coalesce(...,0.0)`, `risk_score Float`, `confidence_score Float`, `strength Float`. **No `Decimal`/`Numeric`; no `currency` column; no minor-units.** `claim_amount: float` form; **no `ge=0`, no NaN/Inf rejection.** Currency not modeled (`zim_config` lists accepted currencies but not persisted). `policy.coverage_amount` referenced but **not a column.** (`Verified`; `Identified`.)

**Case sensitivity:** `=` exact (both); `ilike`; `Customer.national_id` stored; `Policy.policy_number==strip`; `User.username`; `RoleEnum`. (`Verified`.)

**Identifiers:** integer `id` PK `Serial`; string `claim_id`, `customer_id`, `policy_number`, `username`, `email`, `slug`, `fnol_reference`; **`FraudNetworkNode.id` STRING PK**; `Organisation.id int`. **PHASE 7A `claim_lookup_filter`** used in `claims.py`/`investigations.py`. (`Verified`.)

**Empty/NULL national IDs:** `Customer.national_id` nullable; **`national_id=""` vs `NULL`**; `_naive_dt`; `or_(isnull)`. `fraud_engine` `not cust_nat_id or len<5`→**+12**; `national_id` `None`/`""`. (`Verified`.)

**Safe remediation note:** my SQLite `PRAGMA foreign_keys=ON` experiment **broke existing tests** (orphan construction + no org row) and **was reverted**; **not** a safe change as-is. (`Identified`.)

---

## 5. PostgreSQL compatibility findings

**PostgreSQL was NOT tested.** No `postgresql` server, no `psql`/`pg_ctl`/`initdb`, **no `pg_dump`/`pg_restore`** binaries; `psycopg` v3 **3.3.8** present (`psycopg2` not installed; requirements lists `psycopg2-binary`+`psycopg`); **no production PG connection; nothing connected.** Verified **offline SQL compilation to `postgresql` dialect** only. **Classification: PostgreSQL compatibility = UNVERIFIED. Do not claim full PG compatibility.** `PG-INCOMPATIBLE` = would fail/behave differently on PG; needs isolated PG verification.

**PG-INCOMPATIBLE / RISKY patterns (`Identified but not implemented`; NOT PG-verified):**

1. **`Claim.id == <string>` `integer = text`.** e.g. `fraud.py:50 (Claim.claim_id==claim_id)|(Claim.id==claim_id)`; `forensics.py:186`; **`ocr.py` `Claim.id==claim_reference` (string) ×3**; `chatbot.py:406`; `claims_extended.py` (unmounted); `fraud_network`... **SQLite coerces; PG `DataError`.** **PHASE 7A `claim_lookup_filter` fixes only `claims.py`/`investigations.py`.** `claims.py:44`,`claims_extended`,`claim_timeline`,`historical_behavior`,`services/*` use **int** `claim_id` → OK on PG. `_naive_dt`. (`Verified` render; PG `Unverified`.)
2. **`OCRDocument.claim_id == ref_id`** comparing int column to string `ref_id` (chatbot). 
3. **`func.date(AuditLog.timestamp)`** PG `date(timestamp without time zone)` OK-ish; but `AuditLog.timestamp >= tz-aware-UTC start` against **`timestamp without time zone`** + session `TimeZone` → **possible silent shift**; `AuditLog.timestamp` naive UTC. 
4. **`utc_now()` returns tz-aware UTC** but columns are **`DateTime` `timestamp without time zone`**; SQLAlchemy renders `TIMESTAMP WITHOUT TIME ZONE`. **Storing aware datetimes into `timestamp without time zone` on PG** → PG applies session-tz conversion; reads back **naive**; `_naive_dt` used in policy checks but **NOT** in `_run_ai_claim_analysis` `(submission_date - incident_date).days`, `isolation_*`, `reporting_delay_days`, `days_since_inception`, `security` filters. **naive↔aware `TypeError` risk; cross-DB timezone skew.** `claims.submit` `incident_dt` may be tz-aware; `submission_date=utcnow`. `DateTime(timezone=True)` not used. (`Verified` SQLite; PG `Unverified`.)
5. **`Enum(RoleEnum)` native `roleenum`.** Members stored by **NAME**. `role='system_admin'` (value) `INSERT` → **invalid enum on PG** + `CHECK` on SQLite. `create_all` emits `CREATE TYPE`. PG enum values can't be removed in a transaction; adding values needs `ALTER TYPE`. **`_migrate_schema` won't add enum labels.** PG `roleenum` ordering. (`Verified` render; PG `Unverified`.)
6. **`JSON` column.** `payment_account_refs`, `indicators`, `extracted_fields`, `extracted_national_ids`, `claim_ids`, `evidence`, `detail`, `summary`, `evidence_documents`, `forensic_findings`, `embedding`, `missing_fields`, `flags`. SQLite TEXT + JSON serialization vs **PG `JSON`** (not `JSONB`); **no `JSONB` ops; no `->`/`->>`/`@>`; no JSON path;** `JSON` `nullable`, lists/dicts. `flags != None`. `JSON` mutable in-place needs `flag_modified` (app **reassigns** `doc.extracted_fields=fields` ✓). JSON **`null` vs SQL NULL**. (`Verified`; PG `Unverified`.)
7. **`_migrate_schema` raw `ALTER TABLE ... ADD COLUMN`** `type_sql` dialect-compiled; **adds nullable col WITHOUT FK**; SQLite/PG differences; **`_migrate_schema` adds columns to existing tables; `create_all` doesn't;** PG `ALTER TABLE ADD COLUMN nullable` rewrites; **not Alembic.** 
8. **`func.*`, `or_`, `in_`, `is_`, `ilike`** — portable; **`ilike` `%`/`_` unescaped**; `like(escape)` not used. `func.distinct`. `group_by(func.date(...))`. 
9. **Concurrency:** no `with_for_update`; PG `READ COMMITTED` default; SQLite serialized; **last-write-wins; `log_audit_trail` commits widen races;** no `RETURNING`; no `ON CONFLICT`; **`Serial` vs SQLite;** `claim_id` app-generated `CLM-2026-{uuid6}` (no PG sequence reliance). `FraudNetworkNode` string PK app-generated. 
10. **Transaction isolation:** `autocommit=False`; `pool_pre_ping`; no PG isolation testing; `_migrate_schema` `engine.begin()`. 
11. **`Enum`** vs `VARCHAR`; `native_enum`. 
12. **Boolean** `== False`/`== True` in queries (`is_active==True`, `mfa_enabled`, `read==False`, `or_(isnull,==False)`, `is_manually_verified==False`, `policy_validated`...) — PG `boolean = boolean` OK; SQLite `0/1`. `or_(OCRDocument.is_sample_document.is_(None), ==False)`. 
13. **`national_id`/`claim_id` case + NULL.** 
14. **`Policy` no `coverage_amount`; `getattr`.** 
15. **`func.sum` returns `Decimal` on PG NUMERIC but `Float` col → `float`; `func.sum(Claim.amount) or 0.0`.** 

**Numeric-string PK handling** (PHASE 7A `claim_lookup_filter` + my tests `test_claim_lookup_filter_*`, `test_numeric_primary_key_*`): pure-integer string → `Claim.claim_id==X OR Claim.id==int(X)`; else string-only; blank/garbage safe. **`Implemented and tested` (on SQLite; PG behaviour of `claims.id=int` safe; but the other unfixed spots in §5.1 remain).**

**Clean DB on PG:** `create_all` + `_migrate_schema` would create tables + `roleenum`; operational data NOT migrated by me; `organisations` empty + `organisation_id` NULL... PG would **reject orphan `organisation_id`** when enforced → legacy data import would need cleanup first. **Not tested.**

---

## 6. Alembic migration audit

**Configured correctly?** `alembic.ini` `script_location=alembic`, `prepend_sys_path=.`, `version_path_separator=os`, `compare_type=True`, sqlalchemy.url comment, logging. `alembic/env.py`: `target_metadata=sqlalchemy_models.Base.metadata`, `compare_type=True`, `_url()=os.getenv("DATABASE_URL") or get_database_url()`, offline+online, `NullPool`, sqlite `create_engine`. **`repo_root` sys.path.** (`Verified`.)

**Critical:** `_url()` calls `get_database_url()`. If `DATABASE_URL` unset, `get_database_url()` returns **PostgreSQL `postgresql+psycopg://postgres:postgres@localhost:5432/frauddb`**, NOT the SQLite `data/frauddb.sqlite` the **app engine** may have fallen back to. **Alembic would target PG while app runs SQLite** unless `DATABASE_URL` is set explicitly. **Migration target can be inconsistent with app runtime.** And **`DATABASE_URL` can contain credentials; `_url()` not printed by me.** `POSTGRES_*` defaults `postgres`. (`Verified`; `Identified`.)

**Migration files inspected:** **single revision `alembic/versions/0001_initial_schema.py`.** `revision="0001_initial_schema"`, `down_revision=None`, `branch_labels=None`, `depends_on=None`. **Valid parent relationships** (no parent; no orphaned revisions; `alembic/versions/__pycache__` cache only). `alembic/script.py.mako`. `MIGRATIONS.md`. 

**`upgrade()` = `Base.metadata.create_all(bind=op.get_bind())`.** Creates missing tables in dependency order. **Does NOT alter existing tables; no new nullable columns; no data backfill; no enum changes.** On a **clean** DB produces full current schema; **on an existing DB created by `init_db()`, `alembic upgrade head` no-ops `create_all` then stamps `alembic_version`.** **`_migrate_schema()` also adds nullable columns outside Alembic** → **schema can drift; `compare_type=True` can't catch it at inspect time; no `alembic check`.** 

**`downgrade()` = `Base.metadata.drop_all(bind=op.get_bind())`. DESTRUCTIVE.** "only use against a disposable database." **Drops all tables.** **MIGRATIONS.md claims "No data is altered, dropped or modified by any migration."** — **contradicted by `downgrade()`.** (`Verified`.)

**Do existing migrations match current SQLAlchemy models?** Baseline `create_all` from **current** `Base.metadata`, so **on a clean DB it matches at creation**, but **no `alembic check`/autogenerate diff was run against a populated existing DB; cannot confirm no drift; `_migrate_schema` adds columns Alembic doesn't know; operational DB has NO `alembic_version`.** `organisation_id`, `mfa_*`, `password_reset_*`, etc. added historically by `_migrate_schema`. **Not verified.** 

**Destructive operations:** `drop_all` in `downgrade`; (app `_migrate_schema` never drops/renames/modifies; `_migrate_schema` `ALTER TABLE ADD COLUMN`; nothing drops data in `upgrade`). **No hardcoded records in migration `upgrade`.** 

**Assumes existing data / hardcoded records?** No. `create_all`. No data backfill. `hardcoded id=1` not in migration. 

**Clean DB init safely?** `init_db()` (create_all + `_migrate_schema`) verified on isolated temp (29 tables + FKs + CHECKs; idempotent). `alembic upgrade head` on disposable → see below. `init_db()` + `_migrate_schema` in production `_migrate_schema` failure raises. **No previously committed SQLite required.** `data/seed_db.py` then optional seed. `scripts/bootstrap_tenant.py`. (`Verified` for `init_db`; **migration execution not performed by me**.)

**Classification:**
- **Migration files inspected:** `0001_initial_schema.py`, `env.py`, `script.py.mako`, `alembic.ini`, `MIGRATIONS.md`. `Identified` no other revisions. 
- **Migration history verified:** single root revision, no parents, no orphans, no branches. `Verified`. Operational DB has **no `alembic_version`.** 
- **Migration execution tested against isolated database:** **NOT by me.** **BUT** the mandated test suite includes existing `tests/test_enterprise_operations.py::test_alembic_baseline_migration_on_disposable_database`, which runs `python -m alembic upgrade head` on a **disposable `tmp_path` SQLite** with `DATABASE_URL` overridden (NOT operational) → **passed** in my `python -m pytest tests/` run. I did **not** invoke `alembic` myself. 
- **Migration execution not tested:** PostgreSQL migration; `alembic downgrade`; `alembic check`; migrating a populated DB; `alembic stamp`. 
- **No migration executed against operational DB. No migrations added.** 

**Recommended safe sequence (documentation; NOT executed):** backup + verify (`scripts/backup_db.py`,`verify_backup.py`); restore-rehearse on disposable copy; decide source of truth (**stop relying on `_migrate_schema`; `alembic stamp` current schema after a read-only diff**); `alembic check` / `revision --autogenerate` on a scratch copy; review + add **new** explicit revisions (not editing `0001`); ensure **`DATABASE_URL` points at the intended DB** (and matches app); **`organisations` + `organisation_id` data verification before enabling tenant or PG FKs;** verify `roleenum` labels; verify `DateTime`/tz; **run `alembic upgrade head` on a disposable clone first;** then `upgrade` in a maintenance window; **never `downgrade` in production**; restore backup if failed. **Requires business approval + infrastructure access.**

**Contradiction:** MIGRATIONS.md says applied automatically at startup + "no data dropped"; `init_db()` does auto `create_all`+`_migrate_schema` in `lifespan`, and `0001.downgrade` drops all. **Production auto-schema on startup conflicts with PHASE 7A "no auto-migration in prod (fail closed)"** claim. `Requires business approval` to align.

---

## 7. Database initialisation findings

**Startup:** `main.lifespan` → `enforce_production_security(settings)` → `init_db()` → `_seed_knowledge_packages()`. `init_db()` `Base.metadata.create_all(bind=engine)` + `_migrate_schema()`. `SessionLocal` bound to `engine` at import. **`get_db` request-scoped.** (`Verified`.)

**`init_db()` on clean temp DB:** **29 tables** + FKs + CHECKs + indexes; idempotent; `_migrate_schema` no-op on fresh. (`Implemented and tested`.) 

**`_migrate_schema()`:** adds **missing nullable** columns (no Python default... reads `col.nullable`; **adds even if `col.default`/`server_default` set**, actually `if not col.nullable: skip`; adds nullable regardless of default); `type_sql=col.type.compile(dialect)`; **no FK**; never drop/rename/modify; `ALTER TABLE "t" ADD COLUMN "c" <type>`; wrapped `engine.begin()`; **non-production `except: log`, production `raise RuntimeError`.** **Not Alembic.** On operational (schema current) no-op. (`Verified`.)

**Indexes:** `index=True` PKs + FKs; unique indexes; `mfa...`, `password_reset_token_hash`, `organisation_id`, `fnol_reference`, `document_hash_sha256`, `claim_timeline`, etc. **`_migrate_schema` does NOT add indexes for newly added columns.** No explicit `__table_args__ Index`. Required indexes on clean DB via `create_all`. (`Verified`.)

**No previously committed SQLite required:** clean `init_db()` works; but **operational `data/frauddb.sqlite` IS committed** (remove from VCS in a real production; not done here). 

**Tenant seeds:** `Organisation` created by `scripts/bootstrap_tenant.py`; `seed_db.py` does **NOT** create an organisation / set `organisation_id`; operational `organisations` **empty**; `organisation_id` all NULL. `bootstrap_tenant` `PUBLIC_ACCESS`. `scripts/bootstrap_tenant.py`. 

**CI/dev:** `tests/conftest.py` ephemeral `tempfile` SQLite + `seed_database()` + extras; `CI DATABASE_URL=sqlite:////tmp/nexa-ci.sqlite`. `scripts/init_environment.ps1` venv. `run_dev.ps1` **`python data\seed_db.py` on operational DB** + prints demo creds. `scripts/ingest_manuals.py`. 

---

## 8. Seed-script findings

**`data/seed_db.py` `seed_database()`.** `init_db()`; `SessionLocal`. **`data/seed_db.py` is `data/seed_db.py`** (task). `scripts/bootstrap_tenant.py`. 

**Deterministic:** fixed users (6: admin, claims.officer, claims.manager, investigator, compliance, executive), `RoleEnum`, fixed customers `CUST-1001..1007`, policies `POL-*`, claims `CLM-2026-9001..9008`, `AuditLog`, `Notification`. **NOT fully deterministic:** `get_password_hash` **random salt** per run; `datetime.now(timezone.utc)` for assessments/investigations; `fraud_engine` outputs depend on code; `uuid` not in seed. `FraudAssessment` `assessed_at=now`. **`setattr(policy,"coverage_amount",...)` no-op (no column).** (`Verified`.)

**Idempotency — FIXED (`Implemented and tested`).** Was: `if db.query(User)...admin` (skip users); `if Customer.count()<5`; **`if existing_claims_count < 10` → seeds 8 scenarios → re-run `8<10` → `IntegrityError UNIQUE constraint failed: claims.claim_id`**; message `"Re-seeding claims and cases..."` misleading; per-claim `db.commit()`. **Now:** anchor on `CLM-2026-9001`; per-scenario `if claim_id exists: continue`; **never overwrites; no deletion.** Verified: 2nd run no-op, counts stable (6/8/7/7). **But:** **not wrapped in one transaction**; `db.close()` not `finally`; `db.rollback()` not called; **`investigator_id=investigator_user.id if investigator_user else 1`** hardcoded `1` fallback; `recipient_id=1`. `bootstrap_tenant` is the safe idempotent path. 

**Administrative accounts:** seeded `hashed_password=get_password_hash("AdminPass123!")` etc **PBKDF2-HMAC-SHA256 100k salted** (not plaintext in DB; verified). **BUT** hardcoded **well-known demo passwords in source**; **plaintext creds PRINTED** at end; `run_dev.ps1` prints; `scripts/ingest_manuals.py` env default `AdminPass123!`; `PASSWORD_MIN_LENGTH=12` **bypassed** by `get_password_hash` direct; **not safe for production;** `organisation_id` NOT set; no `mfa_enabled`. `scripts/bootstrap_tenant.py`: `--admin-password` CLI (**shell-history/process-list exposure**); length-checked `PASSWORD_MIN_LENGTH`; `get_password_hash`; not printed; **refuses if user exists; `TENANT_ISOLATION_ENABLED` or `--allow-single`.** **Passwords never stored plaintext** (`verify_password` `hmac.compare_digest`; `password_reset_token_hash` SHA-256; `mfa_secret` stored **plaintext**!). 

**No invented production records by me.** Seed inserts **synthetic PII** (`national_id` like `63-289412-A-18`, names, policy numbers) — clearly **demo/dev seed**; must not be used on production. `scripts/bootstrap_tenant.py` doesn't seed claims. 

**Tenant/org seeding:** `bootstrap_tenant.py` creates `Organisation` + `system_admin` `organisation_id=org.id`. `seed_db` no. 

**tests/conftest.py:** `seed_database()` + extras (`CLM-TEST-FOREIGN`, `CLM-NET-N1`, audit, `OCRDocument`, `Organisation`...). ephemeral. 

**My change:** seed idempotency (`Implemented and tested`); `data/seed_db.py`. Not changing printed creds / `investigator_id` fallback / not-atomic (`Identified`; would need approval).

---

## 9. OCR pipeline findings

**Components:** `POST /ocr/upload`, `POST /claims/submit` (documents), `POST /claims/{id}`... `backend/app/ocr/ocr_service.py` `DocumentVerificationModule.process_document`, `TesseractOCRProvider`, `AzureDocumentIntelligenceProvider`, `backend/app/ocr/pdf_text_extractor.py`, `backend/app/api/ocr.py`, `backend/app/api/claims.py::_run_ai_claim_analysis`, `claims_extended._background_process_claim` (unmounted), `backend/app/services/document_forensics.py`, `backend/app/services/sample_documents.py`, `backend/app/services/evidence.py`. 

**Flow:** validate type → size → resolve claim → save file `DOCUMENTS_DIR/OCR_{uuid8}_{safe}` → `OCRDocument` `processing` → `process_document` → **`document_verifier.provider.extract_text` AGAIN** → store `document_type`, `document_hash_sha256`, `ocr_engine`, `raw_text` (FULL), `confidence_score`, `extracted_fields`(dates/amounts/national_ids), `extracted_dates`, `extracted_amounts`, `extracted_national_ids`, `has_date_mismatch`, `missing_fields`, `flags`, `completed`, `processed_at`; **on exception → `failed` + `processing_error` flag; swallowed**; audit `OCR_DOCUMENT_UPLOADED`. `ClaimDocument` separate (claims.py `save_uploaded_file`; no OCR validation; `_run_ai_claim_analysis` runs `process_document` on them + persists `forensic_findings`; **does NOT write `OCRDocument` for claim submissions**). `OCRDocument.claim_id` optional. `is_manually_verified`, `OCRCorrection`, `OCR_DOCUMENT_VERIFIED`, `OCR_FIELD_CORRECTED`. 

**1. Extracted?** Tesseract images→`image_to_string`; `.txt/.json/.log`→read (`confidence=99`); **`.pdf`→`[PDF Document Ingested: <name>]` PLACEHOLDER, `confidence=80`, NO real PDF text; `extracted_*` from placeholder→EMPTY.** `pdf_text_extractor.extract_pdf_text` (pdftotext + pure-Python FlateDecode) **exists but is NOT used by OCR pipeline** (only `sample_documents.py`). `AzureDocumentIntelligenceProvider` **unused; unconfigured→empty; configured→`[Azure ... extracted content]` PLACEHOLDER;** no real HTTP. `HAS_PYTESSERACT` optional; **`pytesseract` commented out in requirements; Tesseract binary not in Docker; `ocr_engine_missing` flag; still `processing_status=completed`.** `unsupported_format`, `file_not_found`, `read_error`, `ocr_execution_error`. **`process_document` does NOT raise; errors→flags.** **`mismatch_details`.** 

**2. Validated?** Format validation before save; **no content sniffing; no `or`-vs-`and`; no re-validation of `extracted_*`.** National-ID regex `\b\d{2}-\d{6,7}-[A-Z]-\d{2}\b` (+`zim_config` formats +`validate_national_id_format`); **no external registry**; **not rejecting low quality.** `date_mismatch` vs claim `incident_date` (`_dates_match`, default `True` on unparseable!); `missing_fields` (`Death Certificate`→Date of Death/Cause of Death; `National ID`→NRN). `has_date_mismatch`. **OCR `date_mismatch` adds +25 `DOCUMENT_DATE_MISMATCH`.** **Amounts regex `100<=val<=1_000_000`.** **Dates regex 3 formats; no validity check; no `strptime` at storage; `_extract_dates` regex only.** **`_dates_match` returns True if either can't parse!** `_extract_national_ids` `list(set(...))`. `flags` strings. `confidence` `>0`. 

**3. Stored?** `OCRDocument` columns; `extracted_fields` JSON; `raw_text` full; `original_value`/`corrected_value` `OCRCorrection`; `ClaimDocument.forensic_findings`; `FraudAssessment.indicators`; `EvidenceRecord`. **`file_path` ABSOLUTE server path stored.** 

**4. Correct claim?** `claim_id` optional; `(Claim.claim_id==ref)|(Claim.id==ref)`; `OCRDocument.claim_id` set to `claim_db.id`; `_claims_visible_to_user`; `_run_ai_claim_analysis` `ClaimDocument.claim_id==claim.id`; `document_forensics` `OCRDocument.claim_id`. **PG `integer=text` on `Claim.id==claim_reference`.** `claim_reference` matching `claim_id` string + int. **claim-less docs `claim_id=NULL`.** `document_forensics` `a.claim_id==b.claim_id`. `correct_ocr_field` only modifies `extracted_fields`, **NOT `extracted_national_ids`/`extracted_dates`/`extracted_amounts`**; original preserved in `OCRCorrection`. 

**5. Available to authorised investigators?** `/ocr/documents`,`/ocr/documents/{id}`,`correct`,`verify`,`/overview`,`/sample-claim-documents`,`/forensics/*`,`/evidence/*`,chatbot `_ocr_base_for_user`. `_claims_visible_to_user` (CLAIMS_OFFICER own/unassigned; COMPLIANCE flagged+investigation; FRAUD_INVESTIGATOR investigation; **no org filter→ADDED**; management/admin not restricted). `_serialize_document`. `raw_text_snippet` 300. `extracted_national_ids` returned. **`require_roles` on upload only.** 

**6. Protected from unauthorised access?** **PARTIAL.** No document download; DOCUMENTS_DIR not mounted; no `DOCUMENT_DOWNLOADED` emission. But: claim-less docs accessible to any authenticated user; `get_ocr_document` `claim_id is None` no check; **evidence no org/role + `file_path` read;** `document_forensics` no org; `forensics` no org/role; national-ID exposure §11. **Org check added** (§9/Task F). 

**OCR → incorrect claimant info silently?** **RISK.** PDF placeholder→empty; hardcoded confidence; `_dates_match` true-on-unparseable; `_extract_*` regex best-effort; `unsupported_format` still `completed`; `processing_status=failed` but upload returns 200; `flags` not blocking; `UNVERIFIED_NATIONAL_IDENTITY` from empty national ID; `_run_ai_claim_analysis` OCR `res` + `date_mismatch` etc → fraud **advisory** only. **No silent approval; no auto-reject on low OCR; `POOR_DOCUMENT_LEGIBILITY` weight 0.0; human verification required.** **OCR errors could yield `failed` + no extraction; not invented claimant data; but operator may not notice `failed`.** 

**Human verification / no auto-approve/reject:** `is_manually_verified`, `OCRCorrection`, `OCR_DOCUMENT_VERIFIED`, `has_date_mismatch`, `missing_fields`, `flags`, disclaimers; AI advisory `flagged` only `submitted`/`in_review`, not human-finalised; `confirmed_fraud`/`cleared` human. **OCR confidence does NOT reject.** 

**Audit events:** `OCR_DOCUMENT_UPLOADED`, `OCR_FIELD_CORRECTED`, `OCR_DOCUMENT_VERIFIED`, `CLAIM_SUBMITTED`, `CLAIM_RISK_ALERT_*`, `INVESTIGATION_*`, `CLAIM_STATUS_UPDATED`, `EVIDENCE_*`, `CHATBOT_*`. `log_audit_trail`. **`processing_error` string in `flags`.** `OCR_FIELD_CORRECTED` logs `original`/`corrected` (could include national ID) §11. `raw_text` not in audit. `document_hash`. 

---

## 10. Document upload and storage security findings

**Upload endpoints:** `POST /ocr/upload` (`require_roles` 5 roles +admin; `MAX_FILE_SIZE_MB`; `ALLOWED_MIME_TYPES`∪exts; claim officer scoping); `POST /claims/submit` (`documents`, `get_current_active_user`; **no checks**); `POST /claims_extended/submit...` (**unmounted**; `save_uploaded_file` `base_dir=data/documents` hardcoded, no checks); `POST /evidence/` (`file_path`, `document_id`, no org/role); knowledge uploads (`pypdf`/`docx`, KB, not claim docs); `scripts/ingest_manuals`. **No `PATCH` upload.** 

**Download endpoints:** **NONE.** No `FileResponse`/`StreamingResponse` for documents; DOCUMENTS_DIR not `StaticFiles`-mounted; `/static`→`backend/app/static`. `SENSITIVE_ACTIONS` `DOCUMENT_DOWNLOADED` never emitted. Only `/sample-claim-documents` returns **extracted** sample metadata (genuine public forms). `/evidence` returns stored path + hash. 

**Storage:** `settings.DOCUMENTS_DIR` (`data/documents`, env); `os.makedirs(exist_ok=True)`; `open(...,'wb')`; **no chmod/0700; no restrictive ACL; no encryption at rest; no per-org subdir; no temp-dir + atomic rename; no `NamedTemporaryFile`+`secure_filename`.** `unique_filename=f"{prefix}{uuid}{safe_name}"`. On-disk `data/documents` **tracked in Git**; `.gitignore` only `data/documents/OCR_*.txt`. **`data/frauddb.sqlite` tracked.** `backups` not ignored. **`DOCUMENTS_DIR` repo-local default.** No `.dockerignore`. 

**Checklist:**
- **Filename sanitisation:** `os.path.basename`, space→`_`, `or doc.bin`, reject `.`/`..` (ocr) / `or doc.bin` (claims), UUID + `claim_id_` prefix; **PREFIX + `os.path.basename` → path traversal safe;** `ClaimDocument.filename` stores **ORIGINAL** name (returned in API; not used to read disk); `OCRDocument.filename` stores sanitized. **Gaps:** Windows reserved names / null byte / unicode on edge OS; `claims.save_uploaded_file` does NOT sanitize `claim_id` into the filename prefix (`f"{claim_id}_..."`); no `secure_filename`; `os.path.join` with sanitized base safe. `Implemented and tested` (`test_save_uploaded_file_*`, `test_ocr_upload_filename_*`). 
- **Path traversal prevention:** basename + prefix + `os.path.abspath` not re-checked + not `os.path.realpath`-confined. **Stored `file_path` user-controlled in `EvidenceRecord.file_path` → `compute_sha256`/`analyze_*` READS ARBITRARY FILES.** `document_forensics` reads `d.file_path`. `compute_sha256_of`. **No `realpath` confinement to `DOCUMENTS_DIR`.** `Identified but not implemented`. 
- **File extension validation:** `/ocr/upload` `ALLOWED_MIME_TYPES`∪`{.pdf,.png,.jpg,.jpeg,.tiff,.webp,.txt}` **`or`**; `/claims/submit` **none**; `claims_extended` none. **`.exe` renamed `.pdf` passes.** `test_ocr_upload_invalid_type_rejected` only tests `.exe`+bad MIME. `Implemented` partial. 
- **MIME-type validation:** `/ocr/upload` client `content_type`∪ext; `mime_type=content_type or octet-stream`; **no `python-magic`/file signature; no `mimetypes` cross-check.** `ClaimDocument.mime_type`. `Identified`. 
- **File-size limits:** `MAX_DOCUMENT_SIZE_MB=20`; `/ocr/upload` checks `len(file_bytes)` AFTER `await file.read()` (**whole file in memory; no streaming; no `Content-Length` pre-check; 413; nothing persisted**); **`/claims/submit` NO limit; `upload.file.read()` unbounded; `claims_extended` no limit.** `Implemented and tested` `/ocr/upload`; `Identified` `/claims/submit`. 
- **Content validation:** **none** (no magic-byte; no re-parse; no image verification; no `PIL.Image.verify`; no `pypdf` validity; `process_document` failure→`failed` not 4xx; **OCR error swallowed**). `document_forensics` `Image.open` try/except. `Identified`. 
- **Storage directory permissions:** no app-set perms; OS-dependent; repo `data/documents`. `Requires infrastructure access`. 
- **Duplicate file handling:** SHA-256 `document_hash_sha256`; `find_duplicate_document_groups`; `DUPLICATE_DOCUMENT_HASH` (+35); `detect_reused_documents`; `document_hash in known_hashes`. **BUT `known_hashes` BUG:** callers pass **`ClaimDocument.file_path`** (not `document_hash_sha256`) and **`ClaimDocument.claim_id != claim.id`** (not same-claim; **not OCRDocument at all**) → `sha256 in known_document_hashes` never true → **`duplicate_document_hash` flag + `DUPLICATE_DOCUMENT_HASH` NEVER fire from `/ocr/upload` or `_run_ai_claim_analysis`.** `_run_ai_claim_analysis` `known_hashes=[doc.file_path ... ClaimDocument.claim_id != claim.id]`. `_serialize_document` `document_hash`. `EvidenceRecord` SHA-256. `document_forensics` duplicate grouping **works separately.** **Upload doesn't reject duplicates; only flags.** `Identified but not implemented`. 
- **Document ownership:** `OCRDocument.uploaded_by_id`, `ClaimDocument.claim_id`, `OCRDocument.claim_id`, `Claim.assigned_officer_id`, `_claims_visible_to_user`, `assert_claim_access`, `organisation_id`. **`_claims_visible_to_user` + org check** `Implemented and tested`. `EvidenceRecord.collected_by_id` + no org check. 
- **Organisation-level access control:** `assert_claim_access` org; `_claims_visible_to_user` **org filter ADDED**; ORM tenant `with_loader_criteria` for `OCRDocument`/`ClaimDocument`; **`TENANT_ISOLATION_ENABLED=false`.** **Evidence + `document_forensics` + `forensics` NOT org-checked in app.** claim-less OCR docs. 
- **Download authorisation:** no download endpoint; OCR read checks; evidence **no org/role**; `/forensics` **no org/role**. 
- **Sensitive document exposure:** no file serving; but national-ID + raw_text + absolute `file_path` in metadata; `raw_text_snippet`. §11. 
- **Temporary file cleanup:** no `tempfile`; writes directly to `DOCUMENTS_DIR`; **on OCR exception file REMAINS on disk + `failed` record; no cleanup; no orphan-file GC.** `restore`/`backup` cleanup. `restore_db` sqlite `source.backup(target)`. `scratch` removed. **`/ocr/upload` writes file BEFORE OCR; failure leaves file.** `Identified`. 
- **File hash verification:** `_compute_file_hash` SHA-256; `document_hash_sha256`; `EvidenceRecord.sha256_hash` + `verify_evidence_integrity`; `document_forensics.compute_sha256_of` + `integrity_hash_verified`; `scripts.verify_backup`. **OCR `document_hash_sha256` recorded but NOT re-verified on read.** `compute_sha256` reads `evidence.file_path`. 
- **Malware scanning:** **NOT implemented.** No ClamAV/`clamd`/`libmagic`/sandboxing/detonation; no extension re-validation; no "no execution" (not served, `open(...,'wb')`, OCR reads; `.txt/.json/.log` read as text; `Image.open`; `pypdf`; `subprocess pdftotext` on file!). `subprocess.run([pdftotext,...file_path])` list-form (no shell) but **reads attacker PDF; no timeout on pdftotext args besides `timeout=60`.** **`pdftotext` not in Docker.** **OUTSTANDING SECURITY REQUIREMENT.** `Requires infrastructure access`. 
- **Uploaded files execute as application code / served unsafely?** **Not served; not executed; `.txt/.json/.log` read; `Image.open`; `pypdf`; `subprocess pdftotext`; no `exec`/`eval`/`import` of uploads; no `StaticFiles` on DOCUMENTS_DIR; `.json` uploads `.json`... `.json` not in `/ocr/upload` allowed exts; `unsupported_format`.** But `.txt` uploaded read as full text + stored raw. **Polyglot/pdftotext risk.** **Stored-XSS not applicable (no serving).** `Verified`. 

**My additions (Task F):** `_claims_visible_to_user` org filter; `get_ocr_document` org check. `Implemented and tested`. **Not fixed (documented):** content sniffing, `/claims/submit` size+type, `known_hashes`, evidence arbitrary `file_path` read, no malware, no perms, no `realpath`, claim-less docs, absolute `file_path` in metadata. 

---

## 11. National-ID protection findings (PHASE 7A follow-up)

**PHASE 7A finding re-investigated.** 

**Where national IDs are stored:** `customers.national_id` (nullable); `claims.beneficiary_nin`; `claim_beneficiary_changes.beneficiary_nin`; `fraud_network_nodes.national_id` + `entity_key` (`BENEF-{nin}`); `ocr_documents.extracted_national_ids` (JSON) + `extracted_fields.national_ids` + `raw_text` (full, contains IDs); `ocr_corrections.original_value/corrected_value`; `evidence`/`document_forensics`; `chat_messages.content`. **Operational DB read-only inspection:** `ocr_documents.extracted_national_ids` non-empty for many; `customers.national_id` real-format for 9, NULL for 73; **`organisations` empty.** 

**Stored unnecessarily?** `national_id` core claimant identity (KYC); OCR extraction stores **every** ID found in any document; `fraud_network_nodes` materializes NIN; `raw_text` full. **No encryption at rest; no retention policy; no masking.** `Requires business approval`. 

**Returned to unauthorised roles?** **Mostly minimised in `claims.py`, but NOT universally.** 
- `claims.py` `list_claims`/`get_claim_details`: `national_id` **`_can_view_sensitive_claimant` (`CLAIM_SENSITIVE_ROLES` = system_admin, claims_officer, claims_manager, fraud_investigator, compliance_officer)**; `""`/`None` otherwise; **not in `customer_id`... `customer_id` still returned to all in claims list?** `list_claims` `customer_id` ... management `""/limited` per PHASE 7A but `get_claim_details` returns `customer_id`. `Implemented and tested`. 
- **`lookup.py GET /customers`: `national_id` returned to ANY authenticated role; searchable `national_id.ilike`. `Identified`.** 
- **`forensics.py GET /forensics/claims/{id}`: `customer.national_id`, no role/org. `Identified`.** 
- `fraud_network.py`: `national_id`. `historical_behavior.py` `national_id`. `document_forensics`. `chatbot` `National ID: {cust.national_id}` + `customer.national_id.ilike`. `mock_services`. `Identified`. 
- `OCRDocument.extracted_national_ids` returned to `_claims_visible_to_user`-filtered users + management/admin; upload response. `Identified`. 

**Included in dashboard responses?** `/dashboard/*`, `/departmental-dashboards/*`, `/management-reports`, `/compliance-reports`, `/security`, `/model-performance`, `/predictive`, `/forensics/high-risk-queue`... **no `national_id` in dashboard summaries** (PHASE 7A verified; my `test_national_id_not_in_dashboard_responses`). **But `/forensics/document-analysis`,`/forensics/document/{id}/report` include `national_id`.** 

**Exposed through OCR metadata?** `_serialize_document` `extracted_national_ids`, `extracted_fields`, `raw_text_snippet`; `raw_text` stored full; `forensic_findings`; `compare_documents_fields` `national_ids`. `Identified`. 

**Logged in plaintext / audit events?** `AuditLog.detail` JSON; app logger; `print`. `FNOL_REGISTERED` removed claimant PII; `CLAIM_SUBMITTED` no national ID. **BUT `OCR_FIELD_CORRECTED` logs `original`+`corrected` (could be `national_ids`) + `OCRCorrection`; `document_forensics`; `chatbot` `message_preview` + `ChatMessage`; `CHATBOT_LLM` forwards `samples`; `EVIDENCE_REGISTERED` `file_path`.** `fraud_engine` doesn't emit national ID in indicators; `UNVERIFIED_NATIONAL_IDENTITY` no value. **No explicit log-scrubbing.** `LOGIN_FAILED` `target=User:username`. `Identified`. 

**Retained longer than required?** No retention/deletion; `OCRDocument`/`raw_text`/`OCRCorrection`/`national_id`/`chat_messages`/`audit_logs` persistent; `audit_logs` append-only. **Do not invent retention. `Requires business approval`.** 

**Empty national-ID fields:** `national_id` nullable; `None`+`""`; `_can_view...` `None`; `national_id=''` vs null; **`national_id=None`/empty + `not cust_nat_id or len<5` → `UNVERIFIED_NATIONAL_IDENTITY` +12.** `inference` never injects fake. `national_id` not required. `zim_config.validate_national_id_format` empty→invalid. Operational 73/82 NULL. `test_rule_unverified_national_id`. **A claimant with no national ID is scored higher (advisory) but not rejected.** `Verified`. 

**Safe corrections (clearly supported by existing `CLAIM_SENSITIVE_ROLES`):** claims gating (existing); my OCR org isolation. **Not inventing policy. NOT adding encryption/retention/redaction across the board without approval.** 

**Role-versus-data-access matrix — sensitive claimant information** (proposed for approval; current code in parentheses):

| Data | system_admin | claims_officer | claims_manager | fraud_investigator | compliance_officer | management | chief_risk_officer | public/enquiries |
|---|---|---|---|---|---|---|---|---|
| claim id/ref/type/status | ✓ | ✓ | ✓ | ✓ | ✓ | org | org | ✗ |
| claim amount | ✓ | ✓ | ✓ | ✓ | ✓ | org (currently not separated) | org | ✗ |
| policy number/type | ✓ | ✓ | ✓ | ✓ | ✓ | org | org | ✗ |
| customer id | ✓ | ✓ | ✓ | ✓ | ✓ | limited | limited | ✗ |
| customer name | ✓ | ✓ | ✓ | ✓ | ✓ | org | org | ✗ |
| **national_id** | ✓* | ✓ | ✓ | ✓ | ✓ | **not granted (code ""); but leaks via other endpoints** | **not granted; but leaks via other endpoints** | ✗ |
| date_of_birth | ✓ | ✓ | ✓ | ✓ | ✓ | (null) | (null) | ✗ |
| **beneficiary_nin** | ✓ | ✓ | ✓ | ✓ | ✓ (read) | currently org | currently org | ✗ |
| contact (phone/email) | ✓ | ✓ | ✓ | ✓ | ✓ | ? | ? | ✗ |
| **OCR raw_text / extracted_national_ids / extracted_fields** | ✓ | ✓ | ✓ | ✓ | ✓ (subset) | currently ✓ (not role-gated) | currently ✓ | ✗ |
| **document content / file** | ✓ | ✓ | ✓ | ✓ | read | read | read | ✗ |
| investigation notes/outcomes | ✓ | ✓(org) | ✓ | ✓(assigned+org) | read | limited | limited | ✗ |
| AI risk/score/indicators | ✓ | ✓ | ✓ | ✓ | ✓ | org | org | ✗ |
| audit logs / evidence | ✓ | org | ✓ | ✓ | ✓ | ✓(security) | ✓(security) | ✗ |
| `mfa_secret`/`hashed_password`/`password_reset_token_hash` | never returned | never | never | never | never | never | never | never |

\* `system_admin` always full access (`require_roles`, `assert_claim_access`, `_can_view_sensitive_claimant`). **national_id gating today only in `claims.py`; other endpoints leak.** **`CLAIM_SENSITIVE_ROLES` excludes `management`/`chief_risk_officer`.** **Policy decisions required (§15):** finalize field-level matrix; whether to gate `lookup`/`forensics`/`fraud_network`/`historical`/`chatbot`/OCR `extracted_national_ids`; beneficiary NIN; encryption; retention; redaction in logs/audit; `system_admin` scope; `raw_text` access. 

**PHASE 7A finding status:** national_id `claims.py` gating `Implemented and tested`; OCR `extracted_national_ids` + `lookup` + `forensics` + `fraud_network` + `chatbot` + `document_forensics` + audit `Identified but not implemented`; empty national IDs `Verified`; retention/encryption `Requires business approval`. 

---

## 12. Tenant isolation readiness

`TENANT_ISOLATION_ENABLED=false` (unchanged). **Not enabled. No NULL-org auto-assignment; no invented orgs.** 

**Mechanism:** `organisations`; `organisation_id` nullable; `tenant.py` `do_orm_execute` `with_loader_criteria(organisation_id==current, include_aliases, propagate_to_loaders)` on `tenant_models()` (**not** `Organisation`/`Enquiry`; **includes `User`,`AuditLog`,`OCRDocument`,`ClaimDocument`,`FraudNetworkNode`,`Knowledge*`,`FirstNoticeOfLoss`,...**); `organisation_id==-1` fail-closed; `PUBLIC_ACCESS` for auth/registration/reset + public + `/static`,`/docs`,`/redoc`,`/openapi.json`; INSERT stamping; `bound_tenant`. `main.tenant_context_middleware`. `get_current_user` org-match + `organisation_id` int + user match + `organisation_id is None` reject + active. `require_roles` admin bypass + `assert_claim_access` admin early-return + `list_claims` admin org-skip. `bootstrap_tenant`. 

**NULL organisation IDs (read-only inspection of operational DB):** **`organisations` 0 rows.** ALL tenant tables **100% `organisation_id IS NULL`.** claims 429/429; customers 82; policies 82; investigations 290; ocr_documents 143; claim_documents 7; audit_logs 3404; users 10; notifications 306; fraud_assessments 302; predictive_alerts 4279; model_retraining_requests 16; compliance_reports 47; management_reports 359; claim_notes 41; investigation_notes 41; ocr_corrections 41; chat_messages 74; knowledge_documents 8; knowledge_chunks 11; model_performance 2; users. **NOT auto-assigned.** 

**Would enabling break?** **YES.** `organisations` empty → no org → `organisation_id==X` matches nothing + `organisation_id==-1`. **Login `organisation_id is None` → 403.** **`get_current_user` `claimed_org` int + user.org match.** **All NULL-org rows excluded** (`organisation_id IS NULL != current`) → **claims/policies/customers/investigations/OCR/documents/assessments/audit/notifications/KB invisible.** `_resolve_investigator` `organisation_id==claim_org`. **`Enquiry`/`Organisation` not scoped. `_PUBLIC_TENANT_PATHS`. `PUBLIC_ACCESS`.** Seeds don't set org + `bootstrap_tenant`. **Background jobs** `bound_tenant` + org must match stored org; `claims.py` passes `current_user.organisation_id`; **operational NULL org + `bound_tenant(None)`→`-1`.** **Dashboard stats** tenant-filtered. **Admin** still ORM-scoped + no audited cross-org. 

**Cross-organisation blocked?** App `assert_claim_access` org + `_claims_visible_to_user` (org filter now) + `get_ocr_document` org + ORM; **BUT evidence/forensics/fraud_network/historical/document_forensics NOT app-org-checked → cross-org readable when tenant disabled**; claims_extended `PolicyService...` mock; `system_admin` cross-org. **My OCR org check adds defense; relies on `organisation_id` being set.** 

**Readiness assessment: NOT READY.** Blockers: empty `organisations`; all `organisation_id` NULL; no backfill plan; no audited admin cross-org; no PG verification; no full cross-org test on PG; **my OCR org check only helps when orgs set.** `Requires business approval` + `Requires infrastructure access`. **`TENANT_ISOLATION_ENABLED` not changed.** 

---

## 13. Backup and recovery assessment

**Existing mechanisms:** `scripts/backup_db.py`, `scripts/verify_backup.py`, `scripts/restore_db.py`. `BACKUP_VERIFICATION_CONFIGURED`/`BACKUP_LAST_VERIFIED_AT`. `/security/overview` `backup`. `MIGRATIONS.md`. `ml` backups separate (not DB). **No scheduler/cron/systemd/task; no automated retention; no `run_dev`/compose backup service.** 

**Automated? NO.** 

**Consistent?** SQLite **online backup API** (`source.backup(target)`) consistent snapshot; `PRAGMA integrity_check`; PG `pg_dump` atomic snapshot (`pg_dump` consistent); then SHA-256 + manifest. **PG `--dbname url` + no `--no-owner`/`--single-transaction`.** 

**SQLite safe?** `sqlite3.connect(source).backup(target)`; not writing to source; target new; `PRAGMA integrity_check`. **Minor: `sqlite3.connect(destination).execute(...)` not closed.** Restore `source.backup(target)` **overwrites target**; verify-before; production guard. 

**PostgreSQL supported?** code `pg_dump`/`pg_restore`. **NOT TESTED. `pg_dump`/`pg_restore` not present. `postgresql+psycopg://` SQLAlchemy scheme likely passed to `pg_dump --dbname` which expects `postgresql://`/keywords → would fail; `PGPASSWORD` not set (relies on URL creds in argv!); `pg_restore --clean --if-exists` destructive; `+psycopg`.** `Requires infrastructure access`. 

**Backup files contain sensitive info? YES.** Full DB incl national IDs, `hashed_password`, `mfa_secret`, audit, documents references; manifest; not encrypted; `sha256` manifest not signed. **Backup location NOT excluded from Git** (`backups/` not in `.gitignore`; default `ROOT/backups`; `data/frauddb.sqlite`+`data/documents` tracked). 

**Restoration tested?** **SQLite isolated tested** (`tests/test_enterprise_operations.py::test_backup_integrity_and_restore_roundtrip`, `test_restore_refuses_production_without_confirmation`, my `test_backup_integrity_isolated_sqlite`, `test_backup_checksum_tamper_detected`; scratch). **`PRAGMA integrity_check`. checksum.** **Not against operational DB. PG NOT tested. Not a full DR rehearsal.** `restore_db` production guard. 

**Recovery documented?** README + MIGRATIONS + script docstrings + `--confirm-production`. **No dedicated DR runbook; no RPO/RTO; no backup-location/encryption/key-mgmt; no restore-validation checklist; no `alembic` interaction.** 

**Proposed backup & recovery procedure** (documentation; nothing executed; no production changes):
1. **Backup creation:** quiesce optional; `python scripts/backup_db.py <output_dir>`; SQLite online API; PG `pg_dump --format=custom`; use a `DATABASE_URL` pointing at intended DB; **SQLAlchemy `+psycopg`→ strip to `postgresql://` for `pg_dump`; use `PGPASSWORD`/`~/.pgpass` not argv; least-privilege read role.** Store `*.sqlite`/`*.dump` + `*.json` manifest; retain `N`. 
2. **Backup verification:** `python scripts/verify_backup.py <file>`; SHA-256 vs manifest; `PRAGMA integrity_check`; `pg_restore --list`; **re-read; `BACKUP_LAST_VERIFIED_AT` set ONLY on real verification.** 
3. **Secure storage:** encrypted-at-rest off-site; access-controlled; **NOT in repo; add `backups/`,`*.dump`,`*.sqlite`,`*.json`(manifest? separate) to `.gitignore`;** key management; immutable/append; audit access. 
4. **Restoration:** restore to a **disposable** DB first; never overwrite operational without `--confirm-production` + fresh backup + maintenance window + approval; `pg_restore --clean --if-exists` **destructive**; SQLite restore overwrites target file (rename target first); verify checksum before; **`pg_restore --single-transaction`.** 
5. **Data integrity checks:** `PRAGMA integrity_check` + `PRAGMA foreign_key_check`; `SELECT count(*)` key tables; `alembic_version`; `PRAGMA table_info`; `NULL organisation_id` scan; `foreign_key_check`; national-ID counts; `integrity_ok`. 
6. **Recovery validation:** point app at restored DB; `init_db` no-op; `/health`+`/security/overview` `SELECT 1`; login; read claims/OCR; run read-only smoke; **do NOT auto-`init_db`/migrate;** record RPO/RTO; **DR rehearsal on disposable copy.** 

**No DR readiness claimed. `Requires infrastructure access` + `Requires business approval`.**

---

## 14. Docker and infrastructure assessment

**Inspected:** `docker-compose.yml`, `Dockerfile`, `.gitignore`, `.env.example`, `MIGRATIONS.md`, `run_dev.ps1`, `scripts/init_environment.ps1`, `.github/workflows/ci.yml`, `frontend/package.json`, `backend/requirements.txt`, `app/main.py`. **No `.dockerignore`.** No `backend/Dockerfile`, no `frontend/Dockerfile`. No `compose.yaml`. No `docker-compose.override`. 

**Findings (`Verified` unless noted; no infra changed; no deploy):**
- **`Dockerfile` python:3.11-slim** (app also runs 3.13; CI 3.13); `WORKDIR /app`; `apt-get build-essential libpq-dev` (psycopg2 comment but **psycopg2 not in requirements**; `psycopg[binary]`); `pip install -r`; `COPY backend/`; `EXPOSE 8010`; `CMD uvicorn backend.app.main:app --host 0.0.0.0 --port 8010`. 
- **Not production-hardened in image:** no `USER` (**root**); no `.dockerignore`; no secrets exclusion; `COPY backend/` copies `__pycache__`, any `backend/ml/models/fraud_classifier.joblib`, any local files; **`MODEL_DIR` `ml/models` unused; `ml/` NOT copied;** supervised uses `__file__`→`backend/app/ml/models/...` (copied) OK; **`DOCUMENTS_DIR` `data/documents` NOT in image / not a volume in compose; `data/frauddb.sqlite` not in image; `PYTHONDONTWRITEBYTECODE`/`PYTHONUNBUFFERED` unset; no `HEALTHCHECK`; no `restart`; no `.env` exclusion; no `COPY --chown`.** **Tesseract binary NOT installed** + `pytesseract` not in requirements → `ocr_engine_missing`. **`pdftotext` not installed.** **`MODEL_VERSION`/`SUPERVISED_MODEL_ENABLED`.** 
- **`docker-compose.yml` version 3.8;** `db` postgres:15-alpine; `POSTGRES_USER=postgres`, **`POSTGRES_PASSWORD=postgres` hardcoded**, `POSTGRES_DB=frauddb`; **ports `5433:5432` DB exposed on host**; volume `fide_db_data:/var/lib/postgresql/data`; `api` build ., `POSTGRES_*` default `postgres`, **`JWT_SECRET_KEY` default `local-development-only-change-me`**, `ENVIRONMENT` default `development`, `DEMO_MODE=false`, `ALLOW_PUBLIC_REGISTRATION=false`, `MFA_REQUIRED=false`, `TENANT_ISOLATION_ENABLED=false`, `CORS_ORIGINS` default `http://localhost:5174`, `PORT=8010`, api port `8010`; **`depends_on: db` (not `service_healthy`); no `healthcheck` db/api; no `restart`.** `POSTGRES_PORT` not passed to app (`POSTGRES_HOST=db`, port default 5432; DB listens 5432 internally, host 5433). 
- **DB port exposure:** app→db internal; **`5433:5432` host exposure** in compose. **`HOST=0.0.0.0`.** **`/docs`,`/redoc`,`/openapi.json` public.** 
- **Persistent volumes:** `fide_db_data`. **No volume for `DOCUMENTS_DIR`, no volume for backups, no volume for `ml/models`, no volume for SQLite `data`.** **No `.env`.** 
- **Health checks:** `/health` **static `healthy` (no DB check); not readiness;** `/security/overview` `SELECT 1` + `db_health`; **`/`/`/dashboard`;** **no Docker `HEALTHCHECK`; compose `depends_on` not health-conditioned.** 
- **Secrets:** app no committed secrets; `.env` ignored; prod guards `enforce_production_security`; **but `POSTGRES_PASSWORD=postgres` + `JWT_SECRET_KEY` insecure defaults in `config.py`/`.env.example`/compose;** `CHATBOT_LLM_API_KEY`, `SMTP_*`, `POLICY_SYSTEM_TOKEN`, `AZURE_DOCUMENT_INTELLIGENCE_KEY`, `PASSWORD_RESET...`; **`mfa_secret` plaintext in DB;** seed prints creds; `pg_dump` argv. **No `.dockerignore`.** 
- **JWT development defaults in production:** `ENVIRONMENT=production` → `enforce_production_security` + config-time check raises if `JWT_SECRET_KEY==default` or empty + len<32 + `*` + localhost CORS + SQLite + `DEMO_MODE` + `ALLOW_PUBLIC_REGISTRATION`. **But compose `ENVIRONMENT` default `development`.** **HS256.** 
- **Debug:** no `DEBUG`; FastAPI `debug` not set; production `_migrate_schema` raise; `echo=False`; `/docs`. 
- **CORS:** `CORSMiddleware allow_origins=CORS_ORIGINS allow_credentials=True allow_methods=* allow_headers=*`. **Dev default `["localhost:5174",...,"*"]`.** **Starlette echoes any origin when `allow_all_origins && allow_credentials`.** **Production strips `*`.** `_PUBLIC_TENANT_PATHS`. `.env.example` explicit. 
- **Application startup commands:** `uvicorn`; `lifespan` `enforce_production_security` + `init_db` + KB seed; **`init_db` auto `create_all`+`_migrate_schema`.** `run_dev.ps1`. `scripts/init_environment.ps1`. `scripts/bootstrap_tenant`. `scripts/backup_db`. 
- **Container privileges:** root; no read-only FS; no caps drop. 
- **CI:** GitHub Actions; backend pytest ephemeral SQLite + `ci-only-secret` + `ALLOW_PUBLIC_REGISTRATION=true`; **no PG service;** frontend vitest+build+typography; `permissions: contents: read`. 
- **No `.dockerignore`.** 

**Recommendations (not applied; need approval/infra):** add `.dockerignore`; non-root `USER`; `HEALTHCHECK` + compose `condition: service_healthy` + `restart`; **don't expose DB port**; secrets via env/secret manager + rotate; `JWT_SECRET_KEY` strong + not in compose; `ENVIRONMENT=production` guards; `POSTGRES_PASSWORD` not `postgres`; `MODEL_DIR`/copy `ml/`; volumes for documents/backups/models/SQLite; install Tesseract + `pytesseract` + `pdftotext`; `PYTHONUNBUFFERED`; read-only FS; no `/docs` in prod; restricted CORS; PG CI; **`/health` readiness.** 

**Verified Docker? NOT run.** No `docker` inspection of a running container; no deploy. `Identified`. `Requires infrastructure access`. 

---

## 15. Business approvals required

(Consolidated; nothing invented.)

1. **Tenant isolation enablement** + `organisations` + `organisation_id` population policy + **NULL-org backfill** (not done) + single-tenant legacy policy + **audited `system_admin` cross-org** + `DEFAULT_ORGANISATION_ID` + PG verification. `TENANT_ISOLATION_ENABLED` stays `false`. 
2. **Production database:** PostgreSQL vs SQLite; `DATABASE_URL`; `POSTGRES_*`; **`organisation` data cleanup + FK satisfaction before PG;** `roleenum`; `DateTime`/tz; `Decimal`/`Numeric` for financial; no SQLite prod. 
3. **Migration source of truth:** stop `_migrate_schema`; `alembic stamp`; explicit revisions; `downgrade` policy; `DATABASE_URL` alignment; backup-then-migrate; not auto-migration. 
4. **`Policy.coverage_amount`:** add column + migration + authoritative coverage source; **claim-coverage rules.** 
5. **National-ID / sensitive claimant policy:** final field-level matrix (§11); `CLAIM_SENSITIVE_ROLES`; gate `lookup`/`forensics`/`fraud_network`/`historical`/`chatbot`/OCR; beneficiary NIN; `raw_text`; **encryption at rest**; **retention/deletion**; **redaction in logs/audit**; **OCR `extracted_national_ids` minimisation**; `mfa_secret`; `system_admin`. 
6. **OCR productionisation:** real PDF extraction; Tesseract/Azure provisioning; measured confidence policy; **malware scanning**; content validation; **duplicate handling**; `pdftotext`; no silent `failed`. 
7. **Document security:** download/access model; **`EvidenceRecord.file_path`** policy; `DOCUMENT_DOWNLOADED` audit; `DOCUMENTS_DIR` perms; no-serve; temp cleanup; quarantine. 
8. **Financial accuracy:** `Decimal`, `ge=0`, no NaN/Inf, currency; `CLAIM_STATUSES` FSM; `confirmed_fraud`/`rejected`/`cleared`. 
9. **Backup/DR:** scheduling; encryption; secure storage; retention; `pg_dump` scheme/`PGPASSWORD`; `--single-transaction`; **restore procedure approval**; `BACKUP_*`. 
10. **Infrastructure/secrets:** production env; secret manager + rotation; `JWT_SECRET_KEY`; DB creds; `POSTGRES_*`; `CHATBOT_LLM_API_KEY` + **whether claimant data may be sent to external LLM**; `SMTP_*`; `AZURE_*`; `POLICY_SYSTEM_TOKEN`. 
11. **CORS / registration / MFA / `claims_extended` mounting / `/docs` in prod / public enquiries.** 
12. **Seed/demo:** remove well-known demo creds + printing; synthetic PII; `investigator_id=1`; no `coverage_amount`. 
13. **`_migrate_schema` in production** + `init_db` on startup. 

---

## 16. Infrastructure requirements

- **PostgreSQL 15+** (compose uses 15-alpine); driver `psycopg` (v3; `psycopg2-binary` also listed); **`DATABASE_URL` `postgresql+psycopg://...`; separate `postgresql://` for `pg_dump`; `PGPASSWORD`/`.pgpass`; TLS; least-privilege role; no SQLite prod; `organisations`+`organisation_id` populated;** `pg_dump`/`pg_restore`. 
- **Persistent volumes:** DB data; `DOCUMENTS_DIR`; backups; `ml/models`; SQLite `data` (if used, not prod). 
- **Object storage** not added. **Malware scanner.** **Tesseract** binary + `pytesseract`; `pdftotext`; OCR.**Azure** optional. 
- **Secret manager; `JWT_SECRET_KEY`; reverse proxy; TLS; `CORS_ORIGINS`;** CI. 
- **Backup storage** encrypted + off-site + access-controlled. **DR.** 
- **Requires infrastructure access** to verify any of the above on real staging/production. 

---

## 17. Unresolved technical risks

**Database:** `backend/app/database.py` absent; `backend/alembic` absent; `_migrate_schema` outside Alembic + raw `ALTER TABLE` + no FK + non-prod swallow; `init_db` auto on startup; **single Alembic baseline + destructive `drop_all` downgrade + `create_all` upgrade + no `alembic check` + no `alembic_version` + `_url()` PG-default vs app SQLite-fallback;** operational SQLite + tracked + no `alembic_version`. 
**SQLite:** **FK not enforced;** `LIKE`; enum; `DATETIME`; `JSON` TEXT; `Float`; `_migrate_schema`. 
**PostgreSQL:** **UNVERIFIED;** `integer=text` spots (§5); `roleenum` name-vs-value; `timestamp without time zone` + tz-aware + `func.date`; `JSON` not `JSONB`; no concurrency; `_migrate_schema`; **PG backup broken for `+psycopg`.** 
**Transactions:** `log_audit_trail` `db.commit()`; no atomicity; `_run_ai_claim_analysis` partial; `seed` not atomic; no concurrency; no `with_for_update`. 
**`Policy.coverage_amount` absent.** 
**OCR:** PDF placeholder; Azure placeholder; `pytesseract`/Tesseract not in Docker/requirements; hardcoded confidence; `_dates_match` true-on-unparseable; swallowed errors; `unsupported_format`→completed; **`known_hashes` bug;** no malware; no content sniff; raw_text + national IDs; `processing_error`. 
**Upload:** `/claims/submit` no size/type/content; `or` type-check; no realpath; evidence arbitrary `file_path`; no malware; no perms; no temp cleanup; claim-less; absolute `file_path`. 
**National ID:** partial gating; leaks (`lookup`,`forensics`,`fraud_network`,`historical`,`chatbot`,`document_forensics`,OCR); no encryption; no retention; audit `original`/`corrected`; `mfa_secret`; `raw_text`; `beneficiary_nin`; empty+12; external LLM `samples`. 
**Tenant:** `organisations` empty + NULL org; login reject; ORM; admin; claim-less; evidence; not ready. 
**Backup:** not automated; not encrypted; not ignored; PG untested; `+psycopg`; argv creds; `--clean`; no DR; `drop_all`. 
**Infra:** Docker root/no-`.dockerignore`/no-`USER`/no `HEALTHCHECK`/no volumes/no `ml`/`postgres`/`postgres`/`local-development-only-change-me`/DB port/`development`/no-PG-CI; `/health` static; CORS `*`. 
**API:** `lookup /notifications` not recipient-filtered + `mark_notification_read` no ownership; `system_admin` always; `claims_extended` unmounted; `MODEL_DIR`. 

---

## 18. Files modified (PHASE 7B session, on top of preserved pre-existing changes)

- `backend/app/services/db.py` — `get_db` explicit `db.rollback()` on exception (retained); **SQLite `PRAGMA foreign_keys=ON` added then REVERTED (net no change).** 
- `backend/app/api/ocr.py` — `_claims_visible_to_user` organisation filter; `get_ocr_document` organisation-isolation check. 
- `data/seed_db.py` — idempotent seeding (anchor + per-scenario skip; no overwrite). 
- `tests/test_phase7b_database_ocr_infrastructure.py` — **NEW**, 30 focused tests. 
- `tests/conftest.py` — modified in working tree (additive `Organisation` import + seeds organisations `1`/`2` in the ephemeral test DB; **no test weakened or removed**). This modification was **not in my captured initial `git diff` baseline**; it is additive and harmless, my added tests do not depend on it, and my FK-pragma experiment that motivated it was reverted. **Verify provenance against your own pre-phase baseline before accepting; nothing was discarded.** 
- `docs/PHASE_7B_DATABASE_OCR_INFRASTRUCTURE_REPORT.md` — **NEW** (this report). 

**Operational `data/frauddb.sqlite` unchanged** (checksum `425f059b1318e6ab99cc2603a5427b13`). **`backend/app/ml/models/fraud_classifier.joblib` unchanged** (checksum `210a284684b52a3b4560022e0993ffd4`). No production secrets/credentials changed. No records invented. **No commit/push/migration/deploy.** Temporary inspection artifacts removed.

---

## 19. Tests executed and exact results

Environment: project Python 3.13.0 (no separate `.venv` present; system interpreter has all deps incl. SQLAlchemy 2.1.8, pytest 9.0.2, `psycopg` 3.3.8; `psycopg2` not installed); `tests/conftest.py` **ephemeral temp SQLite**; no operational DB. **No migrations executed by me.** 

### Backend
`python -m pytest tests/ -q` → **`349 passed, 2 warnings in ~66s`** (PHASE 7A baseline **319 passed, 1 warning**; +30 new PHASE 7B tests; 2nd warning `HTTP_413_REQUEST_ENTITY_TOO_LARGE deprecated` from my size-limit test; persistent non-failing `StarletteDeprecationWarning` httpx/httpx2). 
- New `tests/test_phase7b_database_ocr_infrastructure.py` → **30 passed**. Covers: clean DB init; `init_db` idempotent; **seed idempotency (subprocess, isolated)**; **FK schema + FK enforcement (isolated SQLite w/ PRAGMA);** transaction rollback + committed-survives; **PG-compatible identifier handling (offline PG-dialect compile; `claim_lookup_filter`);** OCR error handling (`process_document` no-raise; `file_not_found`; `unsupported_format`; `processing_status=failed` + no invented IDs; no auto-approve/reject); **OCR confidence (low→`POOR_DOCUMENT_LEGIBILITY` weight 0.0; not rejected);** national-ID extraction; **filename sanitisation + path traversal;** safe fallback; `/ocr/upload` traversal not written outside; **upload size limit (413 + nothing persisted);** **file type validation (415);** **document organisation access denied + claim-id manipulation;** **national-ID minimisation (`_can_view_sensitive_claimant`; `claims` `customer.national_id`; dashboard);** tenant isolation (disabled; NULL-org; **fail-closed**); **backup integrity + restore on isolated SQLite; checksum tamper;** `get_db` close. 
- **Not executed by me:** `alembic` manually; PostgreSQL; real `pg_dump`/`pg_restore`; production. **Note:** full suite **includes** pre-existing `tests/test_enterprise_operations.py::test_alembic_baseline_migration_on_disposable_database` which runs `alembic upgrade head` on a **disposable temp SQLite** (not operational) and `test_alembic...` `test_backup_integrity_and_restore_roundtrip` etc → **passed.** This is a pre-existing test, not my execution, and **not** production migration. 

### Frontend
`cd frontend && npx vitest run` → **`15 passed` / `4` files** (`Tests 15 passed (15)`, pre-existing jsdom `navigation` stderr non-failing). `npm run build` → **`✓ built in ~12s`, `1487 modules`, Vite 5.4.21**. 
### Typography
`node scripts/verify_typography.mjs` → **`ALL CHECKS PASSED`.** 

### Standalone verification (read-only / isolated temp; not pytest)
- `init_db()` on clean temp SQLite → **29 tables** + FKs/CHECKs; `PRAGMA foreign_keys=0`; **orphan claim insert SUCCEEDS on SQLite**; `PRAGMA foreign_key_check` reports orphans; operational `data/frauddb.sqlite` **`integrity_check=ok`, `foreign_key_check`=0**; operational roles `CLAIMS_*` NAMES; **claims 429/429 NULL org; organisations empty; 73/82 customers NULL national_id; no `alembic_version`;** `md5sum` unchanged. 
- `seed_database()` isolated temp → first run `{6,8,7,7}`; **second run (pre-fix) `IntegrityError UNIQUE claims.claim_id`; post-fix `IDEMPOTENT_OK` `{6,8,7,7}`;** admin `pbkdf2:sha256:100000$...` not plaintext in DB; prints demo creds; `coverage_amount` not persisted; no org. 
- SQL render to `postgresql` dialect: `claims.id='CLM-X'` emitted (PG would `DataError`); `users.role roleenum`; `claims.amount FLOAT`; `TIMESTAMP WITHOUT TIME ZONE`; `JSON`. 
- `log_audit_trail` commits caller-pending session; caller `rollback()` cannot undo (verified). 

---

## 20. Recommended next phase

**Stop. PHASE 7B complete. Do not start PHASE 8. No commit/push/deploy/migration; operational DB + ML artifact + secrets unchanged; tenant isolation not enabled.** 

Before **controlled staging**: resolve §15/§17; **live-verify PostgreSQL in an isolated instance** (schema `create_all`, `_migrate_schema`, `roleenum`, `integer=text`, `timestamp without time zone`, `JSON`, concurrency; fix `claim_lookup_filter` gaps); **Alembic single-source + `stamp` + `check` + `downgrade` removal + no auto-`_migrate_schema`;** **`log_audit_trail` transactional refactor;** **atomic seeding;** **remove SQLite-fallback-in-app vs alembic-target inconsistency;** **FK enforcement + data cleanup (not breaking tests);** **`Policy.coverage_amount`;** **OCR real PDF + measured confidence + content validation + malware + `known_hashes` fix + no swallowed errors;** **national-ID minimisation + `evidence`/`forensics`/`lookup`/`fraud_network`/`chatbot`/`document_forensics` org+role;** **evidence `file_path` confinement + `DOCUMENT_DOWNLOADED`;** **`Decimal` financial + `ge=0`;** **backup scheduling + encryption + `.gitignore` + PG restore rehearsal + `+psycopg`→`postgresql://` + `PGPASSWORD` + `--single-transaction`;** **Docker hardening + `.dockerignore` + non-root + `HEALTHCHECK` + volumes + `/health` readiness + secrets + Tesseract;** **CORS;** **remove tracked DB/docs PII;** then re-run full tests + a **real PostgreSQL** + **DR rehearsal** + **browser E2E**. **All business-policy items in §15 require approval.** 

**Passing tests ≠ production readiness. Verified behaviour ≠ untested infrastructure. PostgreSQL compatibility = UNVERIFIED. SQLite FK = NOT enforced. Backup restoration = SQLite-isolated-tested only. No DR readiness.**
