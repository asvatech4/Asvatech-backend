# AsvaTech Backend System Documentation

**Repository:** `Asvatech-backend`  
**Application:** AsvaTech FastAPI backend  
**Documentation basis:** current source under `app/`, declared dependencies, `tests/test_api.py`, and a read-only inspection of `app/asvatech.sqlite3`. This document describes the checked-in implementation; recommendations are identified separately from current behavior.

## 1. Overview & Current Implementation Status

The service is a Python 3.13.5 FastAPI application for AsvaTech's public company information, services, project inquiries and proposals, founder authentication, client portal, founder workspace, and founder administration. The company seed data identifies four co-founders:

| Founder | Current founder role |
| --- | --- |
| Abhay Rajesh Patle | Founder 1 · Technical Head |
| Shubham Sharnagate | Founder 2 · Business Head |
| Aniket Patil | Founder 3 · Design & Product Head |
| Vedant S. Kharabe | Founder 4 · QA & Operations Head |

The four founder emails are kept in `FOUNDER_EMAILS` in `app/seed_real.py`. Empty-store initialization seeds founder user records as verified and seeds the team and workspace projects. The public inquiry route supports optional budget, field aliases, per-process IP rate limiting, idempotency keys, and background notification attempts by email and WhatsApp. Proposals and store-managed entities are saved as a JSON snapshot in SQLite. Administrative changes use founder guards and write append-style audit records to a separate SQL table.

The seed routine assigns a shared development password credential to the four seeded founder accounts. The credential value and its stored hashes are intentionally omitted here; replace this development provisioning approach before production use.

Implemented areas visible in the current source and tests:

- Public read endpoints for company metadata, team, projects, services, and case studies.
- Founder-only login, profile changes, password recovery, proposal listing, workspace operations, and `/api/admin/*` operations.
- Signed bearer access tokens, role/account type claims, registration/verification OTPs, and founder password-reset OTPs.
- Strict, trimmed string validation for inquiry/proposal/workspace/admin text fields using `CleanStr`; inquiry and proposal budget fields are optional.
- Inquiry status transitions to project creation, project stage transitions, a manually recorded payment ledger, and dashboard totals.
- SQLite persistence with SQLAlchemy Core and optional PostgreSQL URL handling.
- Structured JSON logs, configurable CORS, and health/root endpoints.

The implementation is a compact single-process application with an `app_state` JSON snapshot, not a set of normalized entity tables. Inquiry rate limiting and background tasks are process-local. Notification send failures are persisted as status/error details, but there is no durable task queue or retry scheduler; retries are explicit through an admin endpoint.

The current public contact metadata is in `app/seed_real.py`: `asvatech4@gmail.com`, phone `7030257682`, WhatsApp-only `+91 7030257682`, GitHub `https://github.com/asvatech4`, Instagram `https://www.instagram.com/asva.tech?bqrl=MXIweHZyNnRrdWZicw==`, and Slack `https://join.slack.com/t/asvatech/shared_invite/zt-4ibs76tzl-v0l_lhBdT7SxTnG5MklzwA`. The seed also records `linkedin_status: "404"` and Facebook as unavailable/not provided because no Facebook URL is configured. `COMPANY_INFO` contains no city/state/country fields.

There is no `.git` directory in the inspected repository, so commit history or a commit-by-commit recent-change report could not be verified. The completed-work summary here reflects current files and the regression tests, not inferred commits.

## 2. Backend System Architecture Diagram

```mermaid
flowchart TD
    Client[Browser or API client] --> Uvicorn[Uvicorn ASGI server]
    Uvicorn --> FastAPI[FastAPI app: app.main:app]
    FastAPI --> Life[Lifespan startup: initialize_stores]
    FastAPI --> CORS[CORS middleware]
    FastAPI --> Log[Structured JSON logging]
    CORS --> Routers
    subgraph Routers[Registered API routers]
      Auth[auth router]
      Inquiry[inquiries router]
      Proposal[proposals router]
      Admin[admin router]
      Workspace[workspace router]
      AI[ai router]
    end
    Routers --> Validation[Pydantic request models / CleanStr]
    Validation --> Store[app.store in-memory stores]
    Life --> Store
    Store --> SQLAlchemy[SQLAlchemy Core engine]
    SQLAlchemy --> SQLite[(app/asvatech.sqlite3)]
    SQLite --> State[app_state: JSON state snapshot]
    SQLite --> Audit[audit_logs: append-style audit rows]
```

