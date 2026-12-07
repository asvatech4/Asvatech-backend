import hashlib
import json
import logging
import smtplib
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from email.message import EmailMessage
from secrets import token_hex

import httpx
from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request, Response, status
from pydantic import AliasChoices, BaseModel, EmailStr, Field, field_validator, model_validator

from app.config import settings
from app.contact_utils import normalize_contact_phone
from app.seed_real import COMPANY_INFO
from app.store import IDEMPOTENCY_STORE, INQUIRIES_STORE, save_stores
from app import store
from app.email_utils import normalize_email_input
from app.validation import CleanStr

router = APIRouter(prefix="/api", tags=["Client Inquiries"])
logger = logging.getLogger(__name__)
_rate_lock = threading.Lock()
_inquiry_write_lock = threading.RLock()
_request_times: dict[str, deque[float]] = defaultdict(deque)
_RATE_WINDOW_SECONDS = 60


class InquiryCreate(BaseModel):
    name: CleanStr = Field(min_length=2, max_length=120, validation_alias=AliasChoices("name", "full_name"))
    email: EmailStr | None = Field(default=None, validation_alias=AliasChoices("email", "work_email"))
    phone: CleanStr | None = Field(
        default=None,
        max_length=30,
        validation_alias=AliasChoices("phone", "whatsapp", "whatsapp_number", "contact"),
    )
    service_category: CleanStr = Field(
        min_length=2,
        max_length=120,
        validation_alias=AliasChoices("service_category", "project_type", "subject"),
    )
    budget_range: CleanStr | None = Field(
        default=None,
        min_length=2,
        max_length=60,
        validation_alias=AliasChoices("budget_range", "budget"),
    )
    brief: CleanStr | None = Field(
        default="",
        max_length=4000,
        validation_alias=AliasChoices("brief", "description", "project_description", "message"),
    )
    timeline: CleanStr | None = Field(
        default=None,
        min_length=2,
        max_length=120,
        validation_alias=AliasChoices("timeline", "preferred_timeline"),
    )

    @field_validator("email", mode="before")
    @classmethod
    def normalize_inquiry_email(cls, value):
        return normalize_email_input(value)

    @field_validator("phone")
    @classmethod
    def normalize_whatsapp_number(cls, value: str | None) -> str | None:
        return normalize_contact_phone(value)

    @model_validator(mode="after")
    def require_contact_method(self):
        if not self.email and not self.phone:
            raise ValueError("Provide a valid email address or phone number")
        return self


def reset_inquiry_rate_limiter() -> None:
    with _rate_lock:
        _request_times.clear()


def _check_rate_limit(client_ip: str) -> None:
    now = time.monotonic()
    with _rate_lock:
        times = _request_times[client_ip]
        while times and now - times[0] >= _RATE_WINDOW_SECONDS:
            times.popleft()
        if len(times) >= max(settings.inquiry_rate_limit_per_minute, 1):
            raise HTTPException(status_code=429, detail="Inquiry rate limit exceeded. Try again shortly.")
        times.append(now)


def _inquiry_by_id(inquiry_id: int) -> dict | None:
    return next((item for item in INQUIRIES_STORE if item["id"] == inquiry_id), None)


def _dispatch_email(inquiry: dict) -> None:
    if not all((settings.smtp_host, settings.smtp_from_email)):
        raise RuntimeError("Email delivery is not configured (SMTP_HOST and SMTP_FROM_EMAIL are required).")
    recipients = list(dict.fromkeys([
        COMPANY_INFO["email"],
        *(email.strip() for email in settings.inquiry_notification_emails.split(",") if email.strip()),
    ]))
    message = EmailMessage()
    message["Subject"] = f"AsvaTech inquiry {inquiry['reference_code']}"
    message["From"] = settings.smtp_from_email
    message["To"] = ", ".join(recipients)
    message.set_content(
        f"Reference: {inquiry['reference_code']}\n"
        f"Name: {inquiry['name']}\n"
        f"Email: {inquiry.get('email') or 'Not provided'}\n"
        f"Phone / WhatsApp: {inquiry.get('phone') or 'Not provided'}\n"
        f"Project type: {inquiry['service_category']}\n"
        f"Preferred timeline: {inquiry.get('timeline') or 'Not specified'}\n"
        f"Budget: {inquiry.get('budget_range') or 'Not specified'}\n"
        f"Description: {inquiry.get('brief') or 'Not provided'}"
    )
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        smtp.starttls()
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message, to_addrs=recipients)


