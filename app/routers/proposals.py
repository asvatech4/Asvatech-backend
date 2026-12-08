from datetime import datetime, timezone
from secrets import token_hex

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import AliasChoices, BaseModel, EmailStr, Field, field_validator, model_validator

from app import store
from app.contact_utils import normalize_contact_phone
from app.email_utils import normalize_email_input
from app.seed_real import FOUNDER_EMAILS
from app.security import decode_access_token
from app.validation import CleanStr

router = APIRouter(prefix="/api", tags=["Proposals"])


class ProposalCreate(BaseModel):
    name: CleanStr = Field(..., min_length=2, max_length=120)
    email: EmailStr | None = Field(default=None, validation_alias=AliasChoices("email", "work_email"))
    phone: CleanStr | None = Field(
        default=None,
        max_length=30,
        validation_alias=AliasChoices("phone", "whatsapp", "contact"),
    )
    service_category: CleanStr = Field(
        ...,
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
    brief: CleanStr | None = Field(default="", max_length=4000, validation_alias=AliasChoices("brief", "description", "project_description"))
    timeline: CleanStr | None = None

    @field_validator("email", mode="before")
    @classmethod
    def normalize_proposal_email(cls, value):
        return normalize_email_input(value)

    @field_validator("phone")
    @classmethod
    def normalize_proposal_phone(cls, value):
        return normalize_contact_phone(value)

    @model_validator(mode="after")
    def require_contact_method(self):
        if not self.email and not self.phone:
            raise ValueError("Provide a valid email address or phone number")
        return self


def _require_founder(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
    claims = decode_access_token(authorization.split(" ", 1)[1].strip())
    if not claims:
        raise HTTPException(status_code=401, detail="Token expired or invalid")
    email = str(claims.get("sub", "")).strip().lower()
    user = store.USERS_STORE.get(email)
    if not user:
        raise HTTPException(status_code=401, detail="Authenticated user not found")
    if email not in FOUNDER_EMAILS or user.get("account_type") != "founder":
        raise HTTPException(status_code=403, detail="Founder proposal access restricted to AsvaTech team")
    return user


@router.post("/proposals", status_code=status.HTTP_201_CREATED)
@store.synchronized_store_write
def create_proposal(payload: ProposalCreate):
    now = datetime.now(timezone.utc).isoformat()
    reference_codes = {
        str(item.get("reference_code", "")).strip().upper()
        for item in (*store.PROPOSALS_STORE, *store.INQUIRIES_STORE)
        if isinstance(item, dict)
    }
    reference_code = f"ASVA-{token_hex(2).upper()}"
    while reference_code.upper() in reference_codes:
        reference_code = f"ASVA-{token_hex(2).upper()}"
    payload_fields = payload.model_dump(mode="json")
    payload_fields.update({
        "description": payload.brief,
        "project_type": payload.service_category,
        "budget": payload.budget_range,
        "whatsapp": payload.phone,
    })
    record = {
        "id": store.NEXT_PROPOSAL_ID,
        "reference_code": reference_code,
        "created_at": now,
        "updated_at": now,
        "status": "received",
        "business_lead": "Shubham Sharnagate",
        **payload_fields,
    }
    store.NEXT_PROPOSAL_ID += 1
    store.PROPOSALS_STORE.append(record)
    store.save_stores()
    return record


@router.get("/proposals")
def list_proposals(authorization: str | None = Header(default=None)):
    _require_founder(authorization)
    return store.PROPOSALS_STORE