`app.main` registers all six routers and adds root and health handlers. During ASGI lifespan startup, `initialize_stores()` reloads `app_state`; if the row does not exist, it seeds the in-memory stores and writes an initial snapshot. `CORSMiddleware` uses configured origins plus a fixed allowlist. The root logger receives a formatter that emits JSON fields including timestamp, level, logger, event, and message.

## 3. Request & Data Flow Diagrams

### Inquiry and proposal submission

```mermaid
sequenceDiagram
    participant Client
    participant API as FastAPI router
    participant Model as Pydantic schema
    participant Store as app.store
    participant DB as SQLite app_state
    participant Notify as Background email/WhatsApp dispatch

    Client->>API: POST /api/inquiries (optional Idempotency-Key)
    API->>Model: Validate fields and aliases
    Note over Model: CleanStr rejects dict/list and trims text; EmailStr validates email; budget_range/budget optional
    Model-->>API: Canonical fields (service_category, brief, phone, etc.)
    API->>API: Check idempotency replay/conflict and per-IP rate limit
    API->>Store: Add inquiry, ASVA-XXXX reference, timestamps, queued notification state
    Store->>DB: Save JSON snapshot to app_state
    API-->>Client: 201 inquiry (200 idempotent replay; 409 key conflict; 429 rate limit)
    API->>Notify: Queue FastAPI BackgroundTasks dispatch
    Notify->>Store: Save sent/failed status and error details
    Store->>DB: Save updated snapshot

    Client->>API: POST /api/proposals
    API->>Model: Validate strict fields and aliases
    API->>Store: Add proposal, ASVA-XXXX reference, created_at/updated_at
    Store->>DB: Save JSON snapshot to app_state
    API-->>Client: 201 proposal
```

Inquiry/proposal aliases are `project_type` for `service_category`, `description` for `brief`, and `whatsapp` for `phone`; `budget` aliases `budget_range`. Canonical names are included in stored/returned records along with these aliases. Inquiry/proposal `timeline` is optional. Invalid request models are rejected by FastAPI with `422` before endpoint persistence. The API stores optional budget as JSON `null` when omitted.

### Founder authentication and protected mutation

```mermaid
sequenceDiagram
    participant Founder
    participant Auth as /api/auth
    participant Guard as JWT + founder guard
    participant Admin as /api/admin or /api/workspace
    participant Store as app.store
    participant DB as SQLite

    Founder->>Auth: POST /api/auth/login (email/password)
    Auth->>Store: Check account against founder allowlist and password hash
    Auth-->>Founder: Signed bearer token with sub/account_type/role
    Founder->>Admin: Protected request + Authorization: Bearer token
    Admin->>Guard: Verify signature/expiry; load account; check founder allowlist/type
    Guard-->>Admin: Authorized founder
    Admin->>Store: Mutate inquiry/project/team/payment/profile
    Store->>DB: Persist state to app_state
    Admin->>DB: Insert audit event in audit_logs
    Admin-->>Founder: Mutation result
```

Tokens are HMAC-SHA256 signed payloads created by `app/security.py`; they are JWT-shaped but are not encoded/decoded with a JWT library. The authenticated identity is reloaded from `USERS_STORE` and founder authorization checks both the email allowlist and `account_type == "founder"`. Audit rows are inserted separately from the state snapshot.

Audit records are append-only through the exposed application routes: no API route updates or deletes `audit_logs`. The SQLite schema itself has no trigger or permission rule enforcing immutability against direct database writes.

OTP codes are six digits, keyed by email and purpose (`register` or `reset_password`), and expire after ten minutes. `verify-otp` handles the registration purpose; reset uses `forgot-password` followed by `reset-password`. Development OTP disclosure is controlled by `EXPOSE_DEV_OTP`.

## 4. Tech Stack & Dependencies

