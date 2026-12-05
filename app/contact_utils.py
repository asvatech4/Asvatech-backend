import re


def normalize_contact_phone(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Enter a valid WhatsApp phone number")

    phone = value.strip()
    if not phone:
        return None
    if not re.fullmatch(r"\+?[0-9\s().-]+", phone):
        raise ValueError("Enter a valid WhatsApp phone number")

    digits = re.sub(r"\D", "", phone)
    if len(digits) == 10 and digits[0] in "6789":
        return f"+91 {digits}"
    if len(digits) == 12 and digits.startswith("91") and digits[2] in "6789":
        return f"+91 {digits[2:]}"
    if phone.startswith("+") and 8 <= len(digits) <= 15:
        return phone
    raise ValueError("Enter a valid WhatsApp phone number")
