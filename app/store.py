import json
import math
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path

from sqlalchemy import insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.database import app_state, audit_logs, get_engine
from app.seed_real import COMPANY_INFO, FOUNDER_EMAILS, REAL_TEAM, REAL_WORKSPACE_STATE, SEEDED_FOUNDER_PASSWORD
from app.security import hash_password
from app.config import settings

USERS_STORE: dict[str, dict] = {}
OTP_STORE: dict[str, dict] = {}
PROJECTS_STORE: list[dict] = []
ACTIVITY_STORE: list[str] = []
PROPOSALS_STORE: list[dict] = []
INQUIRIES_STORE: list[dict] = []
TEAM_STORE: list[dict] = []
PROJECT_PAYMENTS_STORE: list[dict] = []
IDEMPOTENCY_STORE: dict[str, dict] = {}
AUDIT_LOGS_STORE: list[dict] = []
NEXT_PROPOSAL_ID = 1
NEXT_INQUIRY_ID = 1
NEXT_PROJECT_ID = 1
NEXT_TEAM_ID = 1
NEXT_PAYMENT_ID = 1

_stores_initialized = False
_initialized_database_url: str | None = None
_store_lock = threading.RLock()
_write_lock_state = threading.local()


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Unsupported persistent value: {type(value).__name__}")


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return 0.0
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _record_list(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def _next_record_id(value: object, records: list[dict]) -> int:
    try:
        requested = max(int(value), 1)
    except (TypeError, ValueError):
        requested = 1
    greatest_existing = 0
    for record in records:
        try:
            greatest_existing = max(greatest_existing, int(record.get("id", 0)))
        except (TypeError, ValueError):
            continue
    return max(requested, greatest_existing + 1)


def _normalize_stored_email(value: object) -> str | None:
    if not isinstance(value, str):
        return value if value is None else None
    normalized = value.strip().lower()
    return normalized or None


def _recalculate_project_financials() -> bool:
    payments_by_project: dict[int, float] = {}
    for payment in PROJECT_PAYMENTS_STORE:
        try:
            project_id = int(payment.get("project_id"))
            amount = float(payment.get("amount", 0))
        except (TypeError, ValueError):
            continue
        if math.isfinite(amount):
            payments_by_project[project_id] = payments_by_project.get(project_id, 0.0) + max(amount, 0.0)

    changed = False
    for project in PROJECTS_STORE:
        try:
            project_id = int(project.get("id", 0))
        except (TypeError, ValueError):
            continue
        try:
            agreed_amount = float(project.get("agreed_amount", 0))
        except (TypeError, ValueError):
            agreed_amount = 0.0
        if not math.isfinite(agreed_amount):
            agreed_amount = 0.0
        agreed_amount = max(agreed_amount, 0.0)
        if project_id in payments_by_project:
            received_amount = payments_by_project[project_id]
        else:
            try:
                received_amount = max(float(project.get("received_amount", 0)), 0.0)
            except (TypeError, ValueError):
                received_amount = 0.0
            if not math.isfinite(received_amount):
                received_amount = 0.0
        values = {
            "agreed_amount": agreed_amount,
            "received_amount": received_amount,
            "pending_amount": max(agreed_amount - received_amount, 0.0),
            "payment_percentage": round(received_amount / agreed_amount * 100, 2) if agreed_amount else 0.0,
        }
        for key, value in values.items():
            if project.get(key) != value:
                project[key] = value
                changed = True
    return changed


def _state_payload() -> dict:
    return {
        "users": USERS_STORE,
        "otps": OTP_STORE,
        "projects": PROJECTS_STORE,
        "activity": ACTIVITY_STORE,
        "proposals": PROPOSALS_STORE,
        "inquiries": INQUIRIES_STORE,
        "team": TEAM_STORE,
        "project_payments": PROJECT_PAYMENTS_STORE,
        "idempotency": IDEMPOTENCY_STORE,
        "next_proposal_id": NEXT_PROPOSAL_ID,
        "next_inquiry_id": NEXT_INQUIRY_ID,
        "next_project_id": NEXT_PROJECT_ID,
        "next_team_id": NEXT_TEAM_ID,
        "next_payment_id": NEXT_PAYMENT_ID,
    }


@contextmanager
def _cross_process_write_lock():
    """Serialize snapshot writes across workers sharing the same database."""
    engine = get_engine()
    if engine.dialect.name == "postgresql":
        with engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 1095979609})
                yield
        return

    if engine.dialect.name == "sqlite":
        database = engine.url.database
        url_text = str(engine.url)
        if not database or database == ":memory:" or "mode=memory" in url_text:
            yield
            return
        if database.startswith("file:"):
            database = database[5:].split("?", 1)[0]
        lock_path = Path(database).expanduser().resolve().with_suffix(Path(database).suffix + ".write.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as lock_file:
            if lock_file.seek(0, 2) == 0:
                lock_file.write(b"\0")
                lock_file.flush()
            lock_file.seek(0)
            if os.name == "nt":
                import msvcrt

                while True:
                    try:
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        return

    yield


def synchronized_store_write(function):
    """Refresh and serialize a route's full read-modify-write operation."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        depth = getattr(_write_lock_state, "depth", 0)
        if depth:
            _write_lock_state.depth = depth + 1
            try:
                return function(*args, **kwargs)
            finally:
                _write_lock_state.depth = depth
        with _store_lock:
            with _cross_process_write_lock():
                reload_stores(sync_seeded_founders=False)
                _write_lock_state.depth = 1
                try:
                    return function(*args, **kwargs)
                finally:
                    _write_lock_state.depth = 0
    return wrapped


def save_stores() -> None:
    with _store_lock:
        _recalculate_project_financials()
        payload = json.dumps(
            _json_safe(_state_payload()),
            default=_json_default,
            separators=(",", ":"),
            allow_nan=False,
        )
        engine = get_engine()
        with engine.begin() as connection:
            if engine.dialect.name == "sqlite":
                statement = sqlite_insert(app_state).values(id=1, payload=payload)
                statement = statement.on_conflict_do_update(index_elements=[app_state.c.id], set_={"payload": payload})
                connection.execute(statement)
            elif engine.dialect.name == "postgresql":
                statement = postgres_insert(app_state).values(id=1, payload=payload)
                statement = statement.on_conflict_do_update(index_elements=[app_state.c.id], set_={"payload": payload})
                connection.execute(statement)
            else:
                exists = connection.execute(select(app_state.c.id).where(app_state.c.id == 1)).first()
                if exists:
                    connection.execute(update(app_state).where(app_state.c.id == 1).values(payload=payload))
                else:
                    connection.execute(insert(app_state).values(id=1, payload=payload))


def reload_stores(*, sync_seeded_founders: bool = True) -> bool:
    """Reload the durable snapshot, returning False if the database is empty."""
    global NEXT_PROPOSAL_ID, NEXT_INQUIRY_ID, NEXT_PROJECT_ID, NEXT_TEAM_ID, NEXT_PAYMENT_ID
    global _stores_initialized, _initialized_database_url
    with _store_lock:
        engine = get_engine()
        with engine.connect() as connection:
            row = connection.execute(select(app_state.c.payload).where(app_state.c.id == 1)).first()
        if row is None:
            _stores_initialized = False
            _initialized_database_url = None
            return False
        payload = json.loads(row.payload)
        if not isinstance(payload, dict):
            _stores_initialized = False
            _initialized_database_url = None
            raise ValueError("Persisted app_state payload must be a JSON object; refusing to seed over existing data")
        USERS_STORE.clear()
        users = payload.get("users", {})
        email_fields_changed = False
        if isinstance(users, dict):
            for raw_email, user in users.items():
                if not isinstance(user, dict):
                    continue
                email = str(raw_email).strip().lower()
                if user.get("email") != email:
                    user["email"] = email
                    email_fields_changed = True
                USERS_STORE[email] = user
        OTP_STORE.clear()
        otps = payload.get("otps", {})
        if isinstance(otps, dict):
            OTP_STORE.update({str(key): value for key, value in otps.items() if isinstance(value, dict)})
        for record in OTP_STORE.values():
            expiry = record.get("expires_at")
            if isinstance(expiry, str):
                record["expires_at"] = datetime.fromisoformat(expiry)
        PROJECTS_STORE[:] = _record_list(payload.get("projects"))
        ACTIVITY_STORE[:] = _string_list(payload.get("activity"))
        PROPOSALS_STORE[:] = _record_list(payload.get("proposals"))
        for proposal in PROPOSALS_STORE:
            for field in ("email", "work_email"):
                normalized = _normalize_stored_email(proposal.get(field))
                if proposal.get(field) != normalized:
                    proposal[field] = normalized
                    email_fields_changed = True
        for proposal in PROPOSALS_STORE:
            proposal.setdefault("updated_at", proposal.get("created_at"))
        INQUIRIES_STORE[:] = _record_list(payload.get("inquiries"))
        for inquiry in INQUIRIES_STORE:
            for field in ("email", "work_email"):
                normalized = _normalize_stored_email(inquiry.get(field))
                if inquiry.get(field) != normalized:
                    inquiry[field] = normalized
                    email_fields_changed = True
        for project in PROJECTS_STORE:
            for field in ("owner_founder", "client_email"):
                normalized = _normalize_stored_email(project.get(field))
                if project.get(field) != normalized:
                    project[field] = normalized
                    email_fields_changed = True
        TEAM_STORE[:] = _record_list(payload.get("team"))
        for member in TEAM_STORE:
            normalized = _normalize_stored_email(member.get("email"))
            if member.get("email") != normalized:
                member["email"] = normalized
                email_fields_changed = True
        PROJECT_PAYMENTS_STORE[:] = _record_list(payload.get("project_payments"))
        IDEMPOTENCY_STORE.clear()
        idempotency = payload.get("idempotency", {})
        if isinstance(idempotency, dict):
            IDEMPOTENCY_STORE.update({key: value for key, value in idempotency.items() if isinstance(value, dict)})
        NEXT_PROPOSAL_ID = _next_record_id(payload.get("next_proposal_id", 1), PROPOSALS_STORE)
        NEXT_INQUIRY_ID = _next_record_id(payload.get("next_inquiry_id", 1), INQUIRIES_STORE)
        NEXT_PROJECT_ID = _next_record_id(payload.get("next_project_id", 1), PROJECTS_STORE)
        NEXT_TEAM_ID = _next_record_id(payload.get("next_team_id", 1), TEAM_STORE)
        NEXT_PAYMENT_ID = _next_record_id(payload.get("next_payment_id", 1), PROJECT_PAYMENTS_STORE)
        if "team" not in payload:
            TEAM_STORE[:] = [{"id": i, **member} for i, member in enumerate(REAL_TEAM, start=1)]
            NEXT_TEAM_ID = len(TEAM_STORE) + 1
        for project in PROJECTS_STORE:
            project.setdefault("created_at", project.get("updated_at", REAL_WORKSPACE_STATE["updated_at"]))
            project.setdefault("updated_at", project["created_at"])
            project.setdefault("owner_founder", next((m["email"] for m in TEAM_STORE if m["name"] == project.get("owner")), FOUNDER_EMAILS[0]))
            project.setdefault("accepted_at", None)
            project.setdefault("start_date", None)
            project.setdefault("target_end_date", None)
            project.setdefault("agreed_amount", 0.0)
            project.setdefault("received_amount", 0.0)
            project.setdefault("pending_amount", 0.0)
        financials_changed = _recalculate_project_financials()
        founders_changed = _sync_seeded_founders() if sync_seeded_founders else False
        _stores_initialized = True
        _initialized_database_url = settings.database_url
        if founders_changed or email_fields_changed or financials_changed:
            save_stores()
        return True


def get_audit_logs() -> list[dict]:
    engine = get_engine()
    with engine.connect() as connection:
        rows = connection.execute(select(audit_logs).order_by(audit_logs.c.id)).mappings().all()
    events = []
    for row in rows:
        try:
            details = json.loads(row["details"])
        except (TypeError, ValueError):
            details = {}
        event = dict(row)
        timestamp = _valid_audit_timestamp(event.get("timestamp"))
        founder = str(event.get("actor_founder") or "")
        actor_name = str(event.get("actor_name") or "").strip() or _founder_display_name(founder)
        events.append({
            **event,
            "actor_name": actor_name,
            "actor": actor_name,
            "user_name": actor_name,
            "timestamp": timestamp,
            "created_at": timestamp,
            "details": details if isinstance(details, dict) else {},
        })
    return events


def _founder_display_name(email: str) -> str:
    normalized = email.strip().lower()
    user = USERS_STORE.get(normalized)
    if user and isinstance(user.get("full_name"), str) and user["full_name"].strip():
        return user["full_name"].strip()
    member = next((member for member in REAL_TEAM if member["email"].strip().lower() == normalized), None)
    if member and member.get("name"):
        return str(member["name"])
    return normalized or "System"


def _valid_audit_timestamp(value: object) -> str:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.isoformat()
        except ValueError:
            pass
    return datetime.now(timezone.utc).isoformat()


def record_audit(
    actor_founder: str,
    action: str,
    entity_type: str,
    entity_id: str | int,
    details: dict | None = None,
) -> dict:
    normalized_actor = actor_founder.strip().lower()
    actor_name = _founder_display_name(normalized_actor)
    timestamp = datetime.now(timezone.utc).isoformat()
    event = {
        "actor_founder": normalized_actor or "system",
        "actor_name": actor_name,
        "actor": actor_name,
        "user_name": actor_name,
        "action": action,
        "entity_type": entity_type,
        "entity_id": str(entity_id),
        "timestamp": timestamp,
        "created_at": timestamp,
        "details": details or {},
    }
    engine = get_engine()
    with engine.begin() as connection:
        result = connection.execute(
            insert(audit_logs).values(
                actor_founder=event["actor_founder"],
                actor_name=event["actor_name"],
                action=event["action"],
                entity_type=event["entity_type"],
                entity_id=event["entity_id"],
                timestamp=event["timestamp"],
                details=json.dumps(
                    _json_safe(event["details"]),
                    default=_json_default,
                    separators=(",", ":"),
                    allow_nan=False,
                ),
            )
        )
        event["id"] = result.inserted_primary_key[0]
    AUDIT_LOGS_STORE.append(event)
    save_stores()
    return event


def initialize_stores() -> None:
    """Load persisted data on startup, seeding only a new/empty database."""
    global _stores_initialized, _initialized_database_url
    with _store_lock:
        with _cross_process_write_lock():
            if _stores_initialized and _initialized_database_url == settings.database_url:
                if _sync_seeded_founders():
                    save_stores()
                return
            _stores_initialized = False
            if not reload_stores():
                reset_and_seed_stores()


def _sync_seeded_founders() -> bool:
    """Ensure founder records have valid password hashes and access flags."""
    changed = False
    replacement_hash: str | None = None
    members_by_email = {member["email"].strip().lower(): member for member in REAL_TEAM}
    for index, email in enumerate(FOUNDER_EMAILS, start=1):
        member = members_by_email[email]
        user = USERS_STORE.get(email)
        if user is None:
            user = {
                "id": index,
                "full_name": member["name"],
                "email": email,
                "role": member["role"],
                "founder_role": member["founder_role"],
                "workspace": COMPANY_INFO["brand_name"],
            }
            USERS_STORE[email] = user
            changed = True
        stored_hash = user.get("password_hash")
        valid_hash = False
        if isinstance(stored_hash, str):
            try:
                salt, digest = stored_hash.split("$", 1)
                bytes.fromhex(salt)
                bytes.fromhex(digest)
                valid_hash = len(salt) == 32 and len(digest) == 64
            except ValueError:
                pass
        if not valid_hash:
            if replacement_hash is None:
                replacement_hash = hash_password(SEEDED_FOUNDER_PASSWORD)
            user["password_hash"] = replacement_hash
            changed = True
        if user.get("account_type") != "founder":
            user["account_type"] = "founder"
            changed = True
        if user.get("is_verified") is not True:
            user["is_verified"] = True
            changed = True
    return changed


def reset_and_seed_stores() -> None:
    global NEXT_PROPOSAL_ID, NEXT_INQUIRY_ID, NEXT_PROJECT_ID, NEXT_TEAM_ID, NEXT_PAYMENT_ID
    global _stores_initialized, _initialized_database_url

    USERS_STORE.clear()
    OTP_STORE.clear()
    PROJECTS_STORE.clear()
    ACTIVITY_STORE.clear()
    PROPOSALS_STORE.clear()
    INQUIRIES_STORE.clear()
    TEAM_STORE.clear()
    PROJECT_PAYMENTS_STORE.clear()
    IDEMPOTENCY_STORE.clear()
    AUDIT_LOGS_STORE[:] = get_audit_logs()
    NEXT_PROPOSAL_ID = NEXT_INQUIRY_ID = NEXT_PAYMENT_ID = 1
    NEXT_PROJECT_ID = NEXT_TEAM_ID = 1

    default_password_hash = hash_password(SEEDED_FOUNDER_PASSWORD)
    for member_id, member in enumerate(REAL_TEAM, start=1):
        email = member["email"].strip().lower()
        USERS_STORE[email] = {
            "id": member_id,
            "full_name": member["name"],
            "email": email,
            "password_hash": default_password_hash,
            "role": member["role"],
            "founder_role": member["founder_role"],
            "account_type": "founder",
            "workspace": COMPANY_INFO["brand_name"],
            "is_verified": True,
        }
        TEAM_STORE.append({"id": member_id, **member})
    NEXT_TEAM_ID = len(TEAM_STORE) + 1

    seeded_at = REAL_WORKSPACE_STATE["updated_at"]
    for project_id, project in enumerate(REAL_WORKSPACE_STATE["active_projects"], start=1):
        PROJECTS_STORE.append({
            "id": project_id,
            "name": project["name"],
            "owner": project["owner"],
            "owner_founder": next((m["email"] for m in TEAM_STORE if m["name"] == project["owner"]), FOUNDER_EMAILS[0]),
            "progress": project["progress"],
            "status": "completed" if project["progress"] >= 100 else "in_progress",
            "created_at": seeded_at,
            "updated_at": seeded_at,
            "accepted_at": None,
            "start_date": None,
            "target_end_date": None,
            "agreed_amount": 0.0,
            "received_amount": 0.0,
            "pending_amount": 0.0,
        })
    NEXT_PROJECT_ID = len(PROJECTS_STORE) + 1

    ACTIVITY_STORE.extend([
        "Abhay Rajesh Patle initialized FastAPI auth & workspace APIs",
        "Shubham Sharnagate mapped client & partnership pipeline",
        "Aniket Patil aligned UI/UX & OTP auth screens",
        "Vedant S. Kharabe structured QA & operational checklists",
    ])
    _stores_initialized = True
    _initialized_database_url = settings.database_url
    save_stores()
