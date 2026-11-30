from datetime import datetime, timezone
from secrets import token_hex

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import AliasChoices, BaseModel, EmailStr, Field

from app import store
from app.seed_real import FOUNDER_EMAILS
from app.security import decode_access_token
from app.validation import CleanStr

router = APIRouter(prefix="/api", tags=["Proposals"])


class ProposalCreate(BaseModel):
    name: CleanStr = Field(..., min_length=2, max_length=120)
    email: EmailStr
    phone: CleanStr = Field(..., min_length=6, max_length=30, validation_alias=AliasChoices("phone", "whatsapp"))
    service_category: CleanStr = Field(..., min_length=2, max_length=120, validation_alias=AliasChoices("service_category", "project_type"))
    budget_range: CleanStr | None = Field(
        default=None,
        min_length=2,
        max_length=60,
        validation_alias=AliasChoices("budget_range", "budget"),
    )
    brief: CleanStr = Field(..., min_length=20, max_length=4000, validation_alias=AliasChoices("brief", "description"))
    timeline: CleanStr | None = None


def _require_founder(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
    claims = decode_access_token(authorization.split(" ", 1)[1].strip())
    if not claims:
        raise HTTPException(status_code=401, detail="Token expired or invalid")
    email = str(claims.get("sub", "")).lower()
    user = store.USERS_STORE.get(email)
    if not user:
        raise HTTPException(status_code=401, detail="Authenticated user not found")
    if email not in FOUNDER_EMAILS or user.get("account_type") != "founder":
        raise HTTPException(status_code=403, detail="Founder proposal access restricted to AsvaTech team")
    return user


@router.post("/proposals", status_code=status.HTTP_201_CREATED)
def create_proposal(payload: ProposalCreate):
    now = datetime.now(timezone.utc).isoformat()
    reference_codes = {str(item.get("reference_code", "")) for item in store.PROPOSALS_STORE}
    reference_codes.update(str(item.get("reference_code", "")) for item in store.INQUIRIES_STORE)
    reference_code = f"ASVA-{token_hex(2).upper()}"
    while reference_code in reference_codes:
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