| Area | Current implementation |
| --- | --- |
| Python | Local virtual environment reports Python 3.13.5. The project does not pin a Python version in a project manifest. |
| ASGI / web | FastAPI (`fastapi>=0.115.0`), Uvicorn with standard extras (`uvicorn[standard]>=0.30.0`). |
| Validation/settings | Pydantic 2 (`pydantic[email]>=2.8.0`), `pydantic-settings>=2.4.0`; `CleanStr` is a strict string constraint with whitespace stripping. |
| Persistence | SQLAlchemy Core (`SQLAlchemy>=2.0`), SQLite by default; `psycopg[binary]>=3.2` supports PostgreSQL URLs. Tables are created with SQLAlchemy `metadata.create_all`; no Alembic or other migration tool is declared. |
| Auth/security | Python standard-library HMAC-SHA256 signed tokens, PBKDF2-HMAC-SHA256 password hashes (120,000 iterations), constant-time comparisons, and six-digit OTP generation. No PyJWT/OAuth package is used. |
| Notifications | Standard-library `smtplib`/`email`; `httpx` (`httpx>=0.27.0`) for Twilio WhatsApp API calls. |
| Config | `.env` loading via `pydantic-settings`; `.env.example` documents settings names. `python-dotenv>=1.0.1`. |
| Tests | pytest (`pytest>=8.3.0`) and FastAPI `TestClient` with HTTPX. `pytest.ini` sets `tests/` as the test directory and adds repository root to `pythonpath`. |

Install from the repository root with the existing Windows virtual environment, for example `\.venv\Scripts\python.exe -m pip install -r requirements.txt`. `requirements.txt` specifies lower bounds, not exact locked versions.

Notable settings and defaults in `app/config.py`:

- `DATABASE_URL=sqlite:///./app/asvatech.sqlite3` (relative to the process working directory); PostgreSQL URLs are normalized to the `postgresql+psycopg` driver.
- `TOKEN_TTL_SECONDS=604800` (seven days).
- `EXPOSE_DEV_OTP=true` by default; OTP values are included in responses only when this setting is true.
- Inquiry rate limit defaults to five submissions per client IP per minute (configurable from 1 to 1000).
- SMTP and Twilio credentials default to empty strings; notification delivery then records failures when attempted.
- `AUTH_SECRET` has a development fallback in source. Set a strong unique value in the runtime environment for deployment; do not use development OTP exposure in production.

## 5. API Routers & Endpoints Reference

All request-body schema failures use FastAPI/Pydantic `422` responses. Additional route-specific status codes are shown below. Unless otherwise noted, a successful read/update returns `200`. All paths are relative to the server root.

### Root and health (`app/main.py`)

| Method and path | Auth | Request | Response / statuses |
| --- | --- | --- | --- |
| `GET /` | Public | None | `200`: service message plus `/docs` and `/health` links. |
| `GET /health` | Public | None | `200`: `status`, configured service name, environment. |

### Authentication (`app/routers/auth.py`)

Common public user fields are `email`, `full_name`, `role`, `account_type`, `workspace`, and `is_verified`. Tokens carry `sub`, `account_type`, `role`, `iat`, and `exp`.

| Method and path | Auth | Request | Response / additional statuses |
| --- | --- | --- | --- |
| `GET /api/auth/me` | Valid Bearer token; client or founder | None | `200`: public user fields both top-level and under `user`; invalid/missing token `401`. |
| `PATCH /api/auth/me` | Founder | `{full_name}` | `200`: updated public user; invalid/missing token `401`, client `403`, validation `422`; writes a profile audit event. |
| `POST /api/auth/register` | Public | `{full_name, email, password, workspace?}` | `201`: message, email, account type, user, optional `dev_otp`; duplicate email `409`. Allowlisted email is typed founder, others client. |
| `POST /api/auth/verify-otp` | Public | `{email, otp, purpose?}`; purpose must be `register` | `200`: access token, type, account type, user; unsupported purpose or invalid/expired OTP `400`, missing account `404`. |
| `POST /api/auth/resend-otp` | Public | `{email, purpose?}` (`register` or `reset_password`) | `200`: message and account type, optional `dev_otp`; missing user `404`, unsupported purpose `422`, client reset-password request `403`. |
| `POST /api/auth/forgot-password` | Public, but founder email only | `{email}` | `200`: reset message and account type, optional `dev_otp`; non-founder `403`, allowlisted but missing founder record `404`. Creates purpose-bound reset OTP. |
| `POST /api/auth/reset-password` | Public, but founder email and valid reset OTP only | `{email, otp, new_password}` | `200`: reset result; non-founder `403`, invalid/expired OTP `400`; records audit event. |
| `POST /api/auth/login` | Public endpoint; only allowlisted founder accounts can log in | `{email, password}` | `200`: access token and user; non-founder `403`, invalid credentials `401`, unverified founder `403` with OTP-required detail. |

