from fastapi import APIRouter, Header, HTTPException, status
from datetime import datetime, timezone

from pydantic import AliasChoices, BaseModel, EmailStr, Field, field_validator
from app.seed_real import (
    COMPANY_INFO,
    FOUNDER_EMAILS,
    REAL_PROJECTS_AND_CASE_STUDIES,
    REAL_SERVICES,
    REAL_TEAM,
)
from app.security import decode_access_token
from app.store import ACTIVITY_STORE, INQUIRIES_STORE, PROJECTS_STORE, PROPOSALS_STORE, TEAM_STORE, USERS_STORE, record_audit, save_stores
from app.routers.auth import _user_public
from app.validation import CleanStr, normalize_project_lifecycle
from app.email_utils import normalize_email_input
from app.store import synchronized_store_write

router = APIRouter(prefix="/api", tags=["Workspace & Team"])

class ProjectCreate(BaseModel):
    name: CleanStr = Field(..., min_length=2, max_length=160)
    owner: CleanStr | None = Field(default=None, min_length=2, max_length=120)
    owner_founder: EmailStr | None = Field(default=None, validation_alias=AliasChoices("owner_founder", "founder_email", "assigned_founder"))
    progress: int = Field(default=10, ge=0, le=100)

    @field_validator("owner_founder", mode="before")
    @classmethod
    def normalize_project_owner(cls, value):
        return normalize_email_input(value)

class ProjectProgressUpdate(BaseModel):
    progress: int = Field(..., ge=0, le=100)
    status: CleanStr | None = Field(default=None, pattern="^(beginning|in_progress|completed)$")

    @field_validator("status", mode="before")
    @classmethod
    def normalize_project_status(cls, value):
        return normalize_project_lifecycle(value)

