import base64
import hashlib
import hmac
import json
import secrets
import time
from datetime import datetime, timezone
from app.config import settings

AUTH_SECRET = settings.auth_secret
TOKEN_TTL_SECONDS = settings.token_ttl_seconds

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"{salt}${dk.hex()}"

def verify_password(password: str, stored_hash: str) -> bool:
    if not isinstance(stored_hash, str):
        return False
    try:
        salt, expected_hex = stored_hash.split("$", 1)
        if len(salt) != 32 or len(expected_hex) != 64:
            return False
    except (AttributeError, ValueError):
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return hmac.compare_digest(dk.hex(), expected_hex)

def generate_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"

def issue_access_token(payload: dict) -> str:
    body = {
        **payload,
        "exp": int(time.time()) + TOKEN_TTL_SECONDS,
        "iat": int(time.time()),
    }
    header = {"alg": "HS256", "typ": "JWT"}
    encoded_header = base64.urlsafe_b64encode(json.dumps(header, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    encoded_body = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    signing_input = f"{encoded_header}.{encoded_body}"
    signature = hmac.new(AUTH_SECRET.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    return f"{signing_input}.{encoded_signature}"

def decode_access_token(token: str) -> dict | None:
    try:
        parts = token.split(".")
        if len(parts) == 3:
            encoded_header, encoded_body, encoded_signature = parts
            header_padded = encoded_header + "=" * ((4 - len(encoded_header) % 4) % 4)
            header = json.loads(base64.urlsafe_b64decode(header_padded.encode("ascii")))
            if header.get("alg") != "HS256":
                return None
            signing_input = f"{encoded_header}.{encoded_body}"
            expected = hmac.new(AUTH_SECRET.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
            signature_padded = encoded_signature + "=" * ((4 - len(encoded_signature) % 4) % 4)
            supplied = base64.urlsafe_b64decode(signature_padded.encode("ascii"))
            if not hmac.compare_digest(supplied, expected):
                return None
        elif len(parts) == 2:
            # Accept existing app-specific tokens until they expire after deployment.
            encoded_body, encoded_signature = parts
            expected = hmac.new(AUTH_SECRET.encode("utf-8"), encoded_body.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(encoded_signature, expected):
                return None
        else:
            return None
        body_padded = encoded_body + "=" * ((4 - len(encoded_body) % 4) % 4)
        data = json.loads(base64.urlsafe_b64decode(body_padded.encode("ascii")).decode("utf-8"))
        if int(data.get("exp", 0)) <= int(time.time()):
            return None
        return data
    except Exception:
        return None

def now_utc() -> datetime:
    return datetime.now(timezone.utc)
