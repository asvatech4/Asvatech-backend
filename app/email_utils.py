import re

from app.seed_real import REAL_TEAM


_PARENTHESIZED_EMAIL = re.compile(r"\(([^()\s]+@[^()\s]+)\)")
_EMAIL_TOKEN = re.compile(r"[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?)+", re.IGNORECASE)


def normalize_email_input(value: object) -> str | None:
    """Normalize an email or founder display label before EmailStr validation."""
    if value is None:
        return None
    if not isinstance(value, str):
        return value  # Let Pydantic produce the normal type error.

    candidate = value.strip()
    if not candidate:
        return None

    match = _PARENTHESIZED_EMAIL.search(candidate)
    if match:
        return match.group(1).strip().lower()
    match = _EMAIL_TOKEN.search(candidate)
    if match:
        return match.group(0).strip().lower()

    normalized_label = " ".join(candidate.split()).casefold()
    for founder in REAL_TEAM:
        name = str(founder.get("name") or "").strip()
        email = str(founder.get("email") or "").strip()
        if name and email and " ".join(name.split()).casefold() == normalized_label:
            return email.lower()

    return candidate.lower()
