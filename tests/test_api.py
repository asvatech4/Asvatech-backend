import tempfile
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.config import settings
from app.database import dispose_engine
from app.routers import admin as admin_router
from app.routers import inquiries as inquiry_router
from app.routers.inquiries import reset_inquiry_rate_limiter
from app.security import decode_access_token, verify_password
from app.seed_real import FOUNDER_EMAILS
from app import store
from app.store import USERS_STORE, reset_and_seed_stores


@pytest.fixture(autouse=True)
def reset_stores(monkeypatch):
    monkeypatch.setattr(settings, "database_url", "sqlite:///:memory:")
    reset_inquiry_rate_limiter()
    reset_and_seed_stores()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def test_root_and_health(client):
    assert client.get("/").status_code == 200
    assert client.get("/health").json() == {
        "status": "ok",
        "database_dialect": "sqlite",
        "persistent_storage": False,
    }
    cors = client.options(
        "/api/company",
        headers={
            "Origin": "https://asvatech.in",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert cors.headers["access-control-allow-origin"] == "https://asvatech.in"


def test_seeded_founders_have_migrated_password_and_access_flags(client):
    for email in FOUNDER_EMAILS:
        user = USERS_STORE[email]
        assert verify_password("Mission#2030", user["password_hash"])
        assert user["is_verified"] is True
        assert user["account_type"] == "founder"

    USERS_STORE[FOUNDER_EMAILS[0]]["password_hash"] = "legacy-hash"
    USERS_STORE[FOUNDER_EMAILS[0]]["is_verified"] = False
    USERS_STORE[FOUNDER_EMAILS[0]]["account_type"] = "client"
    store.save_stores()
    assert store.reload_stores() is True
    migrated = USERS_STORE[FOUNDER_EMAILS[0]]
    assert verify_password("Mission#2030", migrated["password_hash"])
    assert migrated["is_verified"] is True
    assert migrated["account_type"] == "founder"


def test_admin_frontend_route_compatibility(client, monkeypatch):
    monkeypatch.setattr(inquiry_router, "_dispatch_email", lambda inquiry: None)
    monkeypatch.setattr(inquiry_router, "_dispatch_whatsapp", lambda inquiry: None)
    inquiry_response = client.post(
        "/api/inquiries",
        json={
            "name": "Route Compatibility Client",
            "email": "routes@example.com",
            "phone": "+91 9876543210",
            "service_category": "Web Platform",
            "brief": "Create a secure customer portal with project updates and administration.",
        },
    )
    inquiry_id = inquiry_response.json()["id"]
    headers = _founder_headers(client)

    overview = client.get("/api/admin/overview", headers=headers)
    summary = client.get("/api/admin/dashboard/summary", headers=headers)
    assert overview.status_code == summary.status_code == 200
    assert overview.json() == summary.json()

    normalized_new = client.patch(
        f"/api/admin/inquiries/{inquiry_id}/status",
        json={"status": "New", "owner_founder": "", "start_date": "", "target_end_date": ""},
        headers=headers,
    )
    assert normalized_new.status_code == 200
    assert normalized_new.json()["status"] == "new"

    approved = client.patch(
        f"/api/admin/inquiries/{inquiry_id}",
        json={"status": "Approved", "owner_founder": ""},
        headers=headers,
    )
    assert approved.status_code == 200
    contacted = client.patch(
        f"/api/admin/inquiries/{inquiry_id}/status", json={"status": "contacted"}, headers=headers
    )
    assert contacted.status_code == 200

    follow_up = client.post(
        f"/api/admin/inquiries/{inquiry_id}/follow-ups",
        json={"message": "Call the client next week", "channel": "phone", "scheduled_at": ""},
        headers=headers,
    )
    assert follow_up.status_code == 201
    assert follow_up.json()["note"] == "Call the client next week"
    assert follow_up.json()["created_by"] == "abhayp.asvatech@gmail.com"
    assert follow_up.json()["created_by_name"] == "Abhay Rajesh Patle"

    retried = client.post(
        f"/api/admin/inquiries/{inquiry_id}/alerts/email/retry", headers=headers
    )
    assert retried.status_code == 202
    assert retried.json()["channels"] == ["email"]

    converted = client.post(
        f"/api/admin/inquiries/{inquiry_id}/convert",
        json={"owner_founder": "", "start_date": "", "target_end_date": ""},
        headers=headers,
    )
    assert converted.status_code == 201
    assert converted.json()["inquiry"]["status"] == "accepted"
    assert converted.json()["project"]["inquiry_id"] == inquiry_id
    assert converted.json()["project"]["owner_founder"] == "abhayp.asvatech@gmail.com"

    follow_up_audit = next(
        event
        for event in client.get("/api/admin/audit-logs", headers=headers).json()
        if event["action"] == "inquiry.follow_up_created"
    )
    assert follow_up_audit["actor_founder"] == "abhayp.asvatech@gmail.com"
    assert follow_up_audit["actor_name"] == follow_up_audit["user_name"] == "Abhay Rajesh Patle"
    assert datetime.fromisoformat(follow_up_audit["timestamp"])
    assert follow_up_audit["created_at"] == follow_up_audit["timestamp"]

    assigned_project = client.post(
        "/api/admin/projects",
        json={"name": "Founder Selected Project", "founder_email": "vedant.asvatech@gmail.com"},
        headers=headers,
    )
    assert assigned_project.status_code == 201
    assert assigned_project.json()["owner_founder"] == "vedant.asvatech@gmail.com"
    unassigned = client.patch(
        f"/api/admin/projects/{assigned_project.json()['id']}",
        json={"owner_founder": ""},
        headers=headers,
    )
    assert unassigned.status_code == 200
    assert unassigned.json()["owner_founder"] == "vedant.asvatech@gmail.com"
    default_assigned = client.post(
        "/api/admin/projects",
        json={"name": "Default Assigned Project", "owner_founder": ""},
        headers=headers,
    )
    assert default_assigned.status_code == 201
    assert default_assigned.json()["owner_founder"] == "abhayp.asvatech@gmail.com"

    profile = client.patch(
        "/api/admin/settings/profile", json={"full_name": "Founder Profile Updated"}, headers=headers
    )
    assert profile.status_code == 200
    assert profile.json()["user"]["full_name"] == "Founder Profile Updated"


def test_admin_empty_collections_and_founders_have_stable_shapes(client, monkeypatch):
    monkeypatch.setattr(admin_router, "INQUIRIES_STORE", None)
    monkeypatch.setattr(admin_router, "PROJECTS_STORE", None)
    monkeypatch.setattr(admin_router, "get_audit_logs", lambda: None)
    headers = _founder_headers(client)

    assert client.get("/api/admin/inquiries", headers=headers).json() == []
    assert client.get("/api/admin/projects", headers=headers).json() == []
    assert client.get("/api/admin/audit-logs", headers=headers).json() == []
    founders = client.get("/api/admin/founders", headers=headers)
    assert founders.status_code == 200
    assert [(founder["full_name"], founder["email"]) for founder in founders.json()] == [
        ("Abhay Rajesh Patle", "abhayp.asvatech@gmail.com"),
        ("Shubham Sharnagate", "shubham.asvatech@gmail.com"),
        ("Aniket Patil", "mraniketpatil64@gmail.com"),
        ("Vedant S. Kharabe", "vedant.asvatech@gmail.com"),
    ]
    summary = client.get("/api/admin/dashboard/summary", headers=headers).json()
    assert summary["inquiries_total"] == 0
    assert summary["projects_total"] == 0
    assert summary["agreed_amount"] == 0
    assert summary["received_amount"] == 0
    assert summary["pending_amount"] == 0
    assert set(summary["inquiries_by_status"].values()) == {0}
    assert set(summary["projects_by_status"].values()) == {0}


def test_admin_lists_and_summary_normalize_malformed_persisted_records(client, monkeypatch):
    monkeypatch.setattr(
        admin_router,
        "INQUIRIES_STORE",
        [{"id": 1, "name": None, "email": {}, "phone": None, "status": [], "brief": ["bad"], "notifications": None}],
    )
    monkeypatch.setattr(
        admin_router,
        "PROJECTS_STORE",
        [{"id": 1, "name": None, "status": [], "progress": "bad", "agreed_amount": None, "received_amount": "bad", "pending_amount": float("nan")}],
    )
    monkeypatch.setattr(admin_router, "get_audit_logs", lambda: [{"id": 1, "details": []}])
    headers = _founder_headers(client)

    inquiries = client.get("/api/admin/inquiries", headers=headers).json()
    assert inquiries[0]["name"] == inquiries[0]["email"] == inquiries[0]["phone"] == ""
    assert inquiries[0]["status"] == "new"
    assert inquiries[0]["brief"] == ""
    assert inquiries[0]["notifications"]["email"]["status"] == "queued"

    projects = client.get("/api/admin/projects", headers=headers).json()
    assert projects[0]["name"] == ""
    assert projects[0]["status"] == "beginning"
    assert projects[0]["progress"] == 0
    assert projects[0]["agreed_amount"] == projects[0]["received_amount"] == projects[0]["pending_amount"] == 0

    audit_logs = client.get("/api/admin/audit-logs", headers=headers).json()
    assert audit_logs[0]["details"] == {}
    summary = client.get("/api/admin/overview", headers=headers).json()
    assert summary["inquiries_total"] == summary["projects_total"] == 1
    assert summary["projects_by_status"]["beginning"] == 1
    assert summary["agreed_amount"] == summary["received_amount"] == summary["pending_amount"] == 0


def test_live_frontend_cors_and_options_preflight(client):
    for origin in (
        "https://asva-tech-site.vercel.app",
        "https://asva-tech-site.netlify.app",
        "https://asva-tech-site-git-preview.vercel.app",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ):
        response = client.options(
            "/api/inquiries",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin
        assert "POST" in response.headers["access-control-allow-methods"]


def test_real_company_team_services_and_projects(client):
    company = client.get("/api/company").json()
    assert company["brand_name"] == "AsvaTech"
    assert company["primary_blue"] == "#1D4ED8"
    assert company["accent_cyan"] == "#0284C7"
    assert company["accent_magenta"] == "#BE185D"
    assert company["surface_mode"] == "light"
    assert company["tagline"] == "Engineering Web, Cloud & AI Systems."
    assert company["phone"] == "7030257682"
    assert company["whatsapp_only"] == "+91 7030257682"
    assert company["email"] == "asvatech4@gmail.com"
    assert company["github"] == "https://github.com/asvatech4"
    assert company["instagram"] == "https://www.instagram.com/asva.tech?bqrl=MXIweHZyNnRrdWZicw=="
    assert company["slack"] == "https://join.slack.com/t/asvatech/shared_invite/zt-4ibs76tzl-v0l_lhBdT7SxTnG5MklzwA"
    assert company["linkedin_status"] == "404"
    assert company["facebook"] == {"url": None, "status": "not provided"}
    assert company["facebook_status"] == "not provided"
    assert "locations" not in company
    assert not any(place in str(company).lower() for place in ("pune", "nagpur", "maharashtra", "india"))

    team = client.get("/api/team").json()["team"]
    assert len(team) == 4
    assert {member["name"] for member in team} == {
        "Abhay Rajesh Patle",
        "Shubham Sharnagate",
        "Aniket Patil",
        "Vedant S. Kharabe",
    }
    services = client.get("/api/services").json()
    assert len(services) == 6
    case_studies = client.get("/api/case-studies-real").json()["items"]
    assert "Civic Pulse" in {item["title"] for item in case_studies}
    assert "Property Finder" in {item["title"] for item in case_studies}
    assert not any(place in str(case_studies).lower() for place in ("pune", "nagpur", "maharashtra", "india"))
    assert not any(place in str(team + services).lower() for place in ("pune", "nagpur", "maharashtra", "india"))
    assert FOUNDER_EMAILS == [
        "abhayp.asvatech@gmail.com",
        "shubham.asvatech@gmail.com",
        "mraniketpatil64@gmail.com",
        "vedant.asvatech@gmail.com",
    ]
    assert all(
        USERS_STORE[email]["account_type"] == "founder" and USERS_STORE[email]["is_verified"]
        for email in FOUNDER_EMAILS
    )


def test_workspace_projects_are_real_and_mutable(client):
    login = client.post(
        "/api/auth/login",
        json={"email": "abhayp.asvatech@gmail.com", "password": "Mission#2030"},
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    assert client.get("/api/workspace/projects").status_code == 401
    projects = client.get("/api/workspace/projects", headers=headers).json()
    assert len(client.get("/api/projects").json()) == 4
    assert len(projects) == 4
    assert not any(place in str(projects).lower() for place in ("pune", "nagpur", "maharashtra", "india"))
    original_updated_at = projects[0]["updated_at"]
    updated = client.patch(
        f"/api/workspace/projects/{projects[0]['id']}",
        json={"progress": 100, "status": "completed"},
        headers=headers,
    )
    assert updated.status_code == 200
    assert updated.json()["progress"] == 100
    assert updated.json()["status"] == "completed"
    assert updated.json()["created_at"]
    assert updated.json()["updated_at"] != original_updated_at

    created = client.post(
        "/api/workspace/projects",
        json={"name": "Founder Coordination", "owner": "Shubham Sharnagate", "progress": 20},
        headers=headers,
    )
    assert created.status_code == 201
    assert created.json()["created_at"] == created.json()["updated_at"]


def test_founder_login_and_me(client):
    founder_emails = (
        "abhayp.asvatech@gmail.com",
        "shubham.asvatech@gmail.com",
        "mraniketpatil64@gmail.com",
        "vedant.asvatech@gmail.com",
    )
    for founder_email in founder_emails:
        login_path = "/auth/login" if founder_email == "abhayp.asvatech@gmail.com" else "/api/auth/login"
        founder_login = client.post(
            login_path,
            json={"email": founder_email, "password": "Mission#2030"},
        )
        assert founder_login.status_code == 200
        assert len(founder_login.json()["access_token"].split(".")) == 3
        assert founder_login.json()["account_type"] == "founder"
        assert decode_access_token(founder_login.json()["access_token"])["account_type"] == "founder"
        founder_me = client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {founder_login.json()['access_token']}"},
        )
        assert founder_me.status_code == 200
        assert founder_me.json()["user"]["email"] == founder_email

    login = client.post(
        "/api/auth/login",
        json={"email": "abhayp.asvatech@gmail.com", "password": "Mission#2030"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    assert decode_access_token(token)["account_type"] == "founder"
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["user"]["full_name"] == "Abhay Rajesh Patle"
    assert me.json()["user"]["account_type"] == "founder"
    updated = client.patch(
        "/api/auth/me",
        json={"full_name": "Abhay Rajesh Patle"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert updated.status_code == 200
    assert updated.json()["account_type"] == "founder"


def test_client_is_restricted_to_client_portal(client):
    register = client.post(
        "/api/auth/register",
        json={"full_name": "Client Example", "email": "client@example.com", "password": "SecurePass123"},
    )
    assert register.status_code == 201
    otp = register.json()["dev_otp"]
    verify = client.post(
        "/api/auth/verify-otp",
        json={"email": "client@example.com", "otp": otp, "purpose": "register"},
    )
    assert verify.status_code == 200
    assert verify.json()["user"]["account_type"] == "client"
    token = verify.json()["access_token"]
    assert decode_access_token(token)["account_type"] == "client"
    headers = {"Authorization": f"Bearer {token}"}

    assert client.get("/api/client/portal").status_code == 401
    assert client.get("/api/client/portal", headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.get("/api/workspace/overview").status_code == 401
    assert client.get("/api/admin/projects").status_code == 401

    overview = client.get("/api/workspace/overview", headers=headers)
    assert overview.status_code == 403
    assert client.get("/api/workspace/projects", headers=headers).status_code == 403
    assert client.patch("/api/auth/me", json={"full_name": "Client Example"}, headers=headers).status_code == 403
    assert client.get("/api/admin/projects", headers=headers).status_code == 403
    assert overview.json()["detail"] == "Founder workspace access restricted to AsvaTech team"
    assert client.post(
        "/api/workspace/projects",
        json={"name": "Client Project", "owner": "Client Example", "progress": 10},
        headers=headers,
    ).status_code == 403
    assert client.get("/api/proposals", headers=headers).status_code == 403
    assert client.patch(
        "/api/workspace/projects/1",
        json={"progress": 20},
        headers=headers,
    ).status_code == 403

    portal = client.get("/api/client/portal", headers=headers)
    assert portal.status_code == 200
    assert portal.json()["has_selected_project"] is False
    assert portal.json()["status_message"] == "Project not selected"
    assert portal.json()["proposals"] == []

    proposal = client.post(
        "/api/proposals",
        json={
            "name": "Client Example",
            "email": "client@example.com",
            "phone": "+91 9876543210",
            "service_category": "Website Development",
            "budget_range": "INR 10k-25k",
            "brief": "A complete responsive business website with a CMS and contact workflow.",
        },
    )
    assert proposal.status_code == 201
    assert proposal.json()["created_at"] == proposal.json()["updated_at"]
    portal_after_proposal = client.get("/api/client/portal", headers=headers)
    assert portal_after_proposal.status_code == 200
    assert portal_after_proposal.json()["has_selected_project"] is True
    assert portal_after_proposal.json()["status_message"] == "Project selected"
    assert len(portal_after_proposal.json()["proposals"]) == 1


def test_register_verify_reset_password(client):
    register = client.post(
        "/api/auth/register",
        json={"full_name": "Test Founder", "email": "test@example.com", "password": "SecurePass123"},
    )
    assert register.status_code == 201
    assert register.json()["account_type"] == "client"
    resend = client.post("/api/auth/resend-otp", json={"email": "test@example.com", "purpose": "register"})
    assert resend.status_code == 200
    assert resend.json()["account_type"] == "client"
    assert client.post(
        "/api/auth/resend-otp",
        json={"email": "test@example.com", "purpose": "reset_password"},
    ).status_code == 403
    otp = resend.json()["dev_otp"]
    wrong_purpose = client.post(
        "/api/auth/verify-otp",
        json={"email": "test@example.com", "otp": otp, "purpose": "reset_password"},
    )
    assert wrong_purpose.status_code == 400
    verify = client.post(
        "/api/auth/verify-otp",
        json={"email": "test@example.com", "otp": otp, "purpose": "register"},
    )
    assert verify.status_code == 200
    assert verify.json()["access_token"]
    assert verify.json()["account_type"] == "client"

    assert client.post("/api/auth/forgot-password", json={"email": "test@example.com"}).status_code == 403
    forgot = client.post("/api/auth/forgot-password", json={"email": "abhayp.asvatech@gmail.com"})
    assert forgot.status_code == 200
    assert forgot.json()["account_type"] == "founder"
    reset_otp = forgot.json()["dev_otp"]
    reset = client.post(
        "/api/auth/reset-password",
        json={"email": "abhayp.asvatech@gmail.com", "otp": reset_otp, "new_password": "NewSecurePass123"},
    )
    assert reset.status_code == 200
    assert reset.json()["account_type"] == "founder"
    assert client.post(
        "/api/auth/reset-password",
        json={"email": "test@example.com", "otp": "123456", "new_password": "NewSecurePass123"},
    ).status_code == 403
    login = client.post(
        "/api/auth/login",
        json={"email": "abhayp.asvatech@gmail.com", "password": "NewSecurePass123"},
    )
    assert login.status_code == 200
    assert login.json()["access_token"]
    assert login.json()["account_type"] == "founder"
    assert client.post(
        "/api/auth/login",
        json={"email": "test@example.com", "password": "SecurePass123"},
    ).status_code == 401


def test_dev_otp_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "expose_dev_otp", False)
    register = client.post(
        "/api/auth/register",
        json={"full_name": "Client Example", "email": "hidden-otp@example.com", "password": "SecurePass123"},
    )
    assert register.status_code == 201
    assert "dev_otp" not in register.json()


def test_proposal_assignment_and_ai_scope(client):
    proposal = client.post(
        "/api/proposals",
        json={
            "name": "Client Name",
            "email": "client@example.com",
            "phone": "+91 9876543210",
            "service_category": "Website Development",
            "budget_range": "INR 10k-25k",
            "brief": "A complete responsive business website with a CMS and contact workflow.",
        },
    )
    assert proposal.status_code == 201
    assert proposal.json()["updated_at"]
    assert proposal.json()["business_lead"] == "Shubham Sharnagate"
    founder_login = client.post(
        "/api/auth/login",
        json={"email": "abhayp.asvatech@gmail.com", "password": "Mission#2030"},
    )
    founder_headers = {"Authorization": f"Bearer {founder_login.json()['access_token']}"}
    assert len(client.get("/api/proposals", headers=founder_headers).json()) == 1

    scope = client.post(
        "/api/ai/scope-proposal",
        json={
            "service_category": "AI & Cloud",
            "budget_range": "INR 50k+",
            "brief": "Build an AI operations dashboard with automated AWS-backed workflows.",
        },
    )
    assert scope.status_code == 200
    assert scope.json()["whatsapp_only"] == "+91 7030257682"

    answer = client.post("/api/ai/ask", json={"question": "Who are the founders?"})
    assert answer.status_code == 200
    assert "Abhay Rajesh Patle" in answer.json()["answer"]


def test_persistent_state_survives_store_reload(client, monkeypatch):
    project_root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(dir=project_root) as temp_dir:
        database_file = Path(temp_dir) / "persistent-state.sqlite3"
        monkeypatch.setattr(settings, "database_url", f"sqlite:///{database_file.as_posix()}")
        store.reset_and_seed_stores()

        registration = client.post(
            "/api/auth/register",
            json={"full_name": "Persistent Client", "email": "persistent@example.com", "password": "SecurePass123"},
        )
        assert registration.status_code == 201
        otp = registration.json()["dev_otp"]

        inquiry = client.post(
            "/api/inquiries",
            json={
                "name": "Persistent Client",
                "email": "persistent@example.com",
                "phone": "+91 9876543210",
                "service_category": "Website Development",
                "budget_range": "Scoped",
                "brief": "A complete responsive business website with a CMS and contact workflow.",
            },
        )
        assert inquiry.status_code == 201

        proposal = client.post(
            "/api/proposals",
            json={
                "name": "Persistent Client",
                "email": "persistent@example.com",
                "phone": "+91 9876543210",
                "service_category": "Website Development",
                "budget_range": "INR 10k-25k",
                "brief": "A complete responsive business website with a CMS and contact workflow.",
            },
        )
        assert proposal.status_code == 201

        founder_login = client.post(
            "/api/auth/login",
            json={"email": "abhayp.asvatech@gmail.com", "password": "Mission#2030"},
        )
        created_project = client.post(
            "/api/workspace/projects",
            json={"name": "Persistent Workspace Project", "owner": "Abhay Rajesh Patle", "progress": 25},
            headers={"Authorization": f"Bearer {founder_login.json()['access_token']}"},
        )
        assert created_project.status_code == 201

        assert store.reload_stores() is True
        assert "persistent@example.com" in store.USERS_STORE
        assert "persistent@example.com:register" in store.OTP_STORE
        assert any(item["reference_code"] == inquiry.json()["reference_code"] for item in store.INQUIRIES_STORE)
        assert all(
            delivery["status"] in {"queued", "sent", "failed"}
            for delivery in store.INQUIRIES_STORE[0]["notifications"].values()
        )
        assert store.PROPOSALS_STORE[0]["email"] == "persistent@example.com"
        assert isinstance(store.PROPOSALS_STORE[0]["description"], str)
        assert store.PROPOSALS_STORE[0]["reference_code"].startswith("ASVA-")
        assert store.PROPOSALS_STORE[0]["created_at"] and store.PROPOSALS_STORE[0]["updated_at"]
        assert store.PROJECTS_STORE[-1]["name"] == "Persistent Workspace Project"

        verification = client.post(
            "/api/auth/verify-otp",
            json={"email": "persistent@example.com", "otp": otp, "purpose": "register"},
        )
        assert verification.status_code == 200
        assert verification.json()["user"]["account_type"] == "client"
        dispose_engine(settings.database_url)


def _founder_headers(client):
    login = client.post(
        "/api/auth/login",
        json={"email": "abhayp.asvatech@gmail.com", "password": "Mission#2030"},
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def test_inquiry_idempotency_rate_limit_and_notifications(client, monkeypatch):
    monkeypatch.setattr(settings, "inquiry_rate_limit_per_minute", 2)
    monkeypatch.setattr(inquiry_router, "_dispatch_email", lambda inquiry: None)
    monkeypatch.setattr(inquiry_router, "_dispatch_whatsapp", lambda inquiry: None)
    data = {
        "name": "Inquiry Client",
        "email": "inquiry@example.com",
        "phone": "+91 9876543210",
        "service_category": "Web Platform",
        "budget_range": "Scoped",
        "brief": "Build a reliable client management portal with role-based administration.",
    }
    headers = {"Idempotency-Key": "inquiry-key-001"}
    created = client.post("/api/inquiries", json=data, headers=headers)
    assert created.status_code == 201
    record = created.json()
    assert record["reference_code"].startswith("ASVA-")
    assert record["status"] == "new"
    assert record["created_at"] == record["updated_at"]
    assert set(record["notifications"]) == {"email", "whatsapp"}

    replay = client.post("/api/inquiries", json=data, headers=headers)
    assert replay.status_code == 200
    assert replay.json()["id"] == record["id"]
    changed = {**data, "name": "Different Client"}
    assert client.post("/api/inquiries", json=changed, headers=headers).status_code == 409

    second = client.post("/api/inquiries", json={**data, "email": "second@example.com"})
    assert second.status_code == 201
    limited = client.post("/api/inquiries", json={**data, "email": "third@example.com"})
    assert limited.status_code == 429

    founder_headers = _founder_headers(client)
    inquiries = client.get("/api/admin/inquiries", headers=founder_headers)
    assert inquiries.status_code == 200
    first = next(item for item in inquiries.json() if item["id"] == record["id"])
    assert all(delivery["status"] == "sent" for delivery in first["notifications"].values())
    retry = client.post(f"/api/admin/inquiries/{record['id']}/retry-notifications", headers=founder_headers)
    assert retry.status_code == 202


def test_admin_inquiry_project_team_finance_and_audit_lifecycle(client):
    data = {
        "name": "Lifecycle Client",
        "email": "lifecycle@example.com",
        "phone": "+91 9876543210",
        "service_category": "Custom Platform",
        "budget_range": "Scoped",
        "brief": "A scoped client portal with project tracking and custom workflows.",
    }
    inquiry = client.post("/api/inquiries", json=data).json()
    founder_headers = _founder_headers(client)

    assert client.patch(
        f"/api/admin/inquiries/{inquiry['id']}/status",
        json={"status": "contacted"},
        headers=founder_headers,
    ).status_code == 409
    approved = client.patch(
        f"/api/admin/inquiries/{inquiry['id']}/status", json={"status": "approved"}, headers=founder_headers
    )
    assert approved.status_code == 200
    contacted = client.patch(
        f"/api/admin/inquiries/{inquiry['id']}/status", json={"status": "contacted"}, headers=founder_headers
    )
    assert contacted.status_code == 200
    accepted = client.patch(
        f"/api/admin/inquiries/{inquiry['id']}/status",
        json={
            "status": "accepted",
            "owner_founder": "abhayp.asvatech@gmail.com",
            "start_date": "2026-12-01",
            "target_end_date": "2027-01-15",
        },
        headers=founder_headers,
    )
    assert accepted.status_code == 200
    project_id = accepted.json()["project_id"]
    client_registration = client.post(
        "/api/auth/register",
        json={"full_name": "Lifecycle Client", "email": "lifecycle@example.com", "password": "SecurePass123"},
    )
    client_verification = client.post(
        "/api/auth/verify-otp",
        json={"email": "lifecycle@example.com", "otp": client_registration.json()["dev_otp"], "purpose": "register"},
    )
    client_headers = {"Authorization": f"Bearer {client_verification.json()['access_token']}"}
    portal = client.get("/api/client/portal", headers=client_headers)
    assert portal.status_code == 200
    assert portal.json()["has_selected_project"] is True
    assert portal.json()["inquiries"][0]["reference_code"] == inquiry["reference_code"]
    assert portal.json()["projects"][0]["id"] == project_id
    project = client.get(f"/api/admin/projects/{project_id}", headers=founder_headers).json()
    assert project["status"] == "beginning"
    assert project["owner_founder"] == "abhayp.asvatech@gmail.com"
    assert project["accepted_at"] and project["created_at"] and project["updated_at"]

    updated = client.patch(
        f"/api/admin/projects/{project_id}",
        json={"status": "in_progress", "agreed_amount": 1200},
        headers=founder_headers,
    )
    assert updated.status_code == 200
    payment = client.post(
        f"/api/admin/projects/{project_id}/payments",
        json={"amount": 450, "payment_date": "2026-12-02", "mode": "bank_transfer", "note": "Initial payment"},
        headers=founder_headers,
    )
    assert payment.status_code == 201
    assert payment.json()["recorded_by"] == "abhayp.asvatech@gmail.com"
    assert payment.json()["project_financials"] == {"agreed_amount": 1200, "received_amount": 450, "pending_amount": 750}
    assert len(client.get(f"/api/admin/projects/{project_id}/payments", headers=founder_headers).json()) == 1
    assert client.patch(
        f"/api/admin/projects/{project_id}", json={"status": "completed"}, headers=founder_headers
    ).status_code == 200

    team_member = client.post(
        "/api/admin/team",
        json={
            "name": "QA Associate",
            "founder_role": "QA Associate",
            "responsibilities": ["Testing"],
            "role": "Quality Assurance",
            "email": "qa@example.com",
            "skills": ["Playwright"],
        },
        headers=founder_headers,
    )
    assert team_member.status_code == 201
    member_id = team_member.json()["id"]
    assert any(member["id"] == member_id for member in client.get("/api/admin/team", headers=founder_headers).json())
    assert client.get(f"/api/admin/team/{member_id}", headers=founder_headers).status_code == 200
    assert any(member["email"] == "qa@example.com" for member in client.get("/api/team").json()["team"])
    assert client.patch(f"/api/admin/team/{member_id}", json={"role": "Senior QA"}, headers=founder_headers).status_code == 200
    assert client.delete(f"/api/admin/team/{member_id}", headers=founder_headers).status_code == 204

    summary = client.get("/api/admin/dashboard/summary", headers=founder_headers)
    assert summary.status_code == 200
    assert summary.json()["received_amount"] >= 450
    audit_logs = client.get("/api/admin/audit-logs", headers=founder_headers)
    assert audit_logs.status_code == 200
    assert any(
        entry["actor_founder"] == "abhayp.asvatech@gmail.com"
        and entry["entity_type"] == "project_payment"
        and entry["action"] == "project.payment_recorded"
        for entry in audit_logs.json()
    )

    created_project = client.post(
        "/api/admin/projects",
        json={"name": "Manual Project", "owner_founder": "abhayp.asvatech@gmail.com", "agreed_amount": 50},
        headers=founder_headers,
    )
    assert created_project.status_code == 201
    manual_project_id = created_project.json()["id"]
    assert client.delete(f"/api/admin/projects/{manual_project_id}", headers=founder_headers).status_code == 204


def test_inquiry_proposal_and_admin_text_fields_are_strict_and_normalized(client):
    inquiry_payload = {
        "name": "  Payload Client  ",
        "email": "payload@example.com",
        "whatsapp": "  +91 9876543210  ",
        "project_type": "  Web Platform  ",
        "description": "  Build a clean portal with secure client project tracking.  ",
        "timeline": "  8 weeks  ",
    }
    for field, invalid in (("description", {"text": "hello"}), ("name", ["Client"]), ("project_type", {"value": "Web"}), ("budget_range", ["Scoped"])):
        assert client.post("/api/inquiries", json={**inquiry_payload, field: invalid}).status_code == 422
    assert not store.INQUIRIES_STORE

    inquiry_response = client.post("/api/inquiries", json=inquiry_payload)
    assert inquiry_response.status_code == 201
    inquiry = inquiry_response.json()
    assert inquiry["name"] == "Payload Client"
    assert inquiry["phone"] == inquiry["whatsapp"] == "+91 9876543210"
    assert inquiry["service_category"] == inquiry["project_type"] == "Web Platform"
    assert inquiry["brief"] == inquiry["description"] == "Build a clean portal with secure client project tracking."
    assert inquiry["budget_range"] is None
    assert inquiry["budget"] is None
    assert inquiry["timeline"] == "8 weeks"
    assert isinstance(inquiry["reference_code"], str)
    assert __import__("re").fullmatch(r"ASVA-[A-F0-9]{4}", inquiry["reference_code"])
    assert inquiry["created_at"] and inquiry["updated_at"]
    assert store.reload_stores() is True
    persisted = next(row for row in store.INQUIRIES_STORE if row["id"] == inquiry["id"])
    assert isinstance(persisted["description"], str)
    assert persisted["description"] == inquiry["description"]
    assert persisted["reference_code"] == inquiry["reference_code"]

    proposal_payload = {**inquiry_payload, "email": "proposal@example.com"}
    for field, invalid in (("description", ["object"]), ("email", {"address": "proposal@example.com"}), ("whatsapp", {"number": "123456"})):
        assert client.post("/api/proposals", json={**proposal_payload, field: invalid}).status_code == 422
    proposal_response = client.post("/api/proposals", json=proposal_payload)
    assert proposal_response.status_code == 201
    proposal = proposal_response.json()
    assert proposal["brief"] == proposal["description"] == inquiry["description"]
    assert proposal["budget_range"] is None
    assert proposal["budget"] is None
    assert proposal["reference_code"] != inquiry["reference_code"]
    assert __import__("re").fullmatch(r"ASVA-[A-F0-9]{4}", proposal["reference_code"])
    assert proposal["created_at"] and proposal["updated_at"]
    budget_alias_proposal = client.post(
        "/api/proposals",
        json={**proposal_payload, "email": "budget@example.com", "budget": "  Scoped  "},
    )
    assert budget_alias_proposal.status_code == 201
    assert budget_alias_proposal.json()["budget_range"] == "Scoped"
    assert budget_alias_proposal.json()["budget"] == "Scoped"

    headers = _founder_headers(client)
    assert client.post(
        "/api/admin/projects",
        json={"name": {"value": "Broken"}, "owner_founder": "abhayp.asvatech@gmail.com"},
        headers=headers,
    ).status_code == 422
    assert client.post(
        "/api/admin/team",
        json={
            "name": "Bad Team Field",
            "founder_role": "QA",
            "responsibilities": [{"value": "Testing"}],
            "role": "Quality Assurance",
            "email": "qa@example.com",
        },
        headers=headers,
    ).status_code == 422


def test_inquiry_accepts_live_frontend_field_names(client, monkeypatch):
    monkeypatch.setattr(inquiry_router, "dispatch_inquiry_notifications", lambda inquiry_id: None)
    response = client.post(
        "/api/inquiries",
        json={
            "full_name": "Frontend Client",
            "work_email": "frontend@example.com",
            "whatsapp_number": "+1 415 555 0132",
            "project_type": "Web application",
            "preferred_timeline": "8 weeks",
            "project_description": "Build a secure customer portal with project updates and account management.",
        },
    )
    assert response.status_code == 201
    inquiry = response.json()
    assert __import__("re").fullmatch(r"ASVA-[A-F0-9]{4}", inquiry["reference_code"])
    assert inquiry["status"] == "new"
    assert inquiry["name"] == "Frontend Client"
    assert inquiry["email"] == "frontend@example.com"
    assert inquiry["phone"] == inquiry["whatsapp"] == "+1 415 555 0132"
    assert inquiry["project_type"] == "Web application"
    assert inquiry["timeline"] == "8 weeks"
    assert inquiry["description"].startswith("Build a secure customer portal")


def test_inquiry_optional_description_phone_formats_and_admin_persistence(client, monkeypatch):
    monkeypatch.setattr(inquiry_router, "_dispatch_email", lambda inquiry: None)
    monkeypatch.setattr(inquiry_router, "_dispatch_whatsapp", lambda inquiry: None)
    minimal = client.post(
        "/api/inquiries",
        json={
            "full_name": "Minimal Inquiry",
            "email": "minimal@example.com",
            "whatsapp": "7030257682",
            "project_type": "Consultation",
            "preferred_timeline": None,
            "project_description": None,
        },
    )
    assert minimal.status_code == 201
    minimal_record = minimal.json()
    assert minimal_record["phone"] == "+91 7030257682"
    assert minimal_record["brief"] is None
    assert __import__("re").fullmatch(r"ASVA-[A-F0-9]{4}", minimal_record["reference_code"])

    complete = client.post(
        "/api/inquiries",
        json={
            "full_name": "Complete Inquiry",
            "email": "complete@example.com",
            "whatsapp": "+91 9876543210",
            "project_type": "Web Platform",
            "preferred_timeline": "6 weeks",
            "description": "Build a customer portal with secure project tracking.",
        },
    )
    assert complete.status_code == 201
    complete_record = complete.json()
    assert complete_record["phone"] == "+91 9876543210"
    assert complete_record["timeline"] == "6 weeks"

    assert store.reload_stores() is True
    headers = _founder_headers(client)
    admin_inquiries = client.get("/api/admin/inquiries", headers=headers)
    assert admin_inquiries.status_code == 200
    persisted = {item["id"]: item for item in admin_inquiries.json()}
    assert persisted[minimal_record["id"]]["reference_code"] == minimal_record["reference_code"]
    assert persisted[minimal_record["id"]]["email"] == "minimal@example.com"
    assert persisted[minimal_record["id"]]["phone"] == "+91 7030257682"
    assert persisted[complete_record["id"]]["description"] == "Build a customer portal with secure project tracking."
    summary = client.get("/api/admin/overview", headers=headers)
    assert summary.status_code == 200
    assert summary.json()["inquiries_total"] == len(admin_inquiries.json())


def test_invalid_founder_login_returns_401_without_hash_error(client):
    USERS_STORE[FOUNDER_EMAILS[0]]["password_hash"] = None
    invalid_password = client.post(
        "/api/auth/login",
        json={"email": FOUNDER_EMAILS[0], "password": "Mission#2030"},
    )
    unknown_email = client.post(
        "/api/auth/login",
        json={"email": "unknown@example.com", "password": "Mission#2030"},
    )
    assert invalid_password.status_code == 401
    assert unknown_email.status_code == 401


def test_inquiry_and_proposal_allow_short_or_empty_descriptions(client, monkeypatch):
    monkeypatch.setattr(inquiry_router, "dispatch_inquiry_notifications", lambda inquiry_id: None)
    inquiry_payload = {
        "name": "Short Brief Client",
        "email": "short-brief@example.com",
        "phone": "+1 415 555 0132",
        "service_category": "Web application",
    }
    for value in ("na", ""):
        response = client.post("/api/inquiries", json={**inquiry_payload, "description": value})
        assert response.status_code == 201
        assert response.json()["brief"] == value

    omitted_inquiry_brief = client.post("/api/inquiries", json=inquiry_payload)
    assert omitted_inquiry_brief.status_code == 201
    assert omitted_inquiry_brief.json()["description"] == ""
    assert client.post("/api/inquiries", json={**inquiry_payload, "description": ["invalid"]}).status_code == 422

    proposal_payload = {
        "name": "Short Brief Client",
        "email": "short-proposal@example.com",
        "phone": "+1 415 555 0132",
        "service_category": "Web application",
    }
    for value in ("na", ""):
        response = client.post("/api/proposals", json={**proposal_payload, "description": value})
        assert response.status_code == 201
        assert response.json()["brief"] == value

    omitted_proposal_brief = client.post("/api/proposals", json=proposal_payload)
    assert omitted_proposal_brief.status_code == 201
    assert omitted_proposal_brief.json()["description"] == ""
    assert client.post("/api/proposals", json={**proposal_payload, "description": {"text": "invalid"}}).status_code == 422


def test_inquiry_email_contains_fields_and_all_recipients(client, monkeypatch):
    captured = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            captured["connection"] = (host, port, timeout)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def starttls(self):
            pass

        def login(self, username, password):
            captured["login"] = (username, password)

        def send_message(self, message, to_addrs=None):
            captured["message"] = message
            captured["recipients"] = to_addrs

    monkeypatch.setattr(inquiry_router.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(inquiry_router, "_dispatch_whatsapp", lambda inquiry: None)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_port", 587)
    monkeypatch.setattr(settings, "smtp_from_email", "noreply@example.com")
    monkeypatch.setattr(settings, "inquiry_notification_emails", "sales@example.com, ops@example.com")

    response = client.post(
        "/api/inquiries",
        json={
            "name": "Email Alert Client",
            "email": "client@example.com",
            "phone": "+91 9876543210",
            "project_type": "Web application",
            "timeline": "6 weeks",
            "description": "na",
        },
    )
    assert response.status_code == 201
    inquiry = response.json()
    persisted = next(item for item in store.INQUIRIES_STORE if item["id"] == inquiry["id"])
    assert persisted["notifications"]["email"]["status"] == "sent"
    assert captured["recipients"] == ["asvatech4@gmail.com", "sales@example.com", "ops@example.com"]
    message = captured["message"]
    assert "Reference: " + inquiry["reference_code"] in message.get_content()
    assert "Name: Email Alert Client" in message.get_content()
    assert "Email: client@example.com" in message.get_content()
    assert "Phone / WhatsApp: +91 9876543210" in message.get_content()
    assert "Project type: Web application" in message.get_content()
    assert "Preferred timeline: 6 weeks" in message.get_content()
    assert "Description: na" in message.get_content()


def test_unconfigured_inquiry_email_failure_is_persisted_without_rejecting(client, monkeypatch):
    monkeypatch.setattr(inquiry_router, "_dispatch_whatsapp", lambda inquiry: None)
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from_email", "")
    response = client.post(
        "/api/inquiries",
        json={
            "name": "Persisted Alert Client",
            "email": "persist-alert@example.com",
            "phone": "+91 9876543210",
            "project_type": "Web application",
            "description": "na",
        },
    )
    assert response.status_code == 201
    inquiry = response.json()
    assert inquiry["reference_code"].startswith("ASVA-")
    stored_before_reload = next(item for item in store.INQUIRIES_STORE if item["id"] == inquiry["id"])
    assert stored_before_reload["notifications"]["email"]["status"] == "failed"
    assert "SMTP_HOST and SMTP_FROM_EMAIL" in stored_before_reload["notifications"]["email"]["error_message"]
    assert store.reload_stores() is True
    persisted = next(item for item in store.INQUIRIES_STORE if item["id"] == inquiry["id"])
    assert persisted["notifications"]["email"]["status"] == "failed"
    assert "SMTP_HOST and SMTP_FROM_EMAIL" in persisted["notifications"]["email"]["error_message"]


def test_full_project_payload_normalization_persistence_and_audit_actor(client, monkeypatch):
    assert admin_router.AdminProjectCreate(name="Beginning Case", status=" Beginning ").status == "beginning"
    assert admin_router.AdminProjectUpdate(lifecycle=" In Progress ").status == "in_progress"
    assert admin_router.AdminProjectUpdate(stage="Completed").status == "completed"
    monkeypatch.setattr(inquiry_router, "_dispatch_email", lambda inquiry: None)
    monkeypatch.setattr(inquiry_router, "_dispatch_whatsapp", lambda inquiry: None)
    combined_login = client.post(
        "/api/auth/login",
        json={
            "email": "  Abhay Rajesh Patle (ABHAYP.ASVATECH@GMAIL.COM)  ",
            "password": "Mission#2030",
        },
    )
    assert combined_login.status_code == 200
    headers = _founder_headers(client)

    inquiry_response = client.post(
        "/api/inquiries",
        json={
            "full_name": "  Dashboard Client  ",
            "email": " CLIENT@EXAMPLE.COM ",
            "phone": "",
            "subject": "  Product design  ",
            "project_description": "   ",
        },
    )
    assert inquiry_response.status_code == 201
    inquiry = inquiry_response.json()
    assert inquiry["email"] == "client@example.com"
    assert inquiry["phone"] is None
    assert inquiry["description"] == ""
    assert __import__("re").fullmatch(r"ASVA-[A-F0-9]{4}", inquiry["reference_code"])

    phone_only = client.post(
        "/api/inquiries",
        json={
            "name": "Phone Only Client",
            "email": "",
            "contact": "+1 415 555 0132",
            "subject": "Consultation",
            "description": None,
        },
    )
    assert phone_only.status_code == 201
    assert phone_only.json()["email"] is None
    assert phone_only.json()["phone"] == "+1 415 555 0132"
    phone_only_saved = next(row for row in store.INQUIRIES_STORE if row["id"] == phone_only.json()["id"])
    assert phone_only_saved["notifications"]["email"]["status"] == "skipped"
    no_contact = client.post(
        "/api/inquiries",
        json={"name": "No Contact Client", "email": "", "phone": "", "subject": "Consultation"},
    )
    assert no_contact.status_code == 422
    new_status = client.patch(
        f"/api/admin/inquiries/{phone_only.json()['id']}/status",
        json={"status": " New "},
        headers=headers,
    )
    assert new_status.status_code == 200
    assert new_status.json()["status"] == "new"

    approved = client.patch(
        f"/api/admin/inquiries/{inquiry['id']}/status",
        json={"status": "  Approved  "},
        headers=headers,
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    follow_up = client.post(
        f"/api/admin/inquiries/{inquiry['id']}/follow-ups",
        json={"note": "  Confirm scope  "},
        headers=headers,
    )
    assert follow_up.status_code == 201
    assert follow_up.json()["created_by_name"] == "Abhay Rajesh Patle"

    created = client.post(
        "/api/admin/projects",
        json={
            "project_name": "  Dashboard Project  ",
            "client_name": "  Dashboard Client  ",
            "client_email": " CLIENT@EXAMPLE.COM ",
            "assigned_founder": "Shubham Sharnagate (SHUBHAM.ASVATECH@GMAIL.COM)",
            "lifecycle_stage": " In Progress ",
            "start_date": "2026-12-01",
            "target_end_date": "2027-02-01",
            "agreed_amount": 1200,
            "ledger_entries": [
                {"amount": 100, "payment_date": "2026-12-02", "mode": "deposit"},
            ],
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["name"] == "Dashboard Project"
    assert project["client_name"] == "Dashboard Client"
    assert project["client_email"] == "client@example.com"
    assert project["owner_founder"] == "shubham.asvatech@gmail.com"
    assert project["owner"] == "Shubham Sharnagate"
    assert project["status"] == "in_progress"
    assert project["progress"] == 10
    assert project["received_amount"] == 100
    assert project["pending_amount"] == 1100
    assert len(project["payments"]) == 1

    updated = client.patch(
        f"/api/admin/projects/{project['id']}",
        json={
            "client_name": "Updated Client",
            "owner": "Aniket Patil",
            "stage": "Completed",
            "target_end_date": "2027-03-01",
            "agreed_amount": 1800,
        },
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["client_name"] == "Updated Client"
    assert updated.json()["owner_founder"] == "mraniketpatil64@gmail.com"
    assert updated.json()["owner"] == "Aniket Patil"
    assert updated.json()["status"] == "completed"
    assert updated.json()["progress"] == 100
    assert updated.json()["received_amount"] == 100
    assert updated.json()["pending_amount"] == 1700
    assert len(updated.json()["payments"]) == 1

    payment = client.post(
        f"/api/admin/projects/{project['id']}/payments",
        json={
            "amount": "350",
            "date": "2026-12-04",
            "mode": "Bank Transfer",
            "founder": "Vedant S. Kharabe (VEDANT.ASVATECH@GMAIL.COM)",
            "note": "",
        },
        headers=headers,
    )
    assert payment.status_code == 201
    assert payment.json()["amount"] == 350
    assert payment.json()["date"] == payment.json()["payment_date"] == "2026-12-04"
    assert payment.json()["mode"] == "Bank Transfer"
    assert payment.json()["founder"] == "vedant.asvatech@gmail.com"
    assert payment.json()["founder_name"] == "Vedant S. Kharabe"
    assert payment.json()["note"] == ""
    assert payment.json()["receipt_reference"] == payment.json()["receipt_id"]
    assert payment.json()["agreed_amount"] == 1800
    assert payment.json()["received_amount"] == 450
    assert payment.json()["pending_amount"] == 1350
    assert payment.json()["audit_log"]["action"] == "project.payment_recorded"
    assert payment.json()["audit_log"]["actor_name"] == "Abhay Rajesh Patle"
    assert datetime.fromisoformat(payment.json()["audit_log"]["timestamp"])
    assert payment.json()["project"]["received_amount"] == 450
    assert payment.json()["project"]["pending_amount"] == 1350
    assert [entry["amount"] for entry in client.get(
        f"/api/admin/projects/{project['id']}", headers=headers
    ).json()["payments"]] == [100, 350]
    assert store.reload_stores() is True
    persisted = next(row for row in store.PROJECTS_STORE if row["id"] == project["id"])
    assert persisted["owner_founder"] == "mraniketpatil64@gmail.com"
    assert persisted["pending_amount"] == 1350

    phone_only_proposal = client.post(
        "/api/proposals",
        json={
            "name": "Phone Only Pipeline Lead",
            "email": "",
            "whatsapp": "+1 415 555 0132",
            "subject": "Consultation",
            "project_description": None,
        },
    )
    assert phone_only_proposal.status_code == 201
    assert phone_only_proposal.json()["email"] is None

    member = client.post(
        "/api/admin/team",
        json={
            "name": "Contact Optional Member",
            "founder_role": "Advisor",
            "role": "Advisor",
            "email": "",
        },
        headers=headers,
    )
    assert member.status_code == 201
    assert member.json()["email"] is None

    logs = client.get("/api/admin/audit-logs", headers=headers).json()
    follow_up_log = next(
        entry for entry in logs
        if entry["action"] == "inquiry.follow_up_created" and entry["entity_id"] == str(inquiry["id"])
    )
    assert follow_up_log["actor"] == follow_up_log["actor_name"] == "Abhay Rajesh Patle"
    assert follow_up_log["timestamp"] == follow_up_log["created_at"]
    assert datetime.fromisoformat(follow_up_log["timestamp"])