def _dispatch_whatsapp(inquiry: dict) -> None:
    if not all((settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_whatsapp_from)):
        raise RuntimeError("WhatsApp delivery is not configured (Twilio WhatsApp settings are required).")
    url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}/Messages.json"
    response = httpx.post(
        url,
        auth=(settings.twilio_account_sid, settings.twilio_auth_token),
        data={
            "From": settings.twilio_whatsapp_from,
            "To": f"whatsapp:{inquiry['phone']}",
            "Body": f"New AsvaTech inquiry {inquiry['reference_code']}: {inquiry['name']} · {inquiry['service_category']} · {inquiry['email']}",
        },
        timeout=20,
    )
    response.raise_for_status()


def dispatch_inquiry_notifications(inquiry_id: int, channels: list[str] | None = None) -> None:
    inquiry = _inquiry_by_id(inquiry_id)
    if inquiry is None:
        return
    dispatchers = {"email": _dispatch_email, "whatsapp": _dispatch_whatsapp}
    for channel, dispatcher in dispatchers.items():
        if channels is not None and channel not in channels:
            continue
        delivery = inquiry["notifications"][channel]
        if (channel == "email" and not inquiry.get("email")) or (channel == "whatsapp" and not inquiry.get("phone")):
            delivery.update({"status": "skipped", "error_message": None})
            delivery["updated_at"] = datetime.now(timezone.utc).isoformat()
            inquiry["updated_at"] = delivery["updated_at"]
            save_stores()
            continue
        try:
            dispatcher(inquiry)
            delivery.update({"status": "sent", "error_message": None})
        except Exception as exc:
            delivery.update({"status": "failed", "error_message": str(exc)[:500]})
            logger.exception("inquiry_notification_failed", extra={"event": "inquiry_notification_failed", "channel": channel, "inquiry_id": inquiry_id})
        delivery["updated_at"] = datetime.now(timezone.utc).isoformat()
        inquiry["updated_at"] = delivery["updated_at"]
        save_stores()


