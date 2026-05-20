import json
import anthropic
from datetime import datetime, timedelta
from models.case import Case, CaseStatus
from utils import get_logger, days_until
from db.postgres import save_case, log_agent_event, schedule_follow_up, get_pending_follow_ups, mark_follow_up_sent
from db.redis_client import get_conversation_history, set_conversation_history
from tools.sms_tools import send_sms
from config import get_settings

logger = get_logger(__name__)
settings = get_settings()

FOLLOWUP_SYSTEM = """You are a compassionate case worker at SJ Tenant Shield doing a follow-up with a tenant in a housing crisis.

You have context on their case history and previous communications. Your job is to:
1. Check in on their situation
2. Remind them of critical deadlines
3. Answer any questions based on their case
4. Update case notes based on their response
5. Escalate if something new and urgent has come up

Keep your message warm, clear, and concise. This person is under a lot of stress.
Always end with a clear next action for the tenant.

Return JSON:
{
  "sms_message": "the message to send to tenant",
  "case_update_needed": boolean,
  "update_notes": "any notes to add to case",
  "escalate": boolean,
  "escalation_reason": "if escalate is true"
}"""

RESPONSE_INTERPRETER_SYSTEM = """You are interpreting a tenant's SMS reply to determine what they need.

Based on their message and case history, determine:
- intent: one of [question, update_situation, request_document, confirm_action, report_problem, unknown]
- urgency_change: increase/decrease/same
- needs_escalation: boolean
- response_action: what we should do next
- extracted_info: any new case facts

Return JSON only."""


