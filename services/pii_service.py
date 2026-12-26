import re

PHONE_RE = re.compile(r"(?:\+91[\s\-]?)?[6-9]\d{9}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
CARD_RE = re.compile(r"\b(?:\d[ \-]?){13,19}\b")
OTP_RE = re.compile(r"(?i)\b(?:otp|cvv|atm\s*pin|upi\s*pin)\s*(?:is|:|=)?\s*\d{3,6}\b")
HOUSE_ADDR_RE = re.compile(
    r"(?i)\b(?:flat|house|plot|b-\d+|h\.?no\.?|apt|sector|lane|street|colony|nagar)\s*[^,.\n]{0,45}"
)


def mask_phone(phone: str | None) -> str:
    if not phone:
        return "******0000"
    digits = re.sub(r"\D", "", str(phone))
    if len(digits) < 4:
        return "****"
    return f"{'*' * max(6, len(digits) - 4)}{digits[-4:]}"


def mask_email(email: str | None) -> str:
    if not email or "@" not in email:
        return ""
    local, domain = email.split("@", 1)
    return f"{local[:1]}***@{domain}"


def mask_text_for_llm(text: str) -> str:
    """Redact phone numbers, emails, card numbers, and OTP-like strings before LLM calls/logs."""
    if not text:
        return ""
    out = PHONE_RE.sub("[PHONE_REDACTED]", text)
    out = EMAIL_RE.sub("[EMAIL_REDACTED]", out)
    out = CARD_RE.sub("[CARD_REDACTED]", out)
    out = OTP_RE.sub("[SENSITIVE_CODE_REDACTED]", out)
    return out


def mask_log_text(text: str) -> str:
    out = mask_text_for_llm(text)
    out = HOUSE_ADDR_RE.sub("[ADDR_REDACTED]", out)
    return out


def contains_sensitive_payment_request(text: str) -> bool:
    return bool(CARD_RE.search(text or "") or OTP_RE.search(text or ""))
