import re
import uuid
from datetime import datetime, timezone
from typing import Any


def generate_case_id() -> str:
    return f"SJ-{datetime.now(timezone.utc).strftime('%Y%m%d')}-{str(uuid.uuid4())[:8].upper()}"


def normalize_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 10:
        return f"+1{digits}"
    if len(digits) == 11 and digits[0] == "1":
        return f"+{digits}"
    return f"+{digits}"


def truncate_text(text: str, max_chars: int = 4000) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "...[truncated]"


def clean_address(address: str) -> str:
    return re.sub(r"\s+", " ", address.strip().title())


def extract_dollar_amounts(text: str) -> list[float]:
    matches = re.findall(r"\$[\d,]+(?:\.\d{2})?", text)
    return [float(m.replace("$", "").replace(",", "")) for m in matches]


def days_until(target_date: datetime) -> int:
    now = datetime.now(timezone.utc)
    if target_date.tzinfo is None:
        target_date = target_date.replace(tzinfo=timezone.utc)
    delta = target_date - now
    return max(0, delta.days)


def sanitize_for_log(data: dict[str, Any]) -> dict[str, Any]:
    sensitive = {"ssn", "password", "token", "key", "secret"}
    return {k: "***" if any(s in k.lower() for s in sensitive) else v for k, v in data.items()}
