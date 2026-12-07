from datetime import date, datetime, timezone
from email.message import EmailMessage
from math import isfinite
import smtplib

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from pydantic import AliasChoices, BaseModel, ConfigDict, EmailStr, Field, field_validator

from app import store
from app.config import settings
from app.email_utils import normalize_email_input
from app.routers.auth import ProfileUpdateRequest, require_founder, update_me
from app.seed_real import FOUNDER_EMAILS, REAL_TEAM
from app.store import (
    INQUIRIES_STORE,
    PROJECTS_STORE,
    PROJECT_PAYMENTS_STORE,
    TEAM_STORE,
    get_audit_logs,
    record_audit,
    save_stores,
)
from app.validation import CleanStr, normalize_project_lifecycle

router = APIRouter(prefix="/api/admin", tags=["Founder Admin"])


class InquiryStatusUpdate(BaseModel):
    status: CleanStr = Field(pattern="^(new|approved|contacted|accepted|cancelled)$")
    owner_founder: EmailStr | None = Field(
        default=None,
        validation_alias=AliasChoices("owner_founder", "founder_email", "assigned_founder"),
    )
    start_date: date | None = None
    target_end_date: date | None = None

    @field_validator("status", mode="before")
    @classmethod
    def normalize_inquiry_status(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("owner_founder", mode="before")
    @classmethod
    def blank_owner_is_unassigned(cls, value):
        return normalize_email_input(value)

    @field_validator("start_date", "target_end_date", mode="before")
    @classmethod
    def blank_dates_are_unset(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class InquiryFollowUpCreate(BaseModel):
    note: CleanStr = Field(
        min_length=1,
        max_length=2000,
        validation_alias=AliasChoices("note", "description", "message", "follow_up"),
    )
    scheduled_at: datetime | None = None
    channel: CleanStr | None = Field(default=None, max_length=40)
    model_config = ConfigDict(extra="allow")

    @field_validator("scheduled_at", mode="before")
    @classmethod
    def blank_schedule_is_unset(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class InquiryConvertRequest(BaseModel):
    owner_founder: EmailStr | None = Field(
        default=None,
        validation_alias=AliasChoices("owner_founder", "founder_email", "assigned_founder"),
    )
    start_date: date | None = None
    target_end_date: date | None = None

    @field_validator("owner_founder", mode="before")
    @classmethod
    def blank_owner_is_unassigned(cls, value):
        return normalize_email_input(value)

    @field_validator("start_date", "target_end_date", mode="before")
    @classmethod
    def blank_dates_are_unset(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class ProjectPaymentCreate(BaseModel):
    amount: float = Field(gt=0)
    payment_date: date = Field(validation_alias=AliasChoices("payment_date", "date"))
    mode: CleanStr = Field(min_length=2, max_length=40)
    founder: EmailStr | None = Field(default=None, validation_alias=AliasChoices("founder", "founder_email"))
    note: CleanStr | None = Field(default="", max_length=500)

    @field_validator("founder", mode="before")
    @classmethod
    def normalize_payment_founder(cls, value):
        return normalize_email_input(value)

    @field_validator("note", mode="before")
    @classmethod
    def normalize_payment_note(cls, value):
        return "" if value is None else value

    @field_validator("amount")
    @classmethod
    def amount_must_be_finite(cls, value: float) -> float:
        if not isfinite(value):
            raise ValueError("Payment amount must be finite")
        return value


class ProjectAssignmentResponse(BaseModel):
    status: CleanStr = Field(pattern="^(accepted|rejected|accept|reject)$")

    @field_validator("status", mode="before")
    @classmethod
    def normalize_assignment_response(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


class AdminProjectCreate(BaseModel):
    name: CleanStr = Field(
        min_length=2,
        max_length=160,
        validation_alias=AliasChoices("name", "project_name"),
    )
    client_name: CleanStr | None = Field(
        default=None,
        min_length=2,
        max_length=120,
        validation_alias=AliasChoices("client_name", "customer_name"),
    )
    client_email: EmailStr | None = Field(
        default=None,
        validation_alias=AliasChoices("client_email", "client_work_email"),
    )
    owner_founder: EmailStr | None = Field(
        default=None,
        validation_alias=AliasChoices("owner_founder", "founder_email", "assigned_founder", "owner"),
    )
    status: CleanStr = Field(
        default="beginning",
        pattern="^(beginning|in_progress|completed)$",
        validation_alias=AliasChoices("status", "lifecycle", "stage", "lifecycle_stage"),
    )
    agreed_amount: float = Field(default=0, ge=0)
    start_date: date | None = None
    target_end_date: date | None = None
    payments: list[ProjectPaymentCreate] = Field(
        default_factory=list,
        validation_alias=AliasChoices("payments", "ledger", "ledger_entries"),
    )

    @field_validator("owner_founder", mode="before")
    @classmethod
    def blank_owner_is_unassigned(cls, value):
        return normalize_email_input(value)

    @field_validator("client_email", mode="before")
    @classmethod
    def normalize_client_email(cls, value):
        return normalize_email_input(value)

    @field_validator("status", mode="before")
    @classmethod
    def normalize_project_status(cls, value):
        return normalize_project_lifecycle(value)

    @field_validator("agreed_amount")
    @classmethod
    def agreed_amount_must_be_finite(cls, value: float) -> float:
        if not isfinite(value):
            raise ValueError("Agreed amount must be finite")
        return value

    @field_validator("start_date", "target_end_date", mode="before")
    @classmethod
    def blank_dates_are_unset(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class AdminProjectUpdate(BaseModel):
    name: CleanStr | None = Field(
        default=None,
        min_length=2,
        max_length=160,
        validation_alias=AliasChoices("name", "project_name"),
    )
    client_name: CleanStr | None = Field(
        default=None,
        min_length=2,
        max_length=120,
        validation_alias=AliasChoices("client_name", "customer_name"),
    )
    client_email: EmailStr | None = Field(
        default=None,
        validation_alias=AliasChoices("client_email", "client_work_email"),
    )
    owner_founder: EmailStr | None = Field(
        default=None,
        validation_alias=AliasChoices("owner_founder", "founder_email", "assigned_founder", "owner"),
    )
    status: CleanStr | None = Field(
        default=None,
        pattern="^(beginning|in_progress|completed)$",
        validation_alias=AliasChoices("status", "lifecycle", "stage", "lifecycle_stage"),
    )
    agreed_amount: float | None = Field(default=None, ge=0)
    start_date: date | None = None
    target_end_date: date | None = None

    @field_validator("owner_founder", mode="before")
    @classmethod
    def blank_owner_is_unassigned(cls, value):
        return normalize_email_input(value)

    @field_validator("client_email", mode="before")
    @classmethod
    def normalize_client_email(cls, value):
        return normalize_email_input(value)

    @field_validator("status", mode="before")
    @classmethod
    def normalize_project_status(cls, value):
        return normalize_project_lifecycle(value)

    @field_validator("agreed_amount")
    @classmethod
    def agreed_amount_must_be_finite(cls, value: float | None) -> float | None:
        if value is not None and not isfinite(value):
            raise ValueError("Agreed amount must be finite")
        return value

    @field_validator("start_date", "target_end_date", mode="before")
    @classmethod
    def blank_dates_are_unset(cls, value):
        return None if isinstance(value, str) and not value.strip() else value


class TeamCreate(BaseModel):
    name: CleanStr = Field(min_length=2, max_length=120)
    founder_role: CleanStr = Field(min_length=2, max_length=120)
    responsibilities: list[CleanStr] = Field(default_factory=list)
    role: CleanStr = Field(min_length=2, max_length=160)
    email: EmailStr | None = None
    linkedin: CleanStr = ""
    github: CleanStr = ""
    portfolio: CleanStr = ""
    skills: list[CleanStr] = Field(default_factory=list)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_team_email(cls, value):
        return normalize_email_input(value)


class TeamUpdate(BaseModel):
    name: CleanStr | None = Field(default=None, min_length=2, max_length=120)
    founder_role: CleanStr | None = Field(default=None, min_length=2, max_length=120)
    responsibilities: list[CleanStr] | None = None
    role: CleanStr | None = Field(default=None, min_length=2, max_length=160)
    email: EmailStr | None = None
    linkedin: CleanStr | None = None
    github: CleanStr | None = None
    portfolio: CleanStr | None = None
    skills: list[CleanStr] | None = None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_team_email(cls, value):
        return normalize_email_input(value)


def _validate_owner(email: str) -> str:
    normalized = email.strip().lower()
    if normalized not in FOUNDER_EMAILS:
        raise HTTPException(status_code=422, detail="Project owner must be an AsvaTech founder")
    return normalized


def _owner_name(email: str) -> str:
    normalized = email.strip().lower()
    return next(
        (str(founder["name"]).strip() for founder in REAL_TEAM
         if str(founder.get("email") or "").strip().lower() == normalized),
        normalized,
    )


def _project(project_id: int) -> dict:
    project = next((item for item in PROJECTS_STORE if item["id"] == project_id), None)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


def _audit(actor: dict, action: str, entity_type: str, entity_id: int | str, details: dict | None = None) -> dict:
    return record_audit(actor["email"], action, entity_type, entity_id, details)


def _create_payment_record(
    project_id: int,
    payload: ProjectPaymentCreate,
    actor: dict,
    created_at: str,
) -> dict:
    payment_id = store.NEXT_PAYMENT_ID
    founder = _validate_owner(str(payload.founder or actor["email"]))
    receipt_reference = f"ASVA-PAY-{payment_id:06d}"
    payment_date = payload.payment_date.isoformat()
    record = {
        "id": payment_id,
        "receipt_reference": receipt_reference,
        "receipt_id": receipt_reference,
        "project_id": project_id,
        "amount": float(payload.amount),
        "payment_date": payment_date,
        "date": payment_date,
        "mode": payload.mode,
        "founder": founder,
        "founder_name": _owner_name(founder),
        "note": payload.note or "",
        "recorded_by": actor["email"].strip().lower(),
        "created_at": created_at,
    }
    store.NEXT_PAYMENT_ID += 1
    return record


def _dispatch_project_assignment_email(project_id: int) -> None:
    project = next((item for item in PROJECTS_STORE if item.get("id") == project_id), None)
    if project is None:
        return
    notification = project.get("notifications", {}).get("assignment_email", {})
    try:
        if not all((settings.smtp_host, settings.smtp_from_email)):
            raise RuntimeError("Email delivery is not configured (SMTP_HOST and SMTP_FROM_EMAIL are required).")
        recipients = list(dict.fromkeys(notification.get("payload", {}).get("recipients", [])))
        if not recipients:
            notification.update({"status": "skipped", "error_message": "No email recipients are available."})
        else:
            message = EmailMessage()
            message["Subject"] = f"Project assignment: {project.get('name', 'Project')}"
            message["From"] = settings.smtp_from_email
            message["To"] = ", ".join(recipients)
            message.set_content(
                f"Project: {project.get('name', 'Project')}\n"
                f"Assigned founder: {project.get('owner_founder', '')}\n"
                f"Client: {project.get('client_name') or 'Not provided'}\n"
                f"Assignment status: {project.get('assignment_status', 'pending')}"
            )
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
                smtp.starttls()
                if settings.smtp_username:
                    smtp.login(settings.smtp_username, settings.smtp_password)
                smtp.send_message(message, to_addrs=recipients)
            notification.update({"status": "sent", "error_message": None})
    except Exception as exc:
        notification.update({"status": "failed", "error_message": str(exc)[:500]})
    notification["updated_at"] = datetime.now(timezone.utc).isoformat()
    project["updated_at"] = notification["updated_at"]
    save_stores()


def _queue_project_assignment_notifications(project: dict) -> None:
    now = datetime.now(timezone.utc).isoformat()
    recipients = list(dict.fromkeys(["asvatech4@gmail.com", project.get("owner_founder", "")]))
    recipients = [email for email in recipients if email]
    project["assignment_status"] = "pending"
    project["notifications"] = {
        "assignment_email": {
            "status": "queued",
            "error_message": None,
            "updated_at": now,
            "payload": {"recipients": recipients, "project_id": project.get("id")},
        },
        "assignment_whatsapp": {
            "status": "skipped",
            "error_message": "No WhatsApp number is available for the assigned founder.",
            "updated_at": now,
            "payload": {"recipients": recipients, "project_id": project.get("id")},
        },
    }


def _records(value: object) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [_json_safe(item) for item in value if isinstance(item, dict)]


def _json_safe(value):
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if isfinite(value) else 0.0
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _amount(value: object) -> float:
    try:
        amount = float(value)
        return amount if isfinite(amount) else 0.0
    except (TypeError, ValueError):
        return 0.0


def _safe_int(value: object, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _iso_timestamp(value: object) -> str:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.isoformat()
        except ValueError:
            pass
    return datetime.now(timezone.utc).isoformat()


def _inquiry_records(value: object) -> list[dict]:
    records = []
    for raw in _records(value):
        item = raw
        record_id = _safe_int(item.get("id"))
        if record_id <= 0:
            continue
        name = _text(item.get("name")) or _text(item.get("full_name"))
        email = (_text(item.get("email")) or _text(item.get("work_email"))).strip().lower()
        phone = _text(item.get("phone")) or _text(item.get("whatsapp")) or _text(item.get("whatsapp_number"))
        project_type = _text(item.get("service_category")) or _text(item.get("project_type"))
        brief = item.get("brief", item.get("description", item.get("project_description", item.get("message", ""))))
        status_value = item.get("status")
        notifications = item.get("notifications")
        notifications = notifications if isinstance(notifications, dict) else {}
        clean_notifications = {}
        for channel in ("email", "whatsapp"):
            delivery = notifications.get(channel)
            delivery = delivery if isinstance(delivery, dict) else {}
            delivery_status = delivery.get("status")
            clean_notifications[channel] = {
            "status": delivery_status if isinstance(delivery_status, str) and delivery_status in {"queued", "sent", "failed", "skipped"} else "queued",
                "error_message": str(delivery["error_message"]) if delivery.get("error_message") else None,
                "updated_at": _text(delivery.get("updated_at")),
            }
        records.append({
            **item,
            "id": record_id,
            "reference_code": _text(item.get("reference_code")),
            "name": name,
            "full_name": name,
            "email": email,
            "work_email": email,
            "phone": phone,
            "whatsapp": phone,
            "whatsapp_number": phone,
            "service_category": project_type,
            "project_type": project_type,
            "brief": brief if isinstance(brief, (str, type(None))) else "",
            "description": brief if isinstance(brief, (str, type(None))) else "",
            "project_description": brief if isinstance(brief, (str, type(None))) else "",
            "budget_range": _optional_text(item.get("budget_range", item.get("budget"))),
            "budget": _optional_text(item.get("budget", item.get("budget_range"))),
            "timeline": _optional_text(item.get("timeline", item.get("preferred_timeline"))),
            "preferred_timeline": _optional_text(item.get("preferred_timeline", item.get("timeline"))),
            "status": status_value if isinstance(status_value, str) and status_value in {"new", "approved", "contacted", "accepted", "cancelled"} else "new",
            "created_at": _text(item.get("created_at")),
            "updated_at": _text(item.get("updated_at")),
            "notifications": clean_notifications,
        })
    return records


def _project_records(value: object) -> list[dict]:
    records = []
    for item in _records(value):
        record_id = _safe_int(item.get("id"))
        if record_id <= 0:
            continue
        project_status = normalize_project_lifecycle(item.get("status"))
        agreed_amount = max(_amount(item.get("agreed_amount")), 0)
        ledger_payments = [payment for payment in PROJECT_PAYMENTS_STORE if payment.get("project_id") == record_id]
        received_amount = sum(max(_amount(payment.get("amount")), 0) for payment in ledger_payments)
        raw_owner = (
            item.get("owner_founder")
            or item.get("founder_email")
            or item.get("assigned_founder")
            or item.get("owner")
        )
        normalized_owner = normalize_email_input(raw_owner)
        owner_founder = str(normalized_owner or "").strip().lower()
        owner_name = _owner_name(owner_founder) if owner_founder in FOUNDER_EMAILS else _text(item.get("owner"))
        project = {
            **item,
            "id": record_id,
            "name": _text(item.get("name")),
            "owner_founder": owner_founder,
            "owner": owner_name,
            "client_name": _text(item.get("client_name")),
            "client_email": _text(item.get("client_email")).strip().lower(),
            "status": project_status if isinstance(project_status, str) and project_status in {"beginning", "in_progress", "completed"} else "beginning",
            "progress": min(max(_safe_int(item.get("progress")), 0), 100),
            "agreed_amount": agreed_amount,
            "received_amount": received_amount,
            "pending_amount": max(agreed_amount - received_amount, 0),
            "payment_percentage": round(received_amount / agreed_amount * 100, 2) if agreed_amount else 0,
            "assignment_status": item.get("assignment_status", "pending"),
            "created_at": _text(item.get("created_at")),
            "updated_at": _text(item.get("updated_at")),
        }
        records.append(project)
    return records


def _audit_records(value: object) -> list[dict]:
    events = []
    for item in _records(value):
        event_id = _safe_int(item.get("id"))
        if event_id <= 0:
            continue
        details = item.get("details")
        actor_founder = _text(item.get("actor_founder"))
        actor_name = _text(item.get("actor_name")) or _text(item.get("user_name")) or actor_founder or "System"
        timestamp = _iso_timestamp(item.get("timestamp") or item.get("created_at"))
        events.append({
            **item,
            "id": event_id,
            "actor_founder": actor_founder,
            "actor_name": actor_name,
            "actor": actor_name,
            "user_name": actor_name,
            "action": _text(item.get("action")),
            "entity_type": _text(item.get("entity_type")),
            "entity_id": _text(item.get("entity_id")),
            "timestamp": timestamp,
            "created_at": timestamp,
            "details": details if isinstance(details, dict) else {},
        })
    return events


def _project_payments(project_id: int) -> list[dict]:
    return [
        _json_safe(payment)
        for payment in PROJECT_PAYMENTS_STORE
        if _safe_int(payment.get("project_id")) == project_id
    ]


@router.get("/audit-logs")
def list_audit_logs(actor: dict = Depends(require_founder)):
    return _audit_records(get_audit_logs())


@router.get("/inquiries")
def list_inquiries(actor: dict = Depends(require_founder)):
    return _inquiry_records(INQUIRIES_STORE)


@router.get("/founders")
def list_founders(actor: dict = Depends(require_founder)):
    return [
        {
            "name": founder.get("name") or "",
            "full_name": founder.get("name") or "",
            "email": str(founder.get("email") or "").strip().lower(),
            "founder_role": founder.get("founder_role") or "",
            "role": founder.get("role") or "",
        }
        for founder in REAL_TEAM
        if founder.get("name") and founder.get("email")
    ]


@router.patch("/inquiries/{inquiry_id}")
@router.patch("/inquiries/{inquiry_id}/status")
def transition_inquiry(
    inquiry_id: int,
    payload: InquiryStatusUpdate,
    background_tasks: BackgroundTasks,
    actor: dict = Depends(require_founder),
):
    inquiry = next((item for item in INQUIRIES_STORE if item["id"] == inquiry_id), None)
    if inquiry is None:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    allowed = {
        "new": {"approved", "cancelled"},
        "approved": {"contacted", "cancelled"},
        "contacted": {"accepted", "cancelled"},
        "accepted": set(),
        "cancelled": set(),
    }
    next_status = payload.status
    if next_status == inquiry.get("status"):
        return inquiry
    if next_status not in allowed.get(inquiry["status"], set()):
        raise HTTPException(status_code=409, detail=f"Invalid inquiry transition: {inquiry['status']} -> {next_status}")

    now = datetime.now(timezone.utc).isoformat()
    old_status = inquiry["status"]
    inquiry["status"] = next_status
    inquiry["updated_at"] = now
    if next_status == "accepted":
        owner = _validate_owner(str(payload.owner_founder or actor["email"]))
        project = {
            "id": store.NEXT_PROJECT_ID,
            "name": inquiry["service_category"],
            "inquiry_id": inquiry_id,
            "inquiry_reference": inquiry["reference_code"],
            "client_name": inquiry["name"],
            "client_email": inquiry["email"],
            "owner_founder": owner,
            "status": "beginning",
            "progress": 0,
            "agreed_amount": 0.0,
            "received_amount": 0.0,
            "pending_amount": 0.0,
            "accepted_at": now,
            "start_date": payload.start_date.isoformat() if payload.start_date else None,
            "target_end_date": payload.target_end_date.isoformat() if payload.target_end_date else None,
            "created_at": now,
            "updated_at": now,
        }
        _queue_project_assignment_notifications(project)
        PROJECTS_STORE.append(project)
        inquiry["accepted_at"] = now
        inquiry["project_id"] = project["id"]
        store.NEXT_PROJECT_ID += 1
        save_stores()
        background_tasks.add_task(_dispatch_project_assignment_email, project["id"])
        _audit(actor, "inquiry.accepted_project_created", "project", project["id"], {"inquiry_id": inquiry_id})
    save_stores()
    _audit(actor, f"inquiry.{next_status}", "inquiry", inquiry_id, {"from": old_status, "to": next_status})
    return inquiry


@router.post("/inquiries/{inquiry_id}/follow-ups", status_code=status.HTTP_201_CREATED)
def create_inquiry_follow_up(
    inquiry_id: int,
    payload: InquiryFollowUpCreate,
    background_tasks: BackgroundTasks,
    actor: dict = Depends(require_founder),
):
    inquiry = next((item for item in INQUIRIES_STORE if item["id"] == inquiry_id), None)
    if inquiry is None:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    now = datetime.now(timezone.utc).isoformat()
    note = payload.note
    follow_up = {
        **payload.model_dump(mode="json"),
        "id": len(inquiry.setdefault("follow_ups", [])) + 1,
        "created_at": now,
        "created_by": actor["email"],
        "created_by_name": actor.get("full_name") or actor["email"],
    }
    follow_up_message = f"AsvaTech follow-up for inquiry {inquiry.get('reference_code', inquiry_id)}: {note}"
    follow_up["notifications"] = {
        "email": {
            "status": "queued" if inquiry.get("email") else "skipped",
            "error_message": None if inquiry.get("email") else "Inquiry has no email address.",
            "updated_at": now,
            "payload": {"recipient": inquiry.get("email"), "message": follow_up_message},
        },
        "whatsapp": {
            "status": "queued" if inquiry.get("phone") else "skipped",
            "error_message": None if inquiry.get("phone") else "Inquiry has no WhatsApp number.",
            "updated_at": now,
            "payload": {"recipient": inquiry.get("phone"), "message": follow_up_message},
        },
    }
    inquiry["follow_ups"].append(follow_up)
    inquiry["updated_at"] = now
    save_stores()
    _audit(actor, "inquiry.follow_up_created", "inquiry", inquiry_id, {"follow_up_id": follow_up["id"]})
    from app.routers.inquiries import dispatch_inquiry_follow_up_notifications
    background_tasks.add_task(dispatch_inquiry_follow_up_notifications, inquiry_id, follow_up["id"])
    return follow_up


def _retry_inquiry_notifications(
    inquiry_id: int,
    background_tasks: BackgroundTasks,
    actor: dict = Depends(require_founder),
    channel: str | None = None,
):
    inquiry = next((item for item in INQUIRIES_STORE if item["id"] == inquiry_id), None)
    if inquiry is None:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    now = datetime.now(timezone.utc).isoformat()
    if channel is not None and channel not in inquiry["notifications"]:
        raise HTTPException(status_code=422, detail="Notification channel must be email or whatsapp")
    channels = [channel] if channel else list(inquiry["notifications"])
    for notification_channel in channels:
        delivery = inquiry["notifications"][notification_channel]
        delivery.update({"status": "queued", "error_message": None, "updated_at": now})
    inquiry["updated_at"] = now
    save_stores()
    _audit(
        actor,
        "inquiry.notifications_retried",
        "inquiry",
        inquiry_id,
        {"channel": channel} if channel else None,
    )
    from app.routers.inquiries import dispatch_inquiry_notifications
    background_tasks.add_task(dispatch_inquiry_notifications, inquiry_id, channels)
    return {"inquiry_id": inquiry_id, "status": "queued", "channels": channels, "message": "Notification retry queued."}


@router.post("/inquiries/{inquiry_id}/retry-notifications", status_code=status.HTTP_202_ACCEPTED)
def retry_inquiry_notifications(
    inquiry_id: int,
    background_tasks: BackgroundTasks,
    actor: dict = Depends(require_founder),
):
    return _retry_inquiry_notifications(inquiry_id, background_tasks, actor)


@router.post("/inquiries/{inquiry_id}/alerts/{channel}/retry", status_code=status.HTTP_202_ACCEPTED)
def retry_inquiry_alert(
    inquiry_id: int,
    channel: str,
    background_tasks: BackgroundTasks,
    actor: dict = Depends(require_founder),
):
    return _retry_inquiry_notifications(inquiry_id, background_tasks, actor, channel)


@router.post("/inquiries/{inquiry_id}/convert", status_code=status.HTTP_201_CREATED)
def convert_inquiry(
    inquiry_id: int,
    background_tasks: BackgroundTasks,
    payload: InquiryConvertRequest | None = None,
    actor: dict = Depends(require_founder),
):
    inquiry = next((item for item in INQUIRIES_STORE if item["id"] == inquiry_id), None)
    if inquiry is None:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry["status"] in {"accepted", "cancelled"}:
        raise HTTPException(status_code=409, detail=f"Inquiry cannot be converted from status: {inquiry['status']}")
    payload = payload or InquiryConvertRequest()
    owner = _validate_owner(str(payload.owner_founder or actor["email"]))
    now = datetime.now(timezone.utc).isoformat()
    old_status = inquiry["status"]
    project = {
        "id": store.NEXT_PROJECT_ID,
        "name": inquiry["service_category"],
        "inquiry_id": inquiry_id,
        "inquiry_reference": inquiry["reference_code"],
        "client_name": inquiry["name"],
        "client_email": inquiry["email"],
        "owner_founder": owner,
        "status": "beginning",
        "progress": 0,
        "agreed_amount": 0.0,
        "received_amount": 0.0,
        "pending_amount": 0.0,
        "accepted_at": now,
        "start_date": payload.start_date.isoformat() if payload.start_date else None,
        "target_end_date": payload.target_end_date.isoformat() if payload.target_end_date else None,
        "created_at": now,
        "updated_at": now,
    }
    _queue_project_assignment_notifications(project)
    PROJECTS_STORE.append(project)
    store.NEXT_PROJECT_ID += 1
    inquiry.update({"status": "accepted", "accepted_at": now, "project_id": project["id"], "updated_at": now})
    save_stores()
    background_tasks.add_task(_dispatch_project_assignment_email, project["id"])
    _audit(actor, "inquiry.accepted_project_created", "project", project["id"], {"inquiry_id": inquiry_id})
    _audit(actor, "inquiry.converted", "inquiry", inquiry_id, {"from": old_status, "project_id": project["id"]})
    return {"inquiry": inquiry, "project": project}


@router.get("/projects")
def list_projects(actor: dict = Depends(require_founder)):
    return _project_records(PROJECTS_STORE)


@router.post("/projects", status_code=status.HTTP_201_CREATED)
def create_project(
    payload: AdminProjectCreate,
    background_tasks: BackgroundTasks,
    actor: dict = Depends(require_founder),
):
    now = datetime.now(timezone.utc).isoformat()
    project_data = payload.model_dump(mode="json")
    project_data.pop("payments", None)
    project_data["owner_founder"] = _validate_owner(str(project_data.get("owner_founder") or actor["email"]))
    project_data["owner"] = _owner_name(project_data["owner_founder"])
    progress_by_status = {"beginning": 0, "in_progress": 10, "completed": 100}
    ledger = []
    for entry in payload.payments:
        payment = _create_payment_record(store.NEXT_PROJECT_ID, entry, actor, now)
        ledger.append(payment)
        PROJECT_PAYMENTS_STORE.append(payment)
    received_amount = sum(max(_amount(payment.get("amount")), 0) for payment in ledger)
    agreed_amount = max(_amount(project_data.get("agreed_amount")), 0)
    project = {
        "id": store.NEXT_PROJECT_ID,
        **project_data,
        "progress": progress_by_status[payload.status],
        "received_amount": received_amount,
        "pending_amount": max(agreed_amount - received_amount, 0),
        "accepted_at": now,
        "created_at": now,
        "updated_at": now,
    }
    _queue_project_assignment_notifications(project)
    PROJECTS_STORE.append(project)
    store.NEXT_PROJECT_ID += 1
    save_stores()
    _audit(actor, "project.created", "project", project["id"], {"name": project["name"]})
    for payment in ledger:
        _audit(actor, "project.payment_recorded", "project_payment", payment["id"], {
            "project_id": project["id"],
            "amount": payment["amount"],
            "receipt_reference": payment["receipt_reference"],
            "founder": payment["founder"],
        })
    background_tasks.add_task(_dispatch_project_assignment_email, project["id"])
    serialized = _project_records([project])[0]
    return {**serialized, "payments": _project_payments(project["id"])}


@router.get("/projects/{project_id}")
def get_project(project_id: int, actor: dict = Depends(require_founder)):
    project = _project(project_id)
    serialized = _project_records([project])[0]
    return {**serialized, "payments": _project_payments(project_id)}


@router.patch("/projects/{project_id}")
def update_project(
    project_id: int,
    payload: AdminProjectUpdate,
    background_tasks: BackgroundTasks,
    actor: dict = Depends(require_founder),
):
    project = _project(project_id)
    changes = payload.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    reassigned = bool(changes.get("owner_founder") and changes.get("owner_founder") != project.get("owner_founder"))
    if changes.get("owner_founder"):
        changes["owner_founder"] = _validate_owner(str(changes["owner_founder"]))
        changes["owner"] = _owner_name(changes["owner_founder"])
    if "status" in changes:
        current_status = normalize_project_lifecycle(project.get("status"))
        valid = {"beginning": {"in_progress"}, "in_progress": {"completed"}, "completed": set()}
        if changes["status"] != current_status and changes["status"] not in valid.get(current_status, set()):
            raise HTTPException(status_code=409, detail=f"Invalid project transition: {current_status} -> {changes['status']}")
        if changes["status"] == "completed":
            changes["progress"] = 100
        elif changes["status"] == "in_progress":
            changes["progress"] = max(_safe_int(project.get("progress")), 10)
        elif changes["status"] == "beginning":
            changes["progress"] = 0
    old = {key: project.get(key) for key in changes}
    project.update(changes)
    if reassigned:
        _queue_project_assignment_notifications(project)
    project["updated_at"] = datetime.now(timezone.utc).isoformat()
    ledger_payments = _project_payments(project_id)
    project["received_amount"] = sum(max(_amount(payment.get("amount")), 0) for payment in ledger_payments)
    project["pending_amount"] = max(max(_amount(project.get("agreed_amount")), 0) - project["received_amount"], 0)
    save_stores()
    _audit(actor, "project.updated", "project", project_id, {"before": old, "after": changes})
    if reassigned:
        background_tasks.add_task(_dispatch_project_assignment_email, project_id)
    serialized = _project_records([project])[0]
    return {**serialized, "payments": _project_payments(project_id)}


@router.patch("/projects/{project_id}/assignment")
def respond_to_project_assignment(
    project_id: int,
    payload: ProjectAssignmentResponse,
    actor: dict = Depends(require_founder),
):
    project = _project(project_id)
    if str(project.get("owner_founder") or "").strip().lower() != str(actor.get("email") or "").strip().lower():
        raise HTTPException(status_code=403, detail="Only the assigned founder can respond to this assignment")
    if project.get("assignment_status", "pending") != "pending":
        raise HTTPException(status_code=409, detail="Project assignment has already been answered")
    result = "accepted" if payload.status in {"accepted", "accept"} else "rejected"
    now = datetime.now(timezone.utc).isoformat()
    project["assignment_status"] = result
    project["assignment_responded_at"] = now
    project["updated_at"] = now
    save_stores()
    audit_log = _audit(actor, f"project.assignment_{result}", "project", project_id)
    serialized = _project_records([project])[0]
    serialized["payments"] = _project_payments(project_id)
    return {**serialized, "audit_log": audit_log}


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: int, actor: dict = Depends(require_founder)):
    project = _project(project_id)
    if any(payment["project_id"] == project_id for payment in PROJECT_PAYMENTS_STORE):
        raise HTTPException(status_code=409, detail="Projects with ledger payments cannot be deleted")
    PROJECTS_STORE.remove(project)
    save_stores()
    _audit(actor, "project.deleted", "project", project_id, {"name": project["name"]})


@router.post("/projects/{project_id}/payments", status_code=status.HTTP_201_CREATED)
def add_project_payment(project_id: int, payload: ProjectPaymentCreate, actor: dict = Depends(require_founder)):
    project = _project(project_id)
    payment = _create_payment_record(
        project_id,
        payload,
        actor,
        datetime.now(timezone.utc).isoformat(),
    )
    PROJECT_PAYMENTS_STORE.append(payment)
    project_payments = _project_payments(project_id)
    project["received_amount"] = sum(max(_amount(entry.get("amount")), 0) for entry in project_payments)
    project["pending_amount"] = max(max(_amount(project.get("agreed_amount")), 0) - project["received_amount"], 0)
    project["updated_at"] = payment["created_at"]
    save_stores()
    audit_log = _audit(
        actor,
        "project.payment_recorded",
        "project_payment",
        payment["id"],
        {
            "project_id": project_id,
            "amount": payload.amount,
            "receipt_reference": payment["receipt_reference"],
            "founder": payment["founder"],
        },
    )
    serialized_project = _project_records([project])[0]
    serialized_project["payments"] = _project_payments(project_id)
    project_financials = {
        key: serialized_project[key]
        for key in ("agreed_amount", "received_amount", "pending_amount")
    }
    return {
        **payment,
        **project_financials,
        "project_financials": project_financials,
        "project": serialized_project,
        "audit_log": audit_log,
    }


@router.get("/projects/{project_id}/payments")
def list_project_payments(project_id: int, actor: dict = Depends(require_founder)):
    _project(project_id)
    return _project_payments(project_id)


@router.get("/receipts/{receipt_reference}")
def view_payment_receipt(
    receipt_reference: str,
    download: bool = False,
    actor: dict = Depends(require_founder),
):
    payment = next(
        (item for item in PROJECT_PAYMENTS_STORE if item.get("receipt_reference") == receipt_reference or item.get("receipt_id") == receipt_reference),
        None,
    )
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment receipt not found")
    receipt = _json_safe(payment)
    if not download:
        return receipt
    content = (
        f"AsvaTech Payment Receipt\n"
        f"Receipt reference: {receipt.get('receipt_reference', '')}\n"
        f"Project ID: {receipt.get('project_id', '')}\n"
        f"Amount: {receipt.get('amount', '')}\n"
        f"Date: {receipt.get('payment_date', receipt.get('date', ''))}\n"
        f"Mode: {receipt.get('mode', '')}\n"
        f"Received by: {receipt.get('founder_name', receipt.get('founder', ''))}\n"
        f"Note: {receipt.get('note', '')}\n"
    )
    return Response(
        content=content,
        media_type="text/plain",
        headers={"Content-Disposition": f'attachment; filename="{receipt_reference}.txt"'},
    )


@router.get("/team")
def list_team(actor: dict = Depends(require_founder)):
    return TEAM_STORE


@router.get("/team/{member_id}")
def get_team_member(member_id: int, actor: dict = Depends(require_founder)):
    member = next((item for item in TEAM_STORE if item["id"] == member_id), None)
    if member is None:
        raise HTTPException(status_code=404, detail="Team member not found")
    return member


@router.post("/team", status_code=status.HTTP_201_CREATED)
def create_team_member(payload: TeamCreate, actor: dict = Depends(require_founder)):
    member = {"id": store.NEXT_TEAM_ID, **payload.model_dump(mode="json")}
    TEAM_STORE.append(member)
    store.NEXT_TEAM_ID += 1
    save_stores()
    _audit(actor, "team_member.created", "team_member", member["id"], {"email": member["email"]})
    return member


@router.patch("/team/{member_id}")
def update_team_member(member_id: int, payload: TeamUpdate, actor: dict = Depends(require_founder)):
    member = next((item for item in TEAM_STORE if item["id"] == member_id), None)
    if member is None:
        raise HTTPException(status_code=404, detail="Team member not found")
    changes = payload.model_dump(mode="json", exclude_unset=True)
    before = {key: member.get(key) for key in changes}
    member.update(changes)
    save_stores()
    _audit(actor, "team_member.updated", "team_member", member_id, {"before": before, "after": changes})
    return member


@router.delete("/team/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_team_member(member_id: int, actor: dict = Depends(require_founder)):
    member = next((item for item in TEAM_STORE if item["id"] == member_id), None)
    if member is None:
        raise HTTPException(status_code=404, detail="Team member not found")
    TEAM_STORE.remove(member)
    save_stores()
    _audit(actor, "team_member.deleted", "team_member", member_id, {"email": member["email"]})


@router.get("/overview")
@router.get("/dashboard/summary")
def dashboard_summary(actor: dict = Depends(require_founder)):
    inquiries = _inquiry_records(INQUIRIES_STORE)
    projects = _project_records(PROJECTS_STORE)
    return {
        "inquiries_total": len(inquiries),
        "inquiries_by_status": {
            state: sum(inquiry.get("status") == state for inquiry in inquiries)
            for state in ("new", "approved", "contacted", "accepted", "cancelled")
        },
        "projects_total": len(projects),
        "projects_by_status": {
            state: sum(project.get("status") == state for project in projects)
            for state in ("beginning", "in_progress", "completed")
        },
        "agreed_amount": sum(_amount(project.get("agreed_amount")) for project in projects),
        "received_amount": sum(_amount(project.get("received_amount")) for project in projects),
        "pending_amount": sum(_amount(project.get("pending_amount")) for project in projects),
    }


@router.patch("/settings/profile")
def update_admin_profile(payload: ProfileUpdateRequest, actor: dict = Depends(require_founder)):
    return update_me(payload, actor)
