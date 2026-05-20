import pdfplumber
import re
import io
from datetime import datetime
from typing import Optional
from utils import get_logger

logger = get_logger(__name__)

NOTICE_PATTERNS = {
    "3_day_pay_or_quit": r"3.?day.{0,20}pay.{0,20}quit",
    "3_day_perform_or_quit": r"3.?day.{0,20}perform.{0,20}quit",
    "30_day_notice": r"30.?day.{0,20}notice",
    "60_day_notice": r"60.?day.{0,20}notice",
    "unlawful_detainer": r"unlawful\s+detainer",
    "eviction_notice": r"eviction\s+notice",
    "notice_to_vacate": r"notice\s+to\s+vacate",
    "notice_to_quit": r"notice\s+to\s+quit",
}

DATE_PATTERNS = [
    r"\b(\d{1,2})[/\-](\d{1,2})[/\-](\d{2,4})\b",
    r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),?\s+(\d{4})\b",
]

SJ_ILLEGAL_CLAUSES = [
    "waiver of right to jury trial",
    "tenant waives all rights",
    "no pets allowed without exception",
    "landlord may enter at any time",
    "no subletting under any circumstances",
    "tenant responsible for all repairs",
    "rent may be increased at any time",
]

CA_REQUIRED_DISCLOSURES = [
    "megan's law",
    "lead paint",
    "asbestos",
    "mold",
    "bed bugs",
    "military ordnance",
]


def extract_text_from_pdf(pdf_bytes: bytes) -> str:
    text_parts = []
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for page in pdf.pages:
            page_text = page.extract_text()
            if page_text:
                text_parts.append(page_text)
    return "\n".join(text_parts)


def classify_document(text: str) -> dict:
    text_lower = text.lower()
    doc_type = "unknown"
    notice_types = []

    for notice_name, pattern in NOTICE_PATTERNS.items():
        if re.search(pattern, text_lower):
            notice_types.append(notice_name)

    if notice_types:
        doc_type = "eviction_notice"
    elif "lease agreement" in text_lower or "rental agreement" in text_lower:
        doc_type = "lease_agreement"
    elif "court" in text_lower and "summons" in text_lower:
        doc_type = "court_summons"
    elif "rent increase" in text_lower:
        doc_type = "rent_increase_notice"

    return {"doc_type": doc_type, "notice_types": notice_types}


def extract_dates(text: str) -> dict[str, str]:
    dates = {}
    for pattern in DATE_PATTERNS:
        matches = re.findall(pattern, text, re.IGNORECASE)
        for match in matches:
            raw = " ".join(str(m) for m in match if m)
            dates[raw] = raw
    return dates


def extract_dollar_amounts(text: str) -> list[str]:
    return re.findall(r"\$[\d,]+(?:\.\d{2})?", text)


def find_illegal_clauses(text: str) -> list[str]:
    text_lower = text.lower()
    found = []
    for clause in SJ_ILLEGAL_CLAUSES:
        if clause in text_lower:
            found.append(clause)
    return found


def find_missing_disclosures(text: str) -> list[str]:
    text_lower = text.lower()
    missing = []
    for disclosure in CA_REQUIRED_DISCLOSURES:
        if disclosure not in text_lower:
            missing.append(disclosure)
    return missing


def extract_landlord_info(text: str) -> dict:
    landlord_match = re.search(
        r"(?:landlord|owner|property\s+manager)[:\s]+([A-Z][a-zA-Z\s,\.]+?)(?:\n|,|\.|LLC|Inc)",
        text, re.IGNORECASE
    )
    return {
        "name": landlord_match.group(1).strip() if landlord_match else "Unknown",
    }


def analyze_document(pdf_bytes: bytes, filename: str) -> dict:
    logger.info("document.analyzing", filename=filename)
    raw_text = extract_text_from_pdf(pdf_bytes)
    classification = classify_document(raw_text)
    dates = extract_dates(raw_text)
    amounts = extract_dollar_amounts(raw_text)
    illegal_clauses = find_illegal_clauses(raw_text)
    missing_disclosures = find_missing_disclosures(raw_text) if "lease" in classification["doc_type"] else []
    landlord_info = extract_landlord_info(raw_text)

    violations = []
    if illegal_clauses:
        violations.extend([f"Illegal clause found: '{c}'" for c in illegal_clauses])
    if missing_disclosures:
        violations.extend([f"Missing required disclosure: '{d}'" for d in missing_disclosures])

    result = {
        "filename": filename,
        "doc_type": classification["doc_type"],
        "notice_types": classification["notice_types"],
        "dates_found": dates,
        "amounts_found": amounts,
        "landlord_info": landlord_info,
        "violations": violations,
        "raw_text_preview": raw_text[:1500],
        "total_pages_text_length": len(raw_text),
    }
    logger.info("document.analyzed", doc_type=result["doc_type"], violations=len(violations))
    return result