Registration is open to clients and creates a client user, but the current `/login` endpoint is founder-only. Clients receive an access token after registration OTP verification and use it for the client portal; there is no separate client password-login route in the current router.

### Client inquiries (`app/routers/inquiries.py`)

| Method and path | Auth | Request | Response / additional statuses |
| --- | --- | --- | --- |
| `POST /api/inquiries` | Public | `InquiryCreate`: `name` (2–120), validated `email`, `phone`/`whatsapp` (6–30), `service_category`/`project_type` (2–120), optional `budget_range`/`budget` (2–60 when supplied), `brief`/`description` (20–4000), optional `timeline`. Strict string fields are trimmed. Optional `Idempotency-Key` header (1–128 chars). | `201`: inquiry with ID, `ASVA-XXXX`, canonical fields and aliases, status, project ID, timestamps, and per-channel notification states. Identical idempotency replay `200`; same key/different payload `409`; IP rate limit `429`; invalid key `422`; schema validation `422`. |

New inquiries begin in `new`. Email and WhatsApp are attempted with FastAPI `BackgroundTasks`; each channel is updated to `sent` or `failed` with an error message and update timestamp. Email requires SMTP host/from address; WhatsApp requires Twilio configuration. Admin retry is explicit.

### Proposals (`app/routers/proposals.py`)

| Method and path | Auth | Request | Response / additional statuses |
| --- | --- | --- | --- |
| `POST /api/proposals` | Public | `ProposalCreate`: same string fields and aliases as inquiry; optional budget and timeline. | `201`: proposal with reference, status `received`, timestamps, and business lead. Invalid schema `422`. Record is persisted in `app_state`. |
| `GET /api/proposals` | Founder | None | `200`: proposal records; missing/invalid token `401`, non-founder `403`. |

### Founder administration (`app/routers/admin.py`)

Every `/api/admin/*` route requires a valid founder Bearer token. Missing/invalid credentials return `401`; authenticated non-founders return `403`. Request-model validation errors return `422`.

| Method and path | Request | Success and notable errors |
| --- | --- | --- |
| `GET /api/admin/audit-logs` | None | `200`: audit rows ordered by ID. |
| `GET /api/admin/inquiries` | None | `200`: all inquiries. |
| `PATCH /api/admin/inquiries/{inquiry_id}/status` | `{status, owner_founder?, start_date?, target_end_date?}`; status is `approved`, `contacted`, `accepted`, or `cancelled`. | `200`: updated inquiry. Accepted inquiries create a project with dates/owner. Missing inquiry `404`; invalid lifecycle transition `409`; unknown/non-founder owner `422`. |
| `POST /api/admin/inquiries/{inquiry_id}/retry-notifications` | None | `202`: notification retry queued. Missing inquiry `404`. Resets channel statuses and dispatches a background task. |
| `GET /api/admin/projects` | None | `200`: project records. |
| `POST /api/admin/projects` | `{name, owner_founder, status?, agreed_amount?, start_date?, target_end_date?}`; initial status must be `beginning`. | `201`: created project. Invalid owner `422`. |
| `GET /api/admin/projects/{project_id}` | None | `200`: project plus payment entries; missing project `404`. |
| `PATCH /api/admin/projects/{project_id}` | Partial `{name?, owner_founder?, status?, agreed_amount?, start_date?, target_end_date?}` | `200`: updated project and recomputed pending amount. Missing project `404`; invalid stage transition `409`; invalid owner `422`. |
| `DELETE /api/admin/projects/{project_id}` | None | `204`; project not found `404`; project with payment records cannot be deleted (`409`). |
| `POST /api/admin/projects/{project_id}/payments` | `{amount > 0, payment_date, mode, note?}` | `201`: ledger record, founder recorder, and project financial totals. Missing project `404`. |
| `GET /api/admin/projects/{project_id}/payments` | None | `200`: project payment entries; missing project `404`. |
| `GET /api/admin/team` | None | `200`: team records. |
| `GET /api/admin/team/{member_id}` | None | `200`: team member; missing member `404`. |
| `POST /api/admin/team` | `{name, founder_role, responsibilities[], role, email, linkedin?, github?, portfolio?, skills[]}` | `201`: created member. |
| `PATCH /api/admin/team/{member_id}` | Partial team fields | `200`: updated member; missing member `404`. |
| `DELETE /api/admin/team/{member_id}` | None | `204`; missing member `404`. |
| `GET /api/admin/dashboard/summary` | None | `200`: inquiry/project totals and status counts plus agreed, received, and pending amounts. |