def dispatch_inquiry_follow_up_notifications(inquiry_id: int, follow_up_id: int) -> None:
    inquiry = _inquiry_by_id(inquiry_id)
    if inquiry is None:
        return
    follow_up = next(
        (item for item in inquiry.get("follow_ups", []) if item.get("id") == follow_up_id),
        None,
    )
    if follow_up is None:
        return
    deliveries = follow_up.get("notifications", {})
    for channel in ("email", "whatsapp"):
        delivery = deliveries.get(channel, {})
        payload = delivery.get("payload", {})
        try:
            if delivery.get("status") == "skipped":
                continue
            if channel == "email":
                if not all((settings.smtp_host, settings.smtp_from_email)):
                    raise RuntimeError("Email delivery is not configured (SMTP_HOST and SMTP_FROM_EMAIL are required).")
                message = EmailMessage()
                message["Subject"] = f"AsvaTech inquiry follow-up {inquiry['reference_code']}"
                message["From"] = settings.smtp_from_email
                message["To"] = payload["recipient"]
                message.set_content(payload["message"])
                with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
                    smtp.starttls()
                    if settings.smtp_username:
                        smtp.login(settings.smtp_username, settings.smtp_password)
                    smtp.send_message(message, to_addrs=[payload["recipient"]])
            else:
                if not all((settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_whatsapp_from)):
                    raise RuntimeError("WhatsApp delivery is not configured (Twilio WhatsApp settings are required).")
                url = f"https://api.twilio.com/2010-04-01/Accounts/{settings.twilio_account_sid}/Messages.json"
                response = httpx.post(
                    url,
                    auth=(settings.twilio_account_sid, settings.twilio_auth_token),
                    data={
                        "From": settings.twilio_whatsapp_from,
                        "To": f"whatsapp:{payload['recipient']}",
                        "Body": payload["message"],
                    },
                    timeout=20,
                )
                response.raise_for_status()
            delivery.update({"status": "sent", "error_message": None})
        except Exception as exc:
            delivery.update({"status": "failed", "error_message": str(exc)[:500]})
            logger.exception(
                "inquiry_follow_up_notification_failed",
                extra={"event": "inquiry_follow_up_notification_failed", "channel": channel, "inquiry_id": inquiry_id},
            )
        delivery["updated_at"] = datetime.now(timezone.utc).isoformat()
    inquiry["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_stores()


@router.post("/contact", status_code=status.HTTP_201_CREATED, include_in_schema=False)
@router.post("/inquiries", status_code=status.HTTP_201_CREATED)
def create_inquiry(
    payload: InquiryCreate,
    request: Request,
    background_tasks: BackgroundTasks,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    payload_dict = payload.model_dump(mode="json")
    payload_dict.update({
        "full_name": payload.name,
        "work_email": str(payload.email) if payload.email else None,
        "whatsapp_number": payload.phone,
        "description": payload.brief,
        "project_description": payload.brief,
        "message": payload.brief,
        "project_type": payload.service_category,
        "budget": payload.budget_range,
        "whatsapp": payload.phone,
        "preferred_timeline": payload.timeline,
    })
    payload_hash = hashlib.sha256(json.dumps(payload_dict, sort_keys=True).encode()).hexdigest()
    with _inquiry_write_lock:
        if idempotency_key is not None:
            idempotency_key = idempotency_key.strip()
            if not idempotency_key or len(idempotency_key) > 128:
                raise HTTPException(status_code=422, detail="Idempotency-Key must contain 1 to 128 characters")
            previous = IDEMPOTENCY_STORE.get(idempotency_key)
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise HTTPException(status_code=409, detail="Idempotency-Key was already used for a different inquiry")
                existing = _inquiry_by_id(previous["inquiry_id"])
                if existing is not None:
                    response.status_code = status.HTTP_200_OK
                    return existing

        client_ip = request.client.host if request.client else "unknown"
        _check_rate_limit(client_ip)
        reference_codes = {
            str(item.get("reference_code", "")).strip().upper()
            for item in INQUIRIES_STORE
            if isinstance(item, dict)
        }
        reference_codes.update(
            str(item.get("reference_code", "")).strip().upper()
            for item in store.PROPOSALS_STORE
            if isinstance(item, dict)
        )
        reference_code = f"ASVA-{token_hex(2).upper()}"
        while reference_code.upper() in reference_codes:
            reference_code = f"ASVA-{token_hex(2).upper()}"
        now = datetime.now(timezone.utc).isoformat()
        inquiry = {
            "id": store.NEXT_INQUIRY_ID,
            "reference_code": reference_code,
            **payload_dict,
            "status": "new",
            "project_id": None,
            "created_at": now,
            "updated_at": now,
            "notifications": {
                "email": {"status": "queued", "error_message": None, "updated_at": now},
                "whatsapp": {"status": "queued", "error_message": None, "updated_at": now},
            },
        }
        INQUIRIES_STORE.append(inquiry)
        store.NEXT_INQUIRY_ID += 1
        if idempotency_key:
            IDEMPOTENCY_STORE[idempotency_key] = {"inquiry_id": inquiry["id"], "payload_hash": payload_hash}
        # Commit the inquiry and idempotency record before background delivery begins.
        save_stores()
    background_tasks.add_task(dispatch_inquiry_notifications, inquiry["id"])
    return inquiry