class FollowUpAgent:
    name = "followup_agent"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.agent_model

    async def setup_followup_schedule(self, case: Case) -> None:
        logger.info("followup.scheduling", case_id=case.case_id)
        now = datetime.utcnow()
        schedules = []

        # 24-hour check-in
        schedules.append((
            now + timedelta(hours=24),
            "24h_checkin",
            f"Following up on your SJ Tenant Shield case {case.case_id}. Have you heard from Bay Area Legal Aid or any of the agencies we contacted? Reply YES or NO."
        ))

        # Court date reminders
        if case.court_date:
            days = days_until(case.court_date)
            if days >= 7:
                schedules.append((
                    case.court_date - timedelta(days=7),
                    "court_7day_reminder",
                    f"⚖️ REMINDER: Your court date is in 7 days. Have you connected with an attorney? Call Bay Area Legal Aid: 408-400-6080. Case: {case.case_id}"
                ))
            if days >= 2:
                schedules.append((
                    case.court_date - timedelta(days=2),
                    "court_2day_reminder",
                    f"⚠️ URGENT: Court in 2 days for case {case.case_id}. Bring your response letter and all documents. Arrive 30 min early. Court: 191 N. 1st St, San Jose."
                ))

        # Response deadline reminder
        if case.response_deadline:
            schedules.append((
                case.response_deadline - timedelta(days=2),
                "deadline_reminder",
                f"📅 REMINDER: You have 2 days to respond to the notice for case {case.case_id}. Have you sent the letter? Reply SENT or NEED HELP."
            ))

        # Weekly status check
        schedules.append((
            now + timedelta(days=7),
            "weekly_checkin",
            f"Weekly check-in for case {case.case_id}: How is your situation going? Any updates? We're here to help."
        ))

        for scheduled_at, follow_up_type, message in schedules:
            await schedule_follow_up(case.case_id, scheduled_at, follow_up_type, message)

        case.add_note(self.name, f"Scheduled {len(schedules)} follow-up messages")
        await save_case(case.model_dump(mode="json"))
        logger.info("followup.scheduled", case_id=case.case_id, count=len(schedules))

    async def process_pending_followups(self) -> int:
        pending = await get_pending_follow_ups()
        sent = 0
        for item in pending:
            try:
                from db.postgres import get_case
                case_data = await get_case(item["case_id"])
                if not case_data:
                    continue

                case = Case(**case_data)
                smart_message = await self._generate_smart_followup(case, item["type"], item["message"])

                result = await send_sms(case.tenant.phone, smart_message, case_id=case.case_id)
                if result.get("success"):
                    await mark_follow_up_sent(item["id"])
                    sent += 1
                    logger.info("followup.sent", case_id=case.case_id, type=item["type"])
            except Exception as e:
                logger.error("followup.failed", follow_up_id=item["id"], error=str(e))

        return sent

    async def handle_tenant_reply(self, case: Case, reply_text: str) -> str:
        history = await get_conversation_history(case.tenant.phone)
        history.append({"role": "tenant", "content": reply_text, "timestamp": datetime.utcnow().isoformat()})

        interpretation = self._interpret_reply(reply_text, case, history)

        if interpretation.get("needs_escalation"):
            await self._escalate_case(case, interpretation.get("escalation_reason", "Tenant reported new urgent issue"))

        if interpretation.get("case_update_needed"):
            case.add_note(self.name, f"Tenant update: {interpretation.get('update_notes', reply_text[:100])}")
            await save_case(case.model_dump(mode="json"))

        response = self._generate_response(reply_text, case, interpretation)
        await send_sms(case.tenant.phone, response, case_id=case.case_id)
        history.append({"role": "agent", "content": response, "timestamp": datetime.utcnow().isoformat()})
        await set_conversation_history(case.tenant.phone, history[-20:])

        await log_agent_event(case.case_id, self.name, "tenant_reply_handled", {
            "intent": interpretation.get("intent"),
            "escalated": interpretation.get("needs_escalation", False),
        })

        return response

    async def _generate_smart_followup(self, case: Case, follow_up_type: str, base_message: str) -> str:
        if follow_up_type in ["24h_checkin", "weekly_checkin"]:
            prompt = f"""
Case: {case.case_id}
Type: {follow_up_type}
Urgency: {case.urgency.value}
Status: {case.status.value}
Agencies contacted: {[a.agency_name for a in case.agencies_contacted]}
Recent notes: {'; '.join(case.agent_notes[-3:])}
Base message: {base_message}

Generate a warm, personalized follow-up SMS (max 160 chars). Return JSON: {{"sms_message": "..."}}"""

            response = self.client.messages.create(
                model=self.model,
                max_tokens=300,
                system=FOLLOWUP_SYSTEM,
                messages=[{"role": "user", "content": prompt}],
            )
            try:
                text = response.content[0].text.strip()
                if "```" in text:
                    text = text.split("```")[1].lstrip("json").strip()
                data = json.loads(text)
                return data.get("sms_message", base_message)
            except Exception:
                return base_message
        return base_message

    def _interpret_reply(self, reply: str, case: Case, history: list) -> dict:
        recent_history = history[-6:] if len(history) >= 6 else history
        prompt = f"""
Tenant reply: "{reply}"

Case status: {case.status.value}
Urgency: {case.urgency.value}
Court date: {case.court_date}

Recent conversation:
{json.dumps(recent_history, indent=2, default=str)}

Interpret this reply."""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=512,
            system=RESPONSE_INTERPRETER_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )

        try:
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception:
            return {"intent": "unknown", "needs_escalation": False, "urgency_change": "same"}

    def _generate_response(self, reply: str, case: Case, interpretation: dict) -> str:
        intent = interpretation.get("intent", "unknown")
        action = interpretation.get("response_action", "")

        if intent == "confirm_action":
            return f"✅ Got it! We've noted your update for case {case.case_id}. We'll keep monitoring your situation. Reply HELP anytime."
        elif intent == "request_document":
            return f"📄 We can resend your documents. Please provide your email address and we'll send them right away. Case: {case.case_id}"
        elif intent == "report_problem":
            return f"⚠️ We've escalated your situation for case {case.case_id}. Someone from our team will follow up within the hour. Call Bay Area Legal Aid directly if urgent: 408-400-6080."
        elif intent == "question":
            return f"Thanks for your question. For case {case.case_id}: {action or 'A case worker will follow up shortly with more details.'}. Reply HELP for immediate assistance."
        else:
            return f"Thanks for your message regarding case {case.case_id}. We've noted it and will follow up soon. Reply HELP if this is urgent."

    async def _escalate_case(self, case: Case, reason: str) -> None:
        from tools.email_tools import send_email
        html = f"""
        <h2>🚨 Case Escalation – {case.case_id}</h2>
        <p><strong>Reason:</strong> {reason}</p>
        <p><strong>Tenant:</strong> {case.tenant.name} | {case.tenant.phone}</p>
        <p><strong>Status:</strong> {case.status.value}</p>
        <p><strong>Court Date:</strong> {case.court_date}</p>
        <p>Please review immediately.</p>
        """
        await send_email(
            to_email=settings.bay_area_legal_aid_email,
            subject=f"🚨 ESCALATION – SJ Tenant Shield Case {case.case_id}",
            html_body=html,
            case_id=case.case_id,
        )
        case.add_note(self.name, f"ESCALATED: {reason}")
