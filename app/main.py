import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings
from app.database import storage_health
from app.routers import admin, ai, auth, inquiries, proposals, workspace
from app.store import initialize_stores

@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_stores()
    yield


app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)
app.include_router(auth.router)
app.include_router(auth.legacy_router)
app.include_router(inquiries.router)
app.include_router(admin.router)
app.include_router(workspace.router)
app.include_router(ai.router)
app.include_router(proposals.router)


class StructuredJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": getattr(record, "event", record.getMessage()),
            "message": record.getMessage(),
        }
        for key in ("channel", "inquiry_id", "founder"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        return json.dumps(payload, separators=(",", ":"))


logging.basicConfig(level=logging.INFO, handlers=[logging.StreamHandler()])
for log_handler in logging.getLogger().handlers:
    log_handler.setFormatter(StructuredJsonFormatter())

required_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "https://asva-tech-site.vercel.app",
    "https://asva-tech-site.netlify.app",
    "https://asvatech.in",
    "https://www.asvatech.in",
    "https://abhay-portfolio-wine.vercel.app",
]
configured_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
origins = list(dict.fromkeys([*configured_origins, *required_origins]))
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_origin_regex=r"https://([a-zA-Z0-9-]+\.)*vercel\.app",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
 
@app.get("/")
def root():
    return {"message": "AsvaTech FastAPI Backend Running", "docs": "/docs", "health": "/health"}

@app.get("/health")
def health_check():
    return {"status": "ok", **storage_health()}