Inquiry lifecycle is `new -> approved -> contacted -> accepted` or cancellation from permitted pre-terminal states. Acceptance creates a `beginning` project. Project stages advance `beginning -> in_progress -> completed`. Payment rows track amount, payment date, mode, note, and `recorded_by`; project totals are recalculated on payment and project updates.

### Workspace, public company data, and client portal (`app/routers/workspace.py`)

| Method and path | Auth | Request | Response / additional statuses |
| --- | --- | --- | --- |
| `GET /api/company` | Public | None | `200`: `COMPANY_INFO` metadata. |
| `GET /api/team` | Public | None | `200`: `{team, whatsapp_only}`. |
| `GET /api/projects` | Public | None | `200`: public project fields (`id`, `name`, `status`, `progress`, timestamps). |
| `GET /api/case-studies-real` | Public | None | `200`: `{items}` containing seeded case studies. |
| `GET /api/services` | Public | None | `200`: seeded service list. |
| `GET /api/workspace/overview` | Founder | None | `200`: authenticated founder identity, workspace, project stats/list, activity, contact, and latest project timestamp. Missing/invalid token `401`; client `403`. |
| `GET /api/client/portal` | Any authenticated registered user | None | `200`: user, proposals/inquiries/projects for signed-in email, selected-project state/message, contact. Missing/invalid token `401`. |
| `GET /api/workspace/projects` | Founder | None | `200`: all workspace project records; `401`/`403` as above. |
| `POST /api/workspace/projects` | Founder | `{name, owner, progress?}` | `201`: created workspace project with timestamps and financial defaults; `401`/`403`, schema `422`. |
| `PATCH /api/workspace/projects/{project_id}` | Founder | `{progress, status?}` | `200`: updated project; missing project `404`; invalid stage transition `409`; `401`/`403` and schema `422`. |

`has_selected_project` is true when the user has a proposal or an accepted inquiry. Client portal proposals and inquiries are filtered by the signed-in user's email; project results are associated through client email or inquiry ID.

### AI/scoping endpoints (`app/routers/ai.py`)

| Method and path | Auth | Request | Response / statuses |
| --- | --- | --- | --- |
| `POST /api/ai/scope-proposal` | Public | `{service_category, budget_range, brief}` | `200`: brand, request summary, heuristic timeline, recommended stack, execution phases, WhatsApp contact; invalid model `422`. This is a rule-based response, not an external AI/model call. |
| `POST /api/ai/ask` | Public | `{question}` | `200`: rule-based matching response for founder/team, contact, projects, or fallback; invalid model `422`. |

## 6. Database Schema & Current State (`app/asvatech.sqlite3`)

### Physical tables

The inspected local file exists at `app/asvatech.sqlite3` and was 12,288 bytes at inspection time. It contains exactly two tables:

| Table | Columns | Purpose |
| --- | --- | --- |
| `app_state` | `id INTEGER PRIMARY KEY`, `payload TEXT NOT NULL` | One JSON-serialized application state snapshot, normally row `id=1`. |
| `audit_logs` | `id INTEGER PRIMARY KEY AUTOINCREMENT`, `actor_founder VARCHAR(320) NOT NULL`, `action VARCHAR(80) NOT NULL`, `entity_type VARCHAR(80) NOT NULL`, `entity_id VARCHAR(120) NOT NULL`, `timestamp VARCHAR(40) NOT NULL`, `details TEXT NOT NULL` | Separate append-style audit events; `details` is JSON text. |

These are the actual SQLite tables; users, proposals, inquiries, projects, team, OTPs, payments, and idempotency keys are not individual SQL tables. SQLAlchemy Core creates the tables at connection time. There is no migration framework in the declared dependencies.

The schema defines no entity-level foreign keys or relational constraints for projects/payments because those records live inside the JSON snapshot. Amounts are stored as numeric values without a currency-code column.

### State snapshot format in code

`app.store._state_payload()` currently serializes these top-level keys into `app_state.payload`:

`users`, `otps`, `projects`, `activity`, `proposals`, `inquiries`, `team`, `project_payments`, `idempotency`, `next_proposal_id`, `next_inquiry_id`, `next_project_id`, `next_team_id`, and `next_payment_id`.

