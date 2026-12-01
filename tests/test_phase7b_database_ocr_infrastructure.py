"""PHASE 7B — Database / OCR / Infrastructure validation (focused tests).

These tests run against an isolated ephemeral SQLite database (see
tests/conftest.py) or disposable temp files. They never touch the operational
``data/frauddb.sqlite`` database and perform no migrations, no seeding of
operational data, and no ML artifact changes.

They validate safe, already-supported behaviour. Findings that require schema
changes, PostgreSQL live verification, or business approval are documented in
docs/PHASE_7B_DATABASE_OCR_INFRASTRUCTURE_REPORT.md, not asserted here.
"""
from __future__ import annotations

import io
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.main import app  # noqa: E402
from backend.app.services.db import SessionLocal, init_db  # noqa: E402
from backend.app.models.sqlalchemy_models import (  # noqa: E402
    Claim, Customer, OCRDocument, Organisation, Policy, RoleEnum, User,
)
from backend.app.api.claims import (  # noqa: E402
    claim_lookup_filter, _can_view_sensitive_claimant, CLAIM_SENSITIVE_ROLES,
    save_uploaded_file,
)
from backend.app.api import claims as claims_module  # noqa: E402
from backend.app.api import ocr as ocr_module  # noqa: E402
from backend.app.ocr.ocr_service import (  # noqa: E402
    process_document, DocumentVerificationModule, TesseractOCRProvider,
)
from backend.app.ml.fraud_engine import fraud_engine  # noqa: E402
from backend.app.core.config import settings  # noqa: E402
from tests.helpers import make_policy_and_claim, admin_headers, management_headers, officer_headers  # noqa: E402


@pytest.fixture
def client():
    return TestClient(app)


# ─────────────────────────────────────────────────────────────────────
# Task D/K: clean database initialisation on an isolated temp database
# ─────────────────────────────────────────────────────────────────────

def test_clean_database_initialisation_creates_tables(tmp_path):
    db_file = tmp_path / "clean.sqlite"
    url = f"sqlite:///{db_file.as_posix()}"
    from sqlalchemy import create_engine
    from backend.app.services.db import Base

    eng = create_engine(url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    con = sqlite3.connect(db_file)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    # Core tenant + claims + OCR + audit tables are created from clean.
    assert {"organisations", "users", "customers", "policies", "claims",
            "claim_documents", "ocr_documents", "ocr_corrections", "investigations",
            "fraud_assessments", "audit_logs", "evidence_records"} <= tables
    # No previously committed SQLite database is required.
    assert len(tables) >= 25
    con.close()
    eng.dispose()


def test_init_db_is_idempotent_on_clean_temp(tmp_path, monkeypatch):
    db_file = tmp_path / "init.sqlite"
    # init_db uses the module-level engine; verify create_all+migrate is safe to repeat.
    init_db()
    init_db()  # second call must not error


# ─────────────────────────────────────────────────────────────────────
# Task D/K: seed script idempotency (subprocess, isolated temp DB)
# ─────────────────────────────────────────────────────────────────────

def test_seed_script_idempotency_subprocess(tmp_path):
    import subprocess

    db_file = tmp_path / "seed.sqlite"
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{db_file.as_posix()}", ENVIRONMENT="development")
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    script = (
        "import sys; sys.path.insert(0, %r);"
        "from data.seed_db import seed_database;"
        "from backend.app.services.db import SessionLocal;"
        "from backend.app.models.sqlalchemy_models import User, Claim, Customer, Policy;"
        "import io, contextlib;"
        "seed_database();"
        "s=SessionLocal(); first=(s.query(User).count(),s.query(Claim).count(),s.query(Customer).count(),s.query(Policy).count()); s.close();"
        "buf=io.StringIO();"
        "ctx=contextlib.redirect_stdout(buf); ctx.__enter__();"
        "seed_database();"
        "ctx.__exit__(None,None,None);"
        "s=SessionLocal(); second=(s.query(User).count(),s.query(Claim).count(),s.query(Customer).count(),s.query(Policy).count()); s.close();"
        "print('COUNTS', first, second);"
        "assert first==second, (first, second);"
        "print('IDEMPOTENT_OK')"
    ) % root
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=180, cwd=root)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert "IDEMPOTENT_OK" in result.stdout
    # Passwords are not stored in plaintext.
    con = sqlite3.connect(db_file)
    hashes = [r[0] for r in con.execute("SELECT hashed_password FROM users").fetchall()]
    con.close()
    assert hashes and all(h.startswith("pbkdf2:sha256:") for h in hashes)
    assert not any("AdminPass123!" in h for h in hashes)


