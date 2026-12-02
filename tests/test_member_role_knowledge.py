"""
Role-specific knowledge-retrieval & response-generation tests.

Verifies the corrected behaviour for the question
"What are my duties as a Claims Officer?" (and equivalents) for ALL SIX roles,
and that NO internal knowledge-package metadata is ever returned in a normal
answer, shared knowledge never overrides role-specific knowledge, nothing is
fabricated, and different questions get different relevant answers.

Six retained roles: claims_officer, claims_manager, management (Executive),
system_admin, fraud_investigator, compliance_officer. No new roles are added.
(The application's RoleEnum additionally defines chief_risk_officer; it is not
removed, but the six required roles are tested here.)
"""
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from backend.app.main import app
from backend.app.services.db import init_db, SessionLocal
from backend.app.models.sqlalchemy_models import User
from backend.app.auth import create_access_token
from backend.app.api.chatbot import _answer, _kb_samples, _format_kb_sources, _prioritise_role_specific
from backend.app.services.knowledge.provider import KnowledgeSource

# six required roles -> seeded username
SIX_ROLES = {
    "claims_officer": "claims.officer",
    "claims_manager": "claims.manager",
    "management": "executive",                 # Executive
    "system_admin": "admin",                   # System Admin
    "fraud_investigator": "investigator",
    "compliance_officer": "compliance",
}

ROLE_QUESTIONS = [
    "What are my duties?",
    "What are my responsibilities?",
    "What can I do in this system?",
    "What am I not authorised to do?",
    "Which activities require approval?",
    "When should I escalate an issue?",
    "What reports are relevant to my role?",
]

# internal metadata that must NEVER appear in a normal answer
FORBIDDEN_METADATA = [
    "Knowledge Package",
    "knowledge package",
    "Package:", "package:",
    "Department: shared", "Department: claims", "Department: system_admin",
    "Department: fraud_investigator", "Department: compliance_officer", "Department: executive_management",
    "Scope:", "scope:",
    "Status:", "status:",
    "Owner-role", "owner-role",
    "shared_company_knowledge",
    "claims_officer.md", "claims_manager.md", "compliance_officer.md",
    "fraud_investigator.md", "executive_management.md", "system_admin.md",
    "Rule for answers",
    "document_id", "doc_type",
]


@pytest.fixture(scope="session", autouse=True)
def setup_database():
    init_db()


@pytest.fixture
def client():
    return TestClient(app)


def _db():
    return SessionLocal()


def _ask(username, message):
    db = _db()
    try:
        u = db.query(User).filter(User.username == username).first()
        assert u is not None, username
        text, samples, _ = _answer(db, u, message)
        return text, samples
    finally:
        db.close()


def _headers_for(username):
    db = _db()
    try:
        u = db.query(User).filter(User.username == username).first()
        token = create_access_token(data={"sub": u.username, "role": u.role.value, "user_id": u.id})
        return {"Authorization": f"Bearer {token}"}
    finally:
        db.close()


def _assert_clean(text):
    for bad in FORBIDDEN_METADATA:
        assert bad not in text, f"leaked metadata {bad!r} in answer"


# --- seed six authenticated test accounts ----------------------------------

@pytest.fixture(scope="session", autouse=True)
def seed_six_roles(setup_database):
    db = _db()
    try:
        from backend.app.auth import get_password_hash
        from backend.app.models.sqlalchemy_models import RoleEnum
        for role_key, username in SIX_ROLES.items():
            if db.query(User).filter(User.username == username).first():
                continue
            db.add(User(username=username, full_name=username, email=f"{username}@test.example",
                        hashed_password=get_password_hash("TestPass123!"), role=RoleEnum(role_key), is_active=True))
        db.commit()
    finally:
        db.close()


# --- the reported symptom ---------------------------------------------------

def test_claims_officer_duties_no_metadata():
    text, samples = _ask("claims.officer", "What are my duties as a Claims Officer?")
    _assert_clean(text)
    assert "claims officer" in text.lower()
    assert "Knowledge Package" not in text and "Shared Company Knowledge" not in text
    # meaningful responsibilities, not raw package dump
    assert "claim" in text.lower()
    assert "Owner-role" not in text and "Scope" not in text and "Package:" not in text
    # no raw package source leaking via samples
    for s in samples:
        _assert_clean(repr(s))


def test_shared_knowledge_does_not_override_role_specific():
    """A Claims Officer duty question must not be answered by shared package
    metadata; role-specific verified info wins."""
    text, _ = _ask("claims.officer", "What are my duties?")
    assert "claims officer" in text.lower()
    assert "Shared Company Knowledge" not in text
    _assert_clean(text)


# --- all six roles x seven questions ---------------------------------------

@pytest.mark.parametrize("role_key,username", list(SIX_ROLES.items()))
def test_all_six_roles_recognised_and_role_aware(client, role_key, username):
    # authenticated account per role
    r = client.get("/chatbot/suggested-questions", headers=_headers_for(username))
    assert r.status_code == 200, r.text
    assert r.json()["role"] == role_key
    for q in ROLE_QUESTIONS:
        resp = client.post("/chatbot/messages", json={"message": q}, headers=_headers_for(username))
        assert resp.status_code == 200, resp.text
        body = resp.json()["response"]
        assert body.strip(), (role_key, q)
        _assert_clean(body)
        # no retrieval metadata in the normal answer
        assert "owner-role" not in body.lower()
        assert "shared_company_knowledge" not in body.lower()