The runtime store keeps those values in process-memory dictionaries/lists and rewrites the JSON snapshot on state changes. `reload_stores()` supports older snapshots by defaulting missing lists/counters, backfilling project timestamps/financial fields, and seeding the team list from `REAL_TEAM` if the persisted `team` key is missing.

### Observed local database snapshot

The figures below are aggregate counts from the local SQLite file as it existed during inspection. No user email addresses, password hashes, OTP values, tokens, notification details, or proposal contents are included.

| Item | Observed state |
| --- | ---: |
| SQLite tables | 2 (`app_state`, `audit_logs`) |
| `app_state` rows | 1 |
| `audit_logs` rows | 0 |
| Users | 4 (all have `account_type=founder`) |
| Projects | 4 (`in_progress`: 4) |
| Proposals | 1 (`received`: 1) |
| Activity entries | 4 |
| OTP records | 0 |
| Inquiries, team, payment, idempotency keys | No persisted key in this snapshot; loader defaults these to empty, and team falls back to the four seeded members in memory. |
| `next_proposal_id` | 2 |

**Snapshot/code discrepancy:** this local `app_state` JSON row contains only `activity`, `next_proposal_id`, `otps`, `projects`, `proposals`, and `users`. It predates the current full serializer fields for inquiries, team, payments, idempotency, and their counters. Because `reload_stores()` currently treats an existing row as initialized, this older snapshot is loaded with defaults rather than reset/reseeded wholesale. The current default contact metadata is source-backed by `app/seed_real.py`; the persisted payload is not a snapshot of that metadata.

The `users` objects include password hashes in the database. They are deliberately excluded from this document and should never be exposed through public API responses.

## 7. Completed Work, Verification & Next Steps

### Completed implementation visible in the repository

- Split founder and client account types, founder allowlist checks, token account claims, OTP verification, and founder-only password recovery.
- Added persistent SQLite state plus a separate SQL audit table.
- Added strict trimmed text validation and aliases for inquiry/proposal submissions, and made budgets optional.
- Added inquiry idempotency and per-IP rate limiting, notification delivery tracking/retry, inquiry-to-project conversion, project stage transitions, team administration, payment ledger, and dashboard summary.
- Added tests for health/CORS, seeded company/team/service data, founder login and client restrictions, OTP/reset flows, proposal/client portal behavior, persistence reload, inquiry idempotency/rate limit/notification state, admin lifecycle/ledger/audit, and malformed text values.

`tests/test_api.py` currently contains 12 test functions. The latest observed run during the preceding implementation work reported **12 passed**. The documentation task did not run a new test process. The prescribed command is:

```powershell
.\.venv\Scripts\pytest.exe -o cache_dir=$env:TEMP\pytest_cache -v
```

The prior run also reported a Starlette/httpx TestClient deprecation warning and a Windows pytest cache permission warning; neither failed the suite.

### Local development runtime

The source does not bind a host or port itself; those are Uvicorn CLI options. From the repository root, the requested local development address can be started with:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

`--reload` is a development-only file watcher and restarts the worker process after source changes. On Windows, run it from the repository root so the relative SQLite URL resolves to `app/asvatech.sqlite3`; avoid launching reload-enabled Uvicorn from an unguarded Python script. Startup lifespan reloads/initializes state each worker start. Production should use a process manager, a stable absolute `DATABASE_URL`, a private `AUTH_SECRET`, disabled dev OTP exposure, configured CORS/SMTP/Twilio, and a deliberate backup strategy.

### Recommended next engineering milestones (not currently implemented)

1. Add schema migrations and move high-value entities out of the single JSON state row into relational tables with indexes and constraints; migrate the current snapshot safely.
2. Add a durable notification job queue and delivery attempt history so retries survive process restarts and errors do not rely on in-process background tasks.
3. Strengthen auth lifecycle with rate limits for OTP/login, token revocation/rotation, client login, and production-grade secret management; replace the custom token format with a maintained standard implementation if required by deployment.
4. Add contract/OpenAPI checks and broader validation tests for all request schemas, including AI and auth models, whose current text fields do not use the shared `CleanStr` type.
5. Add production operational checks: database backup/restore, concurrency/load testing for JSON snapshot writes, and monitoring for failed notification delivery.

These are recommendations based on the current implementation's boundaries, not claims that the features already exist.
