import json
from datetime import datetime
from models.case import Case, TenantInfo, UrgencyLevel, EvictionType, CaseStatus
from utils import generate_case_id, normalize_phone, get_logger
from db.redis_client import get_conversation_history, set_conversation_history
from db.postgres import save_case
from db.vector_store import store_case_embedding
from tools.sms_tools import send_sms, INTAKE_WELCOME, CONFIRMATION_MSG
from config import get_settings
import anthropic

logger = get_logger(__name__)
settings = get_settings()

INTAKE_SYSTEM = """You are the intake specialist for SJ Tenant Shield, a free legal aid service for San Jose tenants.

Your job is to extract structured information from an incoming tenant SMS message.

Extract the following fields (use null if not mentioned):
- name: tenant's name
- address: their rental address in San Jose
- monthly_rent: monthly rent amount (number only)
- months_behind: how many months behind on rent (if applicable)
- issue_type: one of [non_payment, lease_violation, no_fault, owner_move_in, nuisance, rent_increase, habitability, unknown]
- court_date_mentioned: true/false
- court_date_text: exact text about court date if mentioned
- urgency_indicators: list of phrases suggesting urgency
- household_size: number of people in household
- has_children: true/false
- primary_language: detected or stated language
- summary: 2-sentence summary of their situation

Be compassionate. This person is in a housing crisis.

Return ONLY valid JSON."""

TRIAGE_SYSTEM = """You are triaging a tenant eviction case for urgency level.

Based on the case details, determine:
1. urgency: critical (court < 5 days), high (court < 14 days or 3-day notice), medium (30/60 day notice), low (general inquiry)
2. eviction_type: non_payment, lease_violation, no_fault, owner_move_in, nuisance, unknown
3. immediate_actions: list of 2-3 things the tenant should do RIGHT NOW

Return valid JSON only."""


class IntakeAgent:
    name = "intake_agent"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.agent_model

    async def handle_new_sms(self, from_phone: str, message_body: str) -> Case:
        logger.info("intake.new_sms", phone=from_phone[:8] + "****")

        history = await get_conversation_history(from_phone)

        if not history:
            await send_sms(from_phone, INTAKE_WELCOME)
            history = [{"role": "user", "content": message_body}]
        else:
            history.append({"role": "user", "content": message_body})

        await set_conversation_history(from_phone, history)

        extracted = self._extract_intake_info(message_body)
        triage = self._triage_case(extracted, message_body)

        case_id = generate_case_id()
        phone = normalize_phone(from_phone)

        tenant = TenantInfo(
            name=extracted.get("name") or "Unknown",
            phone=phone,
            address=extracted.get("address") or "San Jose, CA",
            monthly_rent=extracted.get("monthly_rent"),
            months_behind=extracted.get("months_behind"),
            household_size=extracted.get("household_size"),
            has_children=extracted.get("has_children", False),
            primary_language=extracted.get("primary_language", "English"),
        )

        court_date = None
        if extracted.get("court_date_mentioned") and extracted.get("court_date_text"):
            court_date = self._parse_date_hint(extracted["court_date_text"])

        urgency_map = {
            "critical": UrgencyLevel.CRITICAL,
            "high": UrgencyLevel.HIGH,
            "medium": UrgencyLevel.MEDIUM,
            "low": UrgencyLevel.LOW,
        }
        eviction_map = {
            "non_payment": EvictionType.NON_PAYMENT,
            "lease_violation": EvictionType.LEASE_VIOLATION,
            "no_fault": EvictionType.NO_FAULT,
            "owner_move_in": EvictionType.OWNER_MOVE_IN,
            "nuisance": EvictionType.NUISANCE,
        }

        case = Case(
            case_id=case_id,
            status=CaseStatus.INTAKE,
            urgency=urgency_map.get(triage.get("urgency", "medium"), UrgencyLevel.MEDIUM),
            eviction_type=eviction_map.get(triage.get("eviction_type", "unknown"), EvictionType.UNKNOWN),
            tenant=tenant,
            court_date=court_date,
        )
        case.add_note(self.name, f"Intake via SMS. Extracted: {extracted.get('summary', 'No summary')}")
        if triage.get("immediate_actions"):
            case.add_note(self.name, f"Immediate actions: {'; '.join(triage['immediate_actions'])}")

        await save_case(case.model_dump(mode="json"))

        embedding_text = f"{tenant.name} {tenant.address} {message_body} {extracted.get('summary', '')}"
        await store_case_embedding(case_id, embedding_text, {
            "case_id": case_id,
            "urgency": case.urgency.value,
            "eviction_type": case.eviction_type.value,
            "status": case.status.value,
        })

        confirmation = CONFIRMATION_MSG.format(case_id=case_id)
        await send_sms(from_phone, confirmation, case_id=case_id)

        if case.urgency in [UrgencyLevel.CRITICAL, UrgencyLevel.HIGH]:
            from tools.sms_tools import ESCALATION_MSG
            await send_sms(from_phone, ESCALATION_MSG, case_id=case_id)

        immediate_advice = self._build_immediate_advice(triage, case)
        if immediate_advice:
            await send_sms(from_phone, immediate_advice, case_id=case_id)

        logger.info("intake.case_created", case_id=case_id, urgency=case.urgency.value)
        return case

    def _extract_intake_info(self, message: str) -> dict:
        response = self.client.messages.create(
            model=self.model,
            max_tokens=1024,
            system=INTAKE_SYSTEM,
            messages=[{"role": "user", "content": message}],
        )
        try:
            text = response.content[0].text.strip()
            if text.startswith("```"):
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            return json.loads(text)
        except Exception as e:
            logger.error("intake.parse_failed", error=str(e))
            return {"summary": message[:200], "issue_type": "unknown"}

    def _triage_case(self, extracted: dict, raw_message: str) -> dict:
        prompt = f"""
Case details:
{json.dumps(extracted, indent=2)}

Raw message: {raw_message}

Triage this case."""
        response = self.client.messages.create(
            model=self.model,
            max_tokens=512,
            system=TRIAGE_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception:
            return {"urgency": "medium", "eviction_type": "unknown", "immediate_actions": []}

    def _parse_date_hint(self, date_text: str) -> datetime | None:
        try:
            from dateutil import parser as dateparser
            return dateparser.parse(date_text, fuzzy=True)
        except Exception:
            return None

    def _build_immediate_advice(self, triage: dict, case: Case) -> str:
        actions = triage.get("immediate_actions", [])
        if not actions:
            return ""
        lines = ["⚡ Immediate steps you should take:"]
        for i, action in enumerate(actions[:3], 1):
            lines.append(f"{i}. {action}")
        lines.append(f"\nYour case ID is {case.case_id}. Save this!")
        return "\n".join(lines)
