from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel, EmailStr, Field, field_validator

from datetime import timedelta
import hmac
import logging

from app.config import settings
from app.email_utils import normalize_email_input
from app.seed_real import FOUNDER_EMAILS
from app.store import OTP_STORE, USERS_STORE, record_audit, save_stores, synchronized_store_write
from app.security import (
    decode_access_token,
    generate_otp,
    hash_password,
    issue_access_token,
    now_utc,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
legacy_router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)


class _NormalizedEmailModel(BaseModel):
    @field_validator("email", mode="before", check_fields=False)
    @classmethod
    def normalize_email(cls, value):
        return normalize_email_input(value)


class RegisterRequest(_NormalizedEmailModel):
    full_name: str = Field(min_length=2)
    email: EmailStr
    password: str = Field(min_length=6)
    workspace: str | None = None


class LoginRequest(_NormalizedEmailModel):
    email: EmailStr
    password: str


class OtpVerifyRequest(_NormalizedEmailModel):
    email: EmailStr
    otp: str = Field(min_length=4, max_length=8)
    purpose: str | None = "register"


class OtpResendRequest(_NormalizedEmailModel):
    email: EmailStr
    purpose: str | None = "register"


class ForgotPasswordRequest(_NormalizedEmailModel):
    email: EmailStr


class ResetPasswordRequest(_NormalizedEmailModel):
    email: EmailStr
    otp: str = Field(min_length=4, max_length=8)
    new_password: str = Field(min_length=6)


class ProfileUpdateRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)


def _expose_otp() -> bool:
    return bool(settings.expose_dev_otp)


def _otp_key(email: str, purpose: str) -> str:
    return f"{email.strip().lower()}:{purpose}"


def _account_type(email: str, user: dict | None = None) -> str:
    if user is not None:
        return user.get("account_type", "founder" if email.strip().lower() in FOUNDER_EMAILS else "client")
    return "founder" if email.strip().lower() in FOUNDER_EMAILS else "client"


