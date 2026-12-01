# PHASE 6.1 — Admin Dashboard Investigation & Manual Browser Verification Checklist

## Status / honesty

- **No browser automation was run.** This is a code-level inspection plus automated
  render tests (`frontend/src/test/AdminDashboard.test.jsx`, `apiClient.test.js`).
- **The original Admin Dashboard issue is NOT claimed to be fixed.** It has **not** been
  reproduced end-to-end in a real browser against a live backend in this phase.
- A concrete, code-verified data/rendering inconsistency **was** found and corrected
  (see "Finding"), and a regression test was added. Manual verification below is still
  required before sign-off.

## What was inspected

**Frontend** `frontend/src/components/dashboards/AdminDashboard.jsx`, `frontend/src/App.jsx`,
`frontend/src/api/apiClient.js`.

**Authentication / role resolution**
- `App.jsx` reads `user` from `GET /auth/me`, then `getSidebar(user.role)`.
- `ROLE_SIDEBAR.system_admin` exposes the admin workspace; `getSidebar` falls back to
  `claims_officer` for unknown roles; a role guard resets `activeTab` to the first
  permitted tab; `/departmental/my-profile` returns `role` + `dashboard_type`
  (`system_admin -> admin`).
- **MFA**: `/auth/token` issues short-lived `mfa_pending` enrolment tokens when
  `MFA_REQUIRED=true` and the account is not enrolled; `get_current_user` rejects
  `mfa_pending` tokens for all non-enrolment paths; TOTP verify on enrolled accounts;
  `mfaPending`/`mfaRequired` surfaced in `App`. MFA enrolment reachable via Profile.
- `apiCall` injects `Authorization: Bearer <fide_token>`; on 401 it clears the token and
  reloads (not for `/auth/token`); 10s timeout; `Content-Type` handling.
- **Navigation**: admin tabs rendered when `activeTab` ∈ admin ids; `admin-overview`
  mapped to `administration-overview`; separate panels for `department-management`,
  `database-monitoring`, `api-monitoring`, `system-health`, `audit`, `security-centre`.

**API requests** Admin uses `api.adminDashboard` (`GET /departmental/admin`),
`api.listUsers` (`GET /users/`), `api.auditLogs` (`GET /audit-logs/`),
`api.ocrOverview`, `api.modelPerformanceDashboard`, `api.health`,
`api.securityOverview`.

**Backend permissions**
- `GET /departmental/admin` → `require_roles([SYSTEM_ADMIN])`.
- `GET /users/`, `POST /users/`, `PUT /users/{id}`, `DELETE /users/{id}` → admin only;
  privileged roles cannot be self-granted at registration; user mutations audited.
- `GET /audit-logs/` → compliance/system-admin/management.
- `GET /security/overview` → `SECURITY_ROLES` (incl. system_admin).
- All endpoints require `get_current_active_user`; tenant isolation when enabled.

## Finding (code-verified inconsistency, corrected)

`GET /departmental/admin` returns `users: { total, active, inactive, by_role }` (**not**
a scalar `total_users`; `total_users` is an internal local only). `RealOverview` read
`d.total_users ?? d.users` and rendered it directly as a `Card` child. Because
`d.total_users` is `undefined`, `d.users` (an **object**) would be rendered → React
**"Objects are not valid as a React child"** runtime error on the Administration
Overview tab against the real backend (the unit test mocked a scalar `total_users`,
masking it).

**Correction**: read `d.total_users ?? d.users?.total ?? (typeof d.users==='number'?d.users:'—') ?? '—'`
and harden `Card` with a `safe()` scalar renderer (object/array/null → `'—'`, no invented
values). Regression test added: `AdminDashboard.test.jsx` "renders Total Users from real
/departmental/admin shape (users.total, no object child)".

## Minor observations (not security-blocking; not claimed fixed)

- `GET /users/` `UserOut` does **not** return `created_at`, but `UsersTab` renders a
  "Joined" column from `u.created_at`; it currently shows `'—'`. (Data completeness,
  not a crash.)
- `role_to_dashboard` in `/departmental/my-profile` omits `CHIEF_RISK_OFFICER` →
  `dashboard_type` defaults to `claims_officer`; sidebar still uses `role`. (Routing
  label only; `dashboard_type` is informational.)

---

## Manual browser verification checklist

Run against a live backend + frontend, as a `system_admin`, with **console** and
**network** panels open. (Do not claim "fixed" until this passes.)

### A. Authentication
1. Sign in as `system_admin`. Confirm `GET /auth/me` 200 returns `role: "system_admin"`.
2. Confirm JWT bearer token sent on every API call; `Authorization` header present.
3. Expired/invalid token → 401 → token cleared + returned to login (no reload loop).
4. Inactive account → 403. Wrong password → 401. Failed logins appear in Security Centre.
5. **MFA**: with `MFA_REQUIRED=true`, unenrolled admin receives `mfa_enrollment_required`
   + short-lived `mfa_pending` token; only `/auth/me`, `/auth/mfa/*` reachable until
   enrolled; TOTP 6-digit verify at `/auth/mfa/enable`; enrolled admin must enter code at
   `/auth/token`; `mfa_pending` token rejected for business endpoints.
6. **Privilege escalation**: a non-admin cannot reach `/users/`, `/departmental/admin`,
   or `/audit-logs/`; registration cannot self-grant `system_admin`; role changes only
   via admin `PUT /users/{id}`.

### B. Role resolution / navigation
7. `system_admin` sees admin sidebar; unknown/missing role falls back safely; role guard
   blocks manual navigation to non-permitted tabs; first tab = `admin-overview`.
8. Each admin tab (Dashboard, User Management, Roles, Departments, Claims Overview, AI
   Model Monitoring, OCR Monitoring, Fraud Network, Zimbabwe, DB/API/System Health, Audit
   Logs, Security Centre, Settings, Profile) renders without console errors.

### C. API requests / responses
9. **No console errors**; **no failed network requests** (4xx/5xx) in normal admin flow.
10. `GET /departmental/admin` 200; `users.total` shown as "Total Users" scalar (no
    "Objects are not valid as a React child"); no invented values (`'—'` when null).
11. `GET /users/` 200 list; `GET /audit-logs/` 200; `GET /security/overview` 200;
    `GET /ocr/overview` 200; `GET /model-performance/dashboard` 200; `GET /health` 200.
12. User create/update/deactivate call correct methods + payloads; failures surface
    messages; no silent swallowing.

### D. Dashboard rendering
13. Administration Overview cards (Total Users, API Status, Model Versions, Database,
    Failed Sign-ins) render scalars; honest `'—'` when data absent; no placeholder
    fabricated stats.
14. System Monitoring, OCR Monitoring, AI Model Monitoring render live data; security
    alerts + failed jobs lists render or honest empty state.
15. Branding intact: white backgrounds, red headings, red primary accents/buttons, dark
    readable text; consistent typography/spacing; no layout breakage on laptop/tablet.

### E. Tenant isolation & audit (admin)
16. With `TENANT_ISOLATION_ENABLED=true`, admin data scoped per token `organisation_id`;
    token/org mismatch → 403; cross-org claim/user access denied.
17. Admin actions (create/update/deactivate user, claim changes) produce audit entries.

## Business approvals required (for full sign-off)
- Confirm `system_admin` administrative access model and org/tenant scoping for admins.
- Confirm MFA policy (`MFA_REQUIRED`) for admins and session duration (`ACCESS_TOKEN_EXPIRE_MINUTES`).
- Confirm `JWT_SECRET_KEY` rotation in production (default refused when `ENVIRONMENT=production`).
- Confirm no production data is modified during verification.