def _require_user(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing or invalid Bearer token")
    token = authorization.split(" ", 1)[1].strip()
    claims = decode_access_token(token)
    if not claims:
        raise HTTPException(status_code=401, detail="Token expired or invalid")
    email = str(claims.get("sub", "")).strip().lower()
    user = USERS_STORE.get(email)
    if not user:
        raise HTTPException(status_code=401, detail="Authenticated user not found")
    return user


def _require_founder(authorization: str | None) -> dict:
    user = _require_user(authorization)
    if user["email"].strip().lower() not in FOUNDER_EMAILS or user.get("account_type") != "founder":
        raise HTTPException(
            status_code=403,
            detail="Founder workspace access restricted to AsvaTech team",
        )
    return user

@router.get("/company")
def get_company():
    return COMPANY_INFO

@router.get("/team")
def get_team():
    return {"team": TEAM_STORE, "whatsapp_only": COMPANY_INFO["whatsapp_only"]}


@router.get("/projects")
def get_public_projects():
    public_fields = ("id", "name", "status", "progress", "created_at", "updated_at")
    return [{key: project.get(key) for key in public_fields} for project in PROJECTS_STORE]

@router.get("/case-studies-real")
def get_real_case_studies():
    items = []
    for study in REAL_PROJECTS_AND_CASE_STUDIES:
        if not isinstance(study, dict):
            continue
        tech = study.get("tech")
        items.append({
            "title": str(study.get("title") or ""),
            "lead": str(study.get("lead") or ""),
            "tag": str(study.get("tag") or ""),
            "summary": str(study.get("summary") or ""),
            "detail": str(study.get("detail") or ""),
            "tech": [str(item) for item in tech if item is not None] if isinstance(tech, list) else [],
        })
    return {"items": items}

@router.get("/services")
def get_services():
    return REAL_SERVICES

@router.get("/workspace/overview")
def workspace_overview(authorization: str | None = Header(default=None)):
    user = _require_founder(authorization)
    avg_progress = round(sum(p["progress"] for p in PROJECTS_STORE) / max(len(PROJECTS_STORE), 1))
    return {
        "authenticated": True,
        "user": user["email"],
        "workspace": COMPANY_INFO["brand_name"],
        "updated_at": max((p["updated_at"] for p in PROJECTS_STORE), default=None),
        "whatsapp_only": COMPANY_INFO["whatsapp_only"],
        "stats": {
            "active_projects": len(PROJECTS_STORE),
            "avg_progress_pct": avg_progress,
            "founders_count": len(REAL_TEAM),
        },
        "projects": PROJECTS_STORE,
        "activity": ACTIVITY_STORE,
    }


@router.get("/client/portal")
def client_portal(authorization: str | None = Header(default=None)):
    user = _require_user(authorization)
    user_proposals = [
        proposal for proposal in PROPOSALS_STORE
        if str(proposal.get("email") or "").strip().lower() == user["email"].strip().lower()
    ]
    user_inquiries = [
        inquiry for inquiry in INQUIRIES_STORE
        if str(inquiry.get("email") or "").strip().lower() == user["email"].strip().lower()
    ]
    inquiry_ids = {inquiry["id"] for inquiry in user_inquiries}
    user_projects = [
        project for project in PROJECTS_STORE
        if str(project.get("client_email") or "").strip().lower() == user["email"].strip().lower()
        or project.get("inquiry_id") in inquiry_ids
    ]
    has_selected_project = bool(user_proposals) or any(inquiry.get("project_id") for inquiry in user_inquiries)
    return {
        "user": _user_public(user),
        "has_selected_project": has_selected_project,
        "status_message": "Project selected" if has_selected_project else "Project not selected",
        "proposals": user_proposals,
        "inquiries": user_inquiries,
        "projects": user_projects,
        "contact": {
            "email": COMPANY_INFO["email"],
            "whatsapp_only": COMPANY_INFO["whatsapp_only"],
            "business_lead": "Shubham Sharnagate",
        },
    }

@router.get("/workspace/projects")
def list_workspace_projects(authorization: str | None = Header(default=None)):
    _require_founder(authorization)
    return PROJECTS_STORE

@router.post("/workspace/projects", status_code=status.HTTP_201_CREATED)
@synchronized_store_write
def create_workspace_project(payload: ProjectCreate, authorization: str | None = Header(default=None)):
    founder = _require_founder(authorization)
    existing_ids = []
    for project in PROJECTS_STORE if isinstance(PROJECTS_STORE, list) else []:
        try:
            existing_ids.append(int(project.get("id", 0)))
        except (AttributeError, TypeError, ValueError):
            continue
    new_id = max(existing_ids, default=0) + 1
    now = datetime.now(timezone.utc).isoformat()
    selected_owner = str(
        normalize_email_input(payload.owner_founder)
        or normalize_email_input(payload.owner)
        or founder["email"]
    ).strip().lower()
    selected_member = next(
        (
            member
            for member in REAL_TEAM
            if selected_owner in {member["email"].strip().lower(), member["name"].strip().lower()}
        ),
        None,
    )
    if selected_member is None:
        raise HTTPException(status_code=422, detail="Project owner must be selected from the AsvaTech founders")
    owner_founder = selected_member["email"].strip().lower()
    item = {
        "id": new_id,
        "name": payload.name.strip(),
        "owner": selected_member["name"],
        "owner_founder": owner_founder,
        "progress": payload.progress,
        "status": "beginning",
        "created_at": now,
        "updated_at": now,
        "accepted_at": None,
        "start_date": None,
        "target_end_date": None,
        "agreed_amount": 0.0,
        "received_amount": 0.0,
        "pending_amount": 0.0,
    }
    PROJECTS_STORE.append(item)
    ACTIVITY_STORE.insert(0, f"{item['owner']} added project '{item['name']}' ({item['progress']}%)")
    save_stores()
    record_audit(founder["email"], "workspace_project.created", "project", new_id, {"name": item["name"]})
    return item

@router.patch("/workspace/projects/{project_id}")
@synchronized_store_write
def update_workspace_project(
    project_id: int,
    payload: ProjectProgressUpdate,
    authorization: str | None = Header(default=None),
):
    founder = _require_founder(authorization)
    for proj in PROJECTS_STORE:
        if proj["id"] == project_id:
            next_status = payload.status or ("completed" if payload.progress >= 100 else "in_progress")
            allowed = {"beginning": {"in_progress"}, "in_progress": {"completed"}, "completed": set()}
            if next_status != proj["status"] and next_status not in allowed.get(proj["status"], set()):
                raise HTTPException(status_code=409, detail=f"Invalid project transition: {proj['status']} -> {next_status}")
            proj["updated_at"] = datetime.now(timezone.utc).isoformat()
            proj["progress"] = payload.progress
            proj["status"] = next_status
            ACTIVITY_STORE.insert(0, f"Updated '{proj['name']}' progress to {proj['progress']}%")
            save_stores()
            record_audit(founder["email"], "workspace_project.updated", "project", project_id, {"progress": payload.progress, "status": proj["status"]})
            return proj
    raise HTTPException(status_code=404, detail="Workspace project not found")