def _founder_account(email: str) -> dict | None:
    normalized = email.strip().lower()
    user = USERS_STORE.get(normalized)
    if normalized not in FOUNDER_EMAILS or (user is not None and user.get("account_type") != "founder"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This auth flow is restricted to AsvaTech founders")
    return user


@synchronized_store_write
def _create_otp(email: str, purpose: str) -> str:
    code = generate_otp()
    OTP_STORE[_otp_key(email, purpose)] = {
        "code": code,
        "expires_at": now_utc() + timedelta(minutes=10),
    }
    save_stores()
    return code


def _validate_otp(email: str, purpose: str, code: str) -> bool:
    key = _otp_key(email, purpose)
    record = OTP_STORE.get(key)
    if not record:
        return False
    if now_utc() > record["expires_at"]:
        OTP_STORE.pop(key, None)
        save_stores()
        return False
    if not hmac.compare_digest(str(record["code"]), code.strip()):
        return False
    OTP_STORE.pop(key, None)
    save_stores()
    return True


def _user_public(user: dict) -> dict:
    account_type = _account_type(user["email"], user)
    return {
        "email": user["email"],
        "full_name": user["full_name"],
        "role": user.get("role", "Founder" if account_type == "founder" else "Client"),
        "account_type": account_type,
        "workspace": user.get("workspace", "asvatech"),
        "is_verified": bool(user.get("is_verified", True)),
    }


def _current_user_from_header(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid token")
    token = authorization.split(" ", 1)[1].strip()
    payload = decode_access_token(token)
    if not payload or not payload.get("sub"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
    email = str(payload["sub"]).strip().lower()
    user = USERS_STORE.get(email)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    return user


def require_founder(authorization: str | None = Header(default=None)) -> dict:
    user = _current_user_from_header(authorization)
    if user["email"].strip().lower() not in FOUNDER_EMAILS or user.get("account_type") != "founder":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Founder access restricted to AsvaTech team")
    return user


@router.get("/me")
def get_me(authorization: str | None = Header(default=None)):
    user = _current_user_from_header(authorization)
    pub = _user_public(user)
    return {"user": pub, **pub}


@router.patch("/me")
@synchronized_store_write
def update_me(req: ProfileUpdateRequest, user: dict = Depends(require_founder)):
    user = USERS_STORE.get(str(user.get("email") or "").strip().lower(), user)
    old_name = user["full_name"]
    user["full_name"] = req.full_name.strip()
    save_stores()
    record_audit(user["email"], "profile.updated", "founder", user["email"], {"old_full_name": old_name})
    pub = _user_public(user)
    return {"user": pub, **pub}


@router.post("/register", status_code=status.HTTP_201_CREATED)
@synchronized_store_write
def register(req: RegisterRequest):
    email = req.email.strip().lower()
    if email in USERS_STORE:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    is_founder = email in FOUNDER_EMAILS
    account_type = "founder" if is_founder else "client"
    role = "Founder" if is_founder else "Client"
    ws = (req.workspace or ("asvatech" if is_founder else "client-portal")).strip().lower()
    user = {
        "email": email,
        "full_name": req.full_name.strip(),
        "password_hash": hash_password(req.password),
        "role": role,
        "account_type": account_type,
        "workspace": ws,
        "is_verified": is_founder,
    }
    USERS_STORE[email] = user
    otp = _create_otp(email, "register")
    resp = {
        "message": "Verification OTP sent to your email.",
        "email": email,
        "account_type": account_type,
        "user": _user_public(user),
    }
    if _expose_otp():
        resp["dev_otp"] = otp
    return resp


@router.post("/verify-otp")
@synchronized_store_write
def verify_otp(req: OtpVerifyRequest):
    email = req.email.strip().lower()
    purpose = (req.purpose or "register").strip().lower()
    if purpose != "register":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Use the matching OTP flow for this purpose")
    if not _validate_otp(email, purpose, req.otp):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired OTP")
    user = USERS_STORE.get(email)
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    user["is_verified"] = True
    save_stores()
    account_type = user.get("account_type", "founder" if email in FOUNDER_EMAILS else "client")
    role = user.get("role", "Founder" if account_type == "founder" else "Client")
    token = issue_access_token({"sub": email, "account_type": account_type, "role": role})
    return {
        "access_token": token,
        "token_type": "bearer",
        "account_type": account_type,
        "user": _user_public(user),
    }


@router.post("/resend-otp")
@synchronized_store_write
def resend_otp(req: OtpResendRequest):
    email = req.email.strip().lower()
    if email not in USERS_STORE:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    purpose = (req.purpose or "register").strip().lower()
    if purpose not in {"register", "reset_password"}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Unsupported OTP purpose")
    if purpose == "reset_password" and email not in FOUNDER_EMAILS:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Password recovery is restricted to AsvaTech founders")
    if purpose == "reset_password" and USERS_STORE[email].get("account_type") != "founder":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Password recovery is restricted to AsvaTech founders")
    otp = _create_otp(email, purpose)
    resp = {
        "message": "A new 6-digit OTP has been sent.",
        "email": email,
        "account_type": _account_type(email, USERS_STORE[email]),
    }
    if _expose_otp():
        resp["dev_otp"] = otp
    return resp


@router.post("/forgot-password")
@synchronized_store_write
def forgot_password(req: ForgotPasswordRequest):
    email = req.email.strip().lower()
    user = _founder_account(email)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Founder account not found")
    otp = _create_otp(email, "reset_password")
    resp = {
        "message": "Password reset verification code sent.",
        "email": email,
        "account_type": _account_type(email, user),
    }
    if _expose_otp():
        resp["dev_otp"] = otp
    return resp


@router.post("/reset-password")
@synchronized_store_write
def reset_password(req: ResetPasswordRequest):
    email = req.email.strip().lower()
    user = _founder_account(email)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Founder account not found")
    if not _validate_otp(email, "reset_password", req.otp):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or expired OTP")
    user["password_hash"] = hash_password(req.new_password)
    user["is_verified"] = True
    save_stores()
    record_audit(email, "auth.password_reset", "founder", email)
    return {
        "message": "Password reset successful.",
        "email": email,
        "account_type": _account_type(email, user),
    }


@router.post("/login")
@legacy_router.post("/login")
def login(req: LoginRequest):
    email = req.email.strip().lower()
    user = USERS_STORE.get(email)
    logger.info("auth_login_attempt", extra={"event": "auth_login_attempt", "founder": True})
    if (
        email not in FOUNDER_EMAILS
        or not user
        or user.get("account_type") != "founder"
        or not verify_password(req.password, user.get("password_hash"))
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    if not user.get("is_verified", True):
        otp = _create_otp(email, "register")
        resp = {
            "detail": "Account not verified. Please verify OTP.",
            "requires_otp": True,
            "email": email,
            "account_type": _account_type(email, user),
        }
        if _expose_otp():
            resp["dev_otp"] = otp
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=resp)
    account_type = user.get("account_type", "founder" if email in FOUNDER_EMAILS else "client")
    role = user.get("role", "Founder" if account_type == "founder" else "Client")
    token = issue_access_token({"sub": email, "account_type": account_type, "role": role})
    return {
        "access_token": token,
        "token_type": "bearer",
        "account_type": account_type,
        "user": _user_public(user),
    }