def test_answers_differ_appropriately_by_role():
    role_key, _ = None, None
    answers = {}
    for rk, username in SIX_ROLES.items():
        text, _ = _ask(username, "What are my duties?")
        answers[rk] = text
        _assert_clean(text)
    # not all identical; at least several distinct
    assert len(set(answers.values())) >= 4
    # different roles named
    assert "claims officer" in answers["claims_officer"].lower()
    assert "fraud investigator" in answers["fraud_investigator"].lower()
    assert "system administrator" in answers["system_admin"].lower()
    assert "compliance officer" in answers["compliance_officer"].lower()


def test_different_questions_different_answers_same_role():
    username = "claims.officer"
    a, _ = _ask(username, "What are my duties?")
    b, _ = _ask(username, "What am I not authorised to do?")
    c, _ = _ask(username, "Which activities require approval?")
    d, _ = _ask(username, "When should I escalate an issue?")
    e, _ = _ask(username, "What reports are relevant to my role?")
    assert len({a, b, c, d, e}) == 5


# --- question variants (requirement 7) -------------------------------------

@pytest.mark.parametrize("q", [
    "What are my duties?", "What are my responsibilities?", "What am I supposed to do?",
    "Explain my role.", "What is expected of me?", "What tasks am I responsible for?",
    "What can I do in this system?", "What are my duties as a Claims Officer?",
])
def test_duty_question_variants_recognised(q):
    text, _ = _ask("claims.officer", q)
    _assert_clean(text)
    assert "claims officer" in text.lower() or "claims" in text.lower()
    # never raw package metadata
    assert "Knowledge Package" not in text


def test_restricted_question():
    text, _ = _ask("claims.officer", "What am I not authorised to do?")
    assert "not authorised" in text.lower()
    _assert_clean(text)


def test_approval_question():
    text, _ = _ask("claims.officer", "Which activities require approval?")
    assert "approval" in text.lower()
    _assert_clean(text)


def test_escalation_question():
    text, _ = _ask("claims.officer", "When should I escalate an issue?")
    assert "escalat" in text.lower()
    _assert_clean(text)


def test_reports_question():
    text, _ = _ask("claims.officer", "What reports are relevant to my role?")
    assert "report" in text.lower() or "dashboard" in text.lower()
    _assert_clean(text)


# --- raw metadata prevention ------------------------------------------------

def test_kb_samples_strip_retrieval_metadata():
    src = KnowledgeSource(
        document_id=99, title="Knowledge Package — Shared Company Knowledge",
        department="shared", source="package:shared_company_knowledge.md", doc_type="package",
        excerpt="# Knowledge Package — Shared Company Knowledge\n- Department: shared\n- Package: shared_company_knowledge\n"
                "- Scope: shared (applies to every role)\n- Status: verified\n- Owner-role: system_admin\n\n## Overview\nReal content here.",
        score=0.9,
    )
    samples = _kb_samples([src])
    blob = repr(samples)
    for bad in FORBIDDEN_METADATA:
        assert bad not in blob, bad
    # no retrieval metadata keys
    assert "document_id" not in samples[0] and "department" not in samples[0] and "score" not in samples[0] and "source" not in samples[0]
    assert samples[0]["type"] == "knowledge"
    assert "Real content here" in samples[0]["excerpt"]


def test_format_kb_sources_synthesised_not_raw():
    src = KnowledgeSource(
        document_id=1, title="Knowledge Package — Shared Company Knowledge",
        department="shared", source="package:shared_company_knowledge.md", doc_type="package",
        excerpt="# Knowledge Package — Shared Company Knowledge\n- Department: shared\n- Package: shared_company_knowledge\n"
                "- Scope: shared\n- Status: verified\n- Owner-role: system_admin\n\nActual policy content about claims.",
        score=0.9,
    )
    out = _format_kb_sources([src])
    for bad in FORBIDDEN_METADATA:
        assert bad not in out, bad
    assert "Actual policy content about claims" in out
    assert out.strip().startswith("Based on verified approved company knowledge")


def test_role_specific_priority_over_shared():
    def mk(dept, text):
        return KnowledgeSource(document_id=1, title=t if (t := text) else text, department=dept, source="x",
                               doc_type="package", excerpt=text, score=0.5)
    shared = mk("shared", "shared policy")
    role = mk("claims_officer", "claims officer specific")
    ordered = _prioritise_role_specific([shared, role], "claims_officer")
    assert ordered[0].department == "claims_officer"
    assert ordered[1].department == "shared"


def test_no_invented_responsibilities():
    # unknown role is honest; nothing fabricated
    text, _ = _ask("claims.officer", "What can a SuperAdminX role do?")
    assert "not a registered role" in text.lower() or "no registered member" in text.lower()