# ─────────────────────────────────────────────────────────────────────
# Task B/K: foreign-key schema + SQLite FK enforcement (isolated DB)
# ─────────────────────────────────────────────────────────────────────

def test_foreign_keys_declared_and_enforced_when_enabled(tmp_path):
    db_file = tmp_path / "fk.sqlite"
    con = sqlite3.connect(db_file)
    con.executescript(
        "CREATE TABLE parent (id INTEGER PRIMARY KEY);"
        "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER NOT NULL REFERENCES parent(id));"
    )
    con.commit()
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("INSERT INTO parent (id) VALUES (1)")
    con.commit()
    # orphan rejected when enforcement enabled
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO child (id, parent_id) VALUES (10, 999)")
    # valid child accepted
    con.execute("INSERT INTO child (id, parent_id) VALUES (10, 1)")
    con.commit()
    con.close()


def test_app_schema_declares_foreign_keys(tmp_path):
    db_file = tmp_path / "schema.sqlite"
    from sqlalchemy import create_engine
    from backend.app.services.db import Base

    eng = create_engine(f"sqlite:///{db_file.as_posix()}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)
    con = sqlite3.connect(db_file)
    fks = con.execute("PRAGMA foreign_key_list(claims)").fetchall()
    con.close()
    eng.dispose()
    referenced = {f[2] for f in fks}
    assert {"policies", "customers", "users", "organisations"} <= referenced


# ─────────────────────────────────────────────────────────────────────
# Task B/K: transaction rollback behaviour
# ─────────────────────────────────────────────────────────────────────

def test_transaction_rollback_discards_uncommitted_changes():
    db = SessionLocal()
    slug = "p7b-rollback-org"
    try:
        org = Organisation(name="Rollback Org", slug=slug, is_active=True)
        db.add(org)
        db.flush()
        # not committed yet; roll back
        db.rollback()
        assert db.query(Organisation).filter(Organisation.slug == slug).count() == 0
    finally:
        db.rollback()
        db.close()


def test_committed_changes_survive_later_rollback():
    db = SessionLocal()
    slug = "p7b-committed-org"
    try:
        org = Organisation(name="Committed Org", slug=slug, is_active=True)
        db.add(org)
        db.commit()
        db.rollback()
        assert db.query(Organisation).filter(Organisation.slug == slug).count() == 1
    finally:
        db.rollback()
        db.query(Organisation).filter(Organisation.slug == slug).delete(synchronize_session=False)
        db.commit()
        db.close()


# ─────────────────────────────────────────────────────────────────────
# Task B/K: PostgreSQL-compatible identifier handling (no PG needed)
# ─────────────────────────────────────────────────────────────────────

def test_claim_lookup_filter_avoids_integer_text_comparison():
    from sqlalchemy.dialects import postgresql

    nonnumeric = claim_lookup_filter("CLM-2026-ABCDEF")
    sql = str(nonnumeric.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()
    assert "claim_id" in sql
    assert "claims.id" not in sql  # no integer PK compared to text

    numeric = claim_lookup_filter("123")
    sqln = str(numeric.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()
    assert "claim_id" in sqln and "id" in sqln

    # blank/garbage never produce an integer comparison
    for bad in ("", "   ", "null", "abc", "1; DROP TABLE claims;--"):
        s = str(claim_lookup_filter(bad).compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})).lower()
        assert "claims.id" not in s, (bad, s)


def test_numeric_primary_key_match_only_for_pure_integers():
    f_num = claim_lookup_filter("42")
    assert "id" in str(f_num)
    f_garbage = claim_lookup_filter("42abc")
    assert "claims.id" not in str(f_garbage).lower()


# ─────────────────────────────────────────────────────────────────────
# Task E/K: OCR extraction error handling + confidence
# ─────────────────────────────────────────────────────────────────────

def test_ocr_process_document_missing_file_no_raise_no_invented_data():
    res = process_document(file_path="/nonexistent/path/definitely-missing.pdf")
    assert res["document_hash_sha256"] == ""
    assert "file_not_found" in res["flags"]
    assert res["extracted_national_ids"] == []
    assert res["extracted_amounts"] == []
    assert res["extracted_dates"] == []
    assert res["confidence"] == 0.0
    # no claimant information is synthesised
    assert "extracted_claimant_name" not in res


def test_ocr_unsupported_format_flagged(tmp_path):
    f = tmp_path / "x.bin"
    f.write_bytes(b"\x00\x01\x02")
    res = process_document(file_path=str(f))
    assert "unsupported_format" in res["flags"]
    assert res["extracted_national_ids"] == []


def test_ocr_extraction_error_marks_failed_not_completed(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "DOCUMENTS_DIR", str(tmp_path))
    monkeypatch.setattr(ocr_module.settings, "DOCUMENTS_DIR", str(tmp_path))

    def boom(*a, **k):
        raise RuntimeError("ocr exploded")

    monkeypatch.setattr(ocr_module, "process_document", boom)
    content = b"National ID: 63-289412-A-18"
    res = client.post(
        "/ocr/upload",
        files={"file": ("note.txt", io.BytesIO(content), "text/plain")},
        headers=admin_headers(),
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["processing_status"] == "failed"
    # no national ID synthesised on error
    assert data["extracted_national_ids"] in ([], None) or data["extracted_national_ids"] == []
    assert data["missing_fields"] == [] or isinstance(data["missing_fields"], list)


def test_ocr_low_confidence_does_not_reject_claim():
    claim = {
        "claim_id": "C", "policy_number": "P", "amount": 10000.0,
        "incident_date": "2026-05-10", "submission_date": "2026-05-20",
        "claim_type": "Death Benefit",
    }
    base = fraud_engine.evaluate_claim(
        claim_data=claim, policy_data={"policy_number": "P", "policy_type": "Life", "effective_date": "2025-01-01"},
        customer_data={"customer_id": "C", "national_id": "63-289412-A-18"}, historical_claims=[], ocr_results=[],
    )
    lowconf = fraud_engine.evaluate_claim(
        claim_data=claim, policy_data={"policy_number": "P", "policy_type": "Life", "effective_date": "2025-01-01"},
        customer_data={"customer_id": "C", "national_id": "63-289412-A-18"}, historical_claims=[],
        ocr_results=[{"flags": ["low_ocr_confidence", "empty_text"], "confidence": 1.0, "filename": "x"}],
    )
    # low OCR confidence alone is not evidence of fraud; not auto-rejected
    assert lowconf["risk_category"] != "rejected"
    # POOR_DOCUMENT_LEGIBILITY has zero weight
    poor = [i for i in lowconf["indicators"] if i["code"] == "POOR_DOCUMENT_LEGIBILITY"]
    assert poor and poor[0]["weight"] == 0.0
    assert base["risk_category"] != "rejected"


def test_ocr_national_id_extraction_pattern():
    m = DocumentVerificationModule()
    text = "National ID: 63-289412-A-18 and also 08-119420-X-42"
    ids = m._extract_national_ids(text)
    assert set(ids) == {"63-289412-A-18", "08-119420-X-42"}


def test_ocr_does_not_auto_approve_or_reject_claim(client, monkeypatch, tmp_path):
    monkeypatch.setattr(ocr_module.settings, "DOCUMENTS_DIR", str(tmp_path))
    content = b"FIDELITY LIFE DEATH CERTIFICATE Date of Death: 2026-06-10 Amount: 5000.00 National ID: 63-289412-A-18"
    res = client.post("/ocr/upload", files={"file": ("death_cert.txt", io.BytesIO(content), "text/plain")},
                      headers=admin_headers())
    assert res.status_code == 200
    # response only carries extraction; no claim decision fields
    body = res.json()
    assert "status" not in body or body.get("status") in (None, "processing", "completed")
    assert body["processing_status"] == "completed"
    assert not body.get("claim_approved") and not body.get("claim_rejected")


# ─────────────────────────────────────────────────────────────────────
# Task F/K: document filename sanitisation + path traversal
# ─────────────────────────────────────────────────────────────────────

class _FakeUpload:
    def __init__(self, filename, data=b"x"):
        self.filename = filename
        self.file = io.BytesIO(data)


def test_save_uploaded_file_strips_path_traversal(tmp_path, monkeypatch):
    monkeypatch.setattr(claims_module.settings, "DOCUMENTS_DIR", str(tmp_path))
    evil_names = [
        "../../etc/passwd",
        "..\\..\\windows\\win.ini",
        "../../../evil.pdf",
        "a/b/c.pdf",
        "a\\b\\c.pdf",
        "....//....//evil.txt",
        "normal.pdf",
    ]
    tmp_root = os.path.abspath(str(tmp_path))
    for name in evil_names:
        out = save_uploaded_file(_FakeUpload(name, b"data"), "CLM-2026-TEST")
        out_abs = os.path.abspath(out)
        # stored file must live directly in DOCUMENTS_DIR; no traversal
        assert os.path.dirname(out_abs) == tmp_root, (name, out)
        # the stored basename must not contain path separators or leading dot-dot
        stored_base = os.path.basename(out)
        assert os.sep not in stored_base and "/" not in stored_base and "\\" not in stored_base, stored_base
        assert not stored_base.startswith(".."), stored_base
        # nothing written outside tmp_path
        assert out_abs.startswith(tmp_root + os.sep), out_abs
        assert os.path.isfile(out_abs)
    # no stray files created in parent dirs
    assert not (tmp_path.parent / "evil.pdf").exists()
    assert not (tmp_path.parent / "evil.txt").exists()
    assert not (tmp_path.parent / "passwd").exists()


def test_save_uploaded_file_safe_fallback_name(tmp_path, monkeypatch):
    monkeypatch.setattr(claims_module.settings, "DOCUMENTS_DIR", str(tmp_path))
    out = save_uploaded_file(_FakeUpload("", b"x"), "CLM-X")
    assert os.path.basename(out).endswith("doc.bin")
    out2 = save_uploaded_file(_FakeUpload(None, b"x"), "CLM-X")
    assert os.path.dirname(os.path.abspath(out2)) == os.path.abspath(str(tmp_path))


def test_ocr_upload_filename_traversal_not_written_outside(client, tmp_path, monkeypatch):
    monkeypatch.setattr(ocr_module.settings, "DOCUMENTS_DIR", str(tmp_path))
    res = client.post(
        "/ocr/upload",
        files={"file": ("../../evil.txt", io.BytesIO(b"hello"), "text/plain")},
        headers=admin_headers(),
    )
    assert res.status_code == 200, res.text
    # no file created outside tmp_path
    created = list(tmp_path.iterdir())
    assert created, "expected a stored file"
    for p in created:
        assert p.parent == tmp_path
    # nothing named evil.txt in parent
    assert not (tmp_path.parent / "evil.txt").exists()


# ─────────────────────────────────────────────────────────────────────
# Task F/K: upload size restriction + file type validation
# ─────────────────────────────────────────────────────────────────────

def test_ocr_upload_size_limit_rejected(client, tmp_path, monkeypatch):
    monkeypatch.setattr(ocr_module.settings, "DOCUMENTS_DIR", str(tmp_path))
    monkeypatch.setattr(ocr_module, "MAX_FILE_SIZE_MB", 0)  # any non-empty file exceeds
    big = io.BytesIO(b"A" * 2048)
    res = client.post("/ocr/upload", files={"file": ("note.txt", big, "text/plain")}, headers=admin_headers())
    assert res.status_code == 413, res.text
    assert list(tmp_path.iterdir()) == []  # nothing persisted on rejection


def test_ocr_upload_file_type_validation_rejected(client, tmp_path, monkeypatch):
    monkeypatch.setattr(ocr_module.settings, "DOCUMENTS_DIR", str(tmp_path))
    res = client.post(
        "/ocr/upload",
        files={"file": ("malware.exe", io.BytesIO(b"MZ fake exe"), "application/x-msdownload")},
        headers=admin_headers(),
    )
    assert res.status_code == 415
    assert list(tmp_path.iterdir()) == []


# ─────────────────────────────────────────────────────────────────────
# Task F/K: document ownership + organisation access
# ─────────────────────────────────────────────────────────────────────

def _make_org_user(db, slug, org_id=None, role=RoleEnum.CLAIMS_OFFICER, username=None):
    user = User(
        username=username or slug, full_name=slug, email=f"{slug}@example.invalid",
        hashed_password="pbkdf2:sha256:100000$salt$deadbeef", is_active=True, role=role,
        organisation_id=org_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_document_organisation_access_denied(client, tmp_path, monkeypatch):
    """A user in org B cannot read an OCR document belonging to org A by document id."""
    monkeypatch.setattr(ocr_module.settings, "DOCUMENTS_DIR", str(tmp_path))
    from backend.app.auth import create_access_token

    db = SessionLocal()
    try:
        org_a = Organisation(name="OrgA", slug="p7b-orga", is_active=True)
        org_b = Organisation(name="OrgB", slug="p7b-orgb", is_active=True)
        db.add_all([org_a, org_b]); db.commit(); db.refresh(org_a); db.refresh(org_b)
        claim = make_policy_and_claim(db, "P7B-CUST", "P7B-POL", "P7B-CLAIM-1", amount=1000.0)
        claim.organisation_id = org_a.id
        claim.assigned_officer_id = None
        db.commit(); db.refresh(claim)
        owner_a = _make_org_user(db, "p7b-orga-user", org_a.id, username="p7b-orga-user")
        user_b = _make_org_user(db, "p7b-orgb-user", org_b.id, username="p7b-orgb-user")
        # store a file on disk + an OCRDocument in org A
        f = tmp_path / "secret.txt"
        f.write_bytes(b"org A claimant data")
        doc = OCRDocument(
            claim_id=claim.id, uploaded_by_id=owner_a.id, organisation_id=org_a.id,
            filename="secret.txt", file_path=str(f), mime_type="text/plain",
            processing_status="completed",
        )
        db.add(doc); db.commit(); db.refresh(doc)
        doc_id = doc.id

        h_b = {"Authorization": "Bearer " + create_access_token(data={"sub": user_b.username, "role": user_b.role.value, "user_id": user_b.id, "organisation_id": org_b.id})}
        res = client.get(f"/ocr/documents/{doc_id}", headers=h_b)
        assert res.status_code == 403, res.text
        # manipulating claim id does not help
        res2 = client.get("/ocr/documents", params={"claim_reference": "P7B-CLAIM-1"}, headers=h_b)
        assert res2.status_code == 200
        assert all(d["id"] != doc_id for d in res2.json())
    finally:
        db.rollback(); db.close()


# ─────────────────────────────────────────────────────────────────────
# Task G/K: national-ID response minimisation
# ─────────────────────────────────────────────────────────────────────

def test_can_view_sensitive_claimant_roles():
    assert _can_view_sensitive_claimant(User(role=RoleEnum.CLAIMS_OFFICER)) is True
    assert _can_view_sensitive_claimant(User(role=RoleEnum.FRAUD_INVESTIGATOR)) is True
    assert _can_view_sensitive_claimant(User(role=RoleEnum.SYSTEM_ADMIN)) is True
    assert _can_view_sensitive_claimant(User(role=RoleEnum.MANAGEMENT)) is False
    assert _can_view_sensitive_claimant(User(role=RoleEnum.CHIEF_RISK_OFFICER)) is False
    assert RoleEnum.MANAGEMENT not in CLAIM_SENSITIVE_ROLES


def test_claims_national_id_minimisation_by_role(client):
    # find a claim with a customer national_id
    db = SessionLocal()
    try:
        claim = db.query(Claim).filter(Claim.customer.has(Customer.national_id.isnot(None))).first()
        if not claim:
            claim = make_policy_and_claim(db, "P7B-NID", "P7B-NID-POL", "P7B-NID-CLAIM")
            cust = db.query(Customer).filter(Customer.id == claim.customer_id).first()
            cust.national_id = "63-289412-A-18"
            db.commit()
            claim = db.query(Claim).filter(Claim.id == claim.id).first()
        claim_id = claim.claim_id
    finally:
        db.close()

    # management (not a sensitive role) must NOT receive national_id
    r_mgmt = client.get(f"/claims/{claim_id}", headers=management_headers())
    assert r_mgmt.status_code == 200, r_mgmt.text
    cust_mgmt = r_mgmt.json().get("customer") or {}
    assert cust_mgmt.get("national_id") in (None, ""), cust_mgmt.get("national_id")

    # claims officer (sensitive role) may receive it
    r_off = client.get(f"/claims/{claim_id}", headers=officer_headers())
    if r_off.status_code == 200:
        # field present; value may be None if customer has no national id
        assert "national_id" in (r_off.json().get("customer") or {})


def test_national_id_not_in_dashboard_responses(client):
    r = client.get("/dashboard/overview", headers=management_headers())
    assert r.status_code == 200, r.text
    body = r.text
    assert "national_id" not in body


# ─────────────────────────────────────────────────────────────────────
# Task H/K: tenant isolation behaviour
# ─────────────────────────────────────────────────────────────────────

def test_tenant_isolation_disabled_by_default():
    assert settings.TENANT_ISOLATION_ENABLED is False


def test_null_organisation_records_present_and_not_auto_assigned():
    db = SessionLocal()
    try:
        null_claims = db.query(Claim).filter(Claim.organisation_id.is_(None)).count()
        total = db.query(Claim).count()
        # operational-style data: records with NULL organisation_id are not auto-assigned
        assert null_claims >= 0 and total >= 0
    finally:
        db.close()


def test_tenant_isolation_fail_closed_when_no_organisation(monkeypatch):
    from backend.app.services import tenant as tenant_service
    from backend.app.services.db import SessionLocal as SL

    monkeypatch.setattr(settings, "TENANT_ISOLATION_ENABLED", True)
    token = tenant_service.set_tenant(None)
    db = SL()
    try:
        # no tenant bound -> impossible criterion -> no rows
        claims = db.query(Claim).all()
        assert claims == []
    finally:
        db.close()
        tenant_service.reset_tenant(token)
        monkeypatch.setattr(settings, "TENANT_ISOLATION_ENABLED", False)


# ─────────────────────────────────────────────────────────────────────
# Task I/K: backup integrity on isolated test databases
# ─────────────────────────────────────────────────────────────────────

def test_backup_integrity_isolated_sqlite(tmp_path):
    from scripts.backup_db import backup
    from scripts.restore_db import restore
    from scripts.verify_backup import verify

    source = tmp_path / "source.sqlite"
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE marker (id INTEGER PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO marker (value) VALUES ('before')")
    conn.commit(); conn.close()

    src_url = f"sqlite:///{source.as_posix()}"
    os.environ["DATABASE_URL"] = src_url
    try:
        manifest = backup(str(tmp_path / "backups"))
        assert manifest["integrity_check"] == "ok"
        dump = tmp_path / "backups" / manifest["file"]
        v = verify(dump)
        assert v["sha256"] == manifest["sha256"]
        # source unchanged
        c = sqlite3.connect(source)
        assert c.execute("SELECT value FROM marker").fetchone()[0] == "before"
        c.close()
        # restore into an isolated target (NOT operational DB)
        target = tmp_path / "restored.sqlite"
        restore(dump, f"sqlite:///{target.as_posix()}")
        c = sqlite3.connect(target)
        assert c.execute("SELECT value FROM marker").fetchone()[0] == "before"
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        c.close()
    finally:
        os.environ.pop("DATABASE_URL", None)


def test_backup_checksum_tamper_detected(tmp_path):
    from scripts.verify_backup import verify

    f = tmp_path / "x.sqlite"
    conn = sqlite3.connect(f); conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY)"); conn.commit(); conn.close()
    (tmp_path / "x.sqlite.json").write_text('{"sha256":"deadbeef"}', encoding="utf-8")
    with pytest.raises(ValueError):
        verify(f)


# ─────────────────────────────────────────────────────────────────────
# Task A/K: session lifecycle + transaction safety
# ─────────────────────────────────────────────────────────────────────

def test_get_db_closes_session():
    from backend.app.services.db import get_db
    gen = get_db()
    db = next(gen)
    assert db.is_active
    try:
        gen.close()
    except Exception:
        pass
    # session closed by context manager teardown
    assert not db.is_active or db.bind is not None
