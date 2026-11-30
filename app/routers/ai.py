from fastapi import APIRouter
from pydantic import BaseModel, Field
from app.seed_real import COMPANY_INFO, REAL_PROJECTS_AND_CASE_STUDIES
from app.store import TEAM_STORE

router = APIRouter(prefix="/api/ai", tags=["AI Engineering & Scoping"])

class ScopeProposalRequest(BaseModel):
    service_category: str = Field(..., min_length=2, max_length=120)
    budget_range: str = Field(..., min_length=2, max_length=60)
    brief: str = Field(..., min_length=10, max_length=4000)

class AskKnowledgeRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=1000)

@router.post("/scope-proposal")
def scope_proposal(payload: ScopeProposalRequest):
    cat = payload.service_category.lower()
    if "ai" in cat or "cloud" in cat or "ml" in cat:
        stack = ["Python", "FastAPI", "PostgreSQL", "AWS (Lambda / Bedrock / S3)", "Docker"]
        timeline = "3-8 weeks"
        phases = [
            "Week 1: Architecture, data schema & prompt/RAG or ML pipeline design",
            "Weeks 2-4: Core API, model/LLM integration & evaluation",
            "Weeks 5-6+: Testing, deployment, observability & handover",
        ]
    elif "web" in cat or "front" in cat or "ui" in cat:
        stack = ["React 19", "TypeScript", "Vite", "Tailwind CSS", "REST API"]
        timeline = "1-4 weeks"
        phases = [
            "Days 1-3: Wireframes, UI system & component structure",
            "Days 4-14: Responsive pages, state & API integration",
            "Final days: Performance check, QA & production deployment",
        ]
    elif "software" in cat or "erp" in cat or "crm" in cat or "app" in cat:
        stack = ["React", "TypeScript", "FastAPI / Node.js", "PostgreSQL / MongoDB", "Docker"]
        timeline = "3-8 weeks"
        phases = [
            "Week 1: Requirements, DB schema & auth/role design",
            "Weeks 2-5: Core modules, workflows & API endpoints",
            "Weeks 6+: QA testing, documentation & rollout",
        ]
    else:
        stack = ["React", "TypeScript", "Python / FastAPI", "Git & CI/CD"]
        timeline = "2-6 weeks"
        phases = [
            "Phase 1: Discovery, scope lock & architecture",
            "Phase 2: Implementation & iterative reviews",
            "Phase 3: QA verification & launch",
        ]

    return {
        "brand": COMPANY_INFO["brand_name"],
        "service_category": payload.service_category,
        "budget_range": payload.budget_range,
        "estimated_timeline": timeline,
        "recommended_stack": stack,
        "execution_phases": phases,
        "whatsapp_only": COMPANY_INFO["whatsapp_only"],
    }

@router.post("/ask")
def ask_knowledge(payload: AskKnowledgeRequest):
    q = payload.question.lower()
    if any(k in q for k in ["founder", "team", "abhay", "shubham", "aniket", "vedant", "role"]):
        return {
            "answer": "AsvaTech is led by 4 founders: Abhay Rajesh Patle (Technical Head), Shubham Sharnagate (Business Head), Aniket Patil (Design & Product Head), and Vedant S. Kharabe (QA & Operations Head).",
            "team": [{"name": m["name"], "founder_role": m["founder_role"], "email": m["email"]} for m in TEAM_STORE],
        }
    if any(k in q for k in ["whatsapp", "contact", "phone", "number"]):
        return {
            "answer": f"Contact AsvaTech via WhatsApp only: {COMPANY_INFO['whatsapp_only']}.",
            "company": COMPANY_INFO,
        }
    if any(k in q for k in ["project", "case", "civic pulse", "sahara", "iam guard", "wildshield", "property finder"]):
        return {
            "answer": "Key projects across AsvaTech and founders include Civic Pulse, IAM Guard AI Auditor v2.0, SAHARA, AI Plant Identifier & Health Analytics, WildShield AI, E-Commerce Marketplace & Crowdsourced Mobile App, and Property Finder.",
            "projects": REAL_PROJECTS_AND_CASE_STUDIES,
        }
    return {
        "answer": "AsvaTech delivers full-stack web apps, custom software, QA & operations support, and AI/cloud engineering solutions with a virtual-first team.",
        "whatsapp_only": COMPANY_INFO["whatsapp_only"],
    }
