import anthropic
import asyncio
from models.case import Case, CaseStatus, UrgencyLevel
from agents.intake_agent import IntakeAgent
from agents.document_agent import DocumentAgent
from agents.legal_research_agent import LegalResearchAgent
from agents.eligibility_agent import EligibilityAgent
from agents.response_drafting_agent import ResponseDraftingAgent
from agents.agency_coordination_agent import AgencyCoordinationAgent
from agents.followup_agent import FollowUpAgent
from db.postgres import save_case, get_case, log_agent_event
from db.redis_client import set_case_state, get_case_state, publish_case_event
from utils import get_logger
from config import get_settings

logger = get_logger(__name__)
settings = get_settings()

ORCHESTRATOR_SYSTEM = """You are the head orchestrator of SJ Tenant Shield, a multi-agent system that helps San Jose tenants facing eviction.

You manage a pipeline of specialized agents:
1. IntakeAgent - collects tenant info via SMS
2. DocumentAgent - analyzes legal documents
3. LegalResearchAgent - finds applicable laws and defenses
4. EligibilityAgent - checks assistance program eligibility
5. ResponseDraftingAgent - drafts legal letters and court responses
6. AgencyCoordinationAgent - contacts legal aid and assistance orgs
7. FollowUpAgent - schedules and manages ongoing communication

Your job is to:
- Determine the correct sequence of agents based on case details
- Handle errors and decide whether to retry or skip steps
- Ensure critical cases (court date < 5 days) get emergency treatment
- Maintain case state and ensure no step is skipped

For each case, decide:
- Which agents to run and in what order
- Whether any agents can run in parallel
- Whether to skip agents based on case specifics
- How to handle failures

Return your decision as JSON:
{
  "pipeline": ["agent1", "agent2", ...],
  "parallel_groups": [["agent_a", "agent_b"]],
  "skip_agents": {"agent_name": "reason"},
  "emergency_protocol": boolean,
  "reasoning": "explanation"
}"""


class Orchestrator:
    name = "orchestrator"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.orchestrator_model

        # Initialize all agents
        self.intake = IntakeAgent()
        self.document = DocumentAgent()
        self.legal = LegalResearchAgent()
        self.eligibility = EligibilityAgent()
        self.drafting = ResponseDraftingAgent()
        self.agency = AgencyCoordinationAgent()
        self.followup = FollowUpAgent()

    async def handle_incoming_sms(self, from_phone: str, message_body: str) -> Case:
        logger.info("orchestrator.new_sms", phone=from_phone[:6] + "****")
        case = await self.intake.handle_new_sms(from_phone, message_body)
        asyncio.create_task(self._run_full_pipeline(case))
        return case

    async def handle_document_upload(self, case_id: str, pdf_bytes: bytes, filename: str) -> Case:
        case_data = await get_case(case_id)
        if not case_data:
            raise ValueError(f"Case {case_id} not found")
        case = Case(**case_data)
        case = await self.document.analyze_uploaded_document(case, pdf_bytes, filename)
        asyncio.create_task(self._run_post_document_pipeline(case))
        return case

    async def handle_tenant_reply(self, from_phone: str, reply_body: str) -> str:
        from db.redis_client import get_conversation_history
        history = await get_conversation_history(from_phone)

        case_id = None
        for msg in reversed(history):
            content = msg.get("content", "")
            if "SJ-" in content:
                import re
                match = re.search(r"SJ-\d{8}-[A-Z0-9]{8}", content)
                if match:
                    case_id = match.group(0)
                    break

        if not case_id:
            return await self._handle_unknown_sender(from_phone, reply_body)

        case_data = await get_case(case_id)
        if not case_data:
            return "We couldn't find your case. Please contact us at 408-975-4480."

        case = Case(**case_data)
        return await self.followup.handle_tenant_reply(case, reply_body)

    async def _run_full_pipeline(self, case: Case) -> None:
        logger.info("orchestrator.pipeline_start", case_id=case.case_id, urgency=case.urgency.value)

        await publish_case_event(case.case_id, {"event": "pipeline_started", "urgency": case.urgency.value})

        pipeline_decision = self._decide_pipeline(case)
        logger.info("orchestrator.pipeline_decided",
                    case_id=case.case_id,
                    pipeline=pipeline_decision.get("pipeline"),
                    emergency=pipeline_decision.get("emergency_protocol"))

        try:
            case = await self.legal.research_case(case)
            await publish_case_event(case.case_id, {"event": "legal_research_done"})

            case = await self.eligibility.check_eligibility(case)
            await publish_case_event(case.case_id, {"event": "eligibility_done"})

            case = await self.drafting.draft_all_documents(case)
            await publish_case_event(case.case_id, {"event": "drafting_done"})

            case = await self.agency.coordinate_agencies(case)
            await publish_case_event(case.case_id, {"event": "agencies_contacted"})

            await self.followup.setup_followup_schedule(case)
            await publish_case_event(case.case_id, {"event": "pipeline_complete"})

            case.status = CaseStatus.FOLLOW_UP
            await save_case(case.model_dump(mode="json"))

            await log_agent_event(case.case_id, self.name, "pipeline_complete", {
                "steps_completed": 5,
                "agencies_contacted": len(case.agencies_contacted),
                "letters_drafted": len(case.drafted_letters),
                "findings": len(case.legal_findings),
                "eligible_programs": sum(1 for r in case.eligibility_results if r.eligible),
            })

            logger.info("orchestrator.pipeline_complete", case_id=case.case_id)

        except Exception as e:
            logger.error("orchestrator.pipeline_failed", case_id=case.case_id, error=str(e))
            await self._handle_pipeline_failure(case, str(e))

    async def _run_post_document_pipeline(self, case: Case) -> None:
        logger.info("orchestrator.post_document_pipeline", case_id=case.case_id)
        try:
            case = await self.legal.research_case(case)
            case = await self.eligibility.check_eligibility(case)
            case = await self.drafting.draft_all_documents(case)
            case = await self.agency.coordinate_agencies(case)
            await self.followup.setup_followup_schedule(case)
            case.status = CaseStatus.FOLLOW_UP
            await save_case(case.model_dump(mode="json"))
            logger.info("orchestrator.post_document_done", case_id=case.case_id)
        except Exception as e:
            logger.error("orchestrator.post_document_failed", case_id=case.case_id, error=str(e))
            await self._handle_pipeline_failure(case, str(e))

    def _decide_pipeline(self, case: Case) -> dict:
        prompt = f"""
New case to pipeline:
- Case ID: {case.case_id}
- Urgency: {case.urgency.value}
- Eviction Type: {case.eviction_type.value}
- Court Date: {case.court_date}
- Has Documents: {len(case.documents) > 0}
- Status: {case.status.value}

What's the optimal pipeline order and any special handling?"""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=512,
            system=ORCHESTRATOR_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )

        try:
            import json
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception:
            return {
                "pipeline": ["legal", "eligibility", "drafting", "agency", "followup"],
                "emergency_protocol": case.urgency == UrgencyLevel.CRITICAL,
                "reasoning": "Default pipeline"
            }

    async def _handle_pipeline_failure(self, case: Case, error: str) -> None:
        from tools.sms_tools import send_sms
        from tools.email_tools import send_email

        case.add_note(self.name, f"PIPELINE ERROR: {error[:200]}")
        await save_case(case.model_dump(mode="json"))

        await send_sms(
            case.tenant.phone,
            f"We're processing your case {case.case_id} and ran into a technical issue. "
            f"We'll continue manually. For urgent help call Bay Area Legal Aid: 408-400-6080.",
            case_id=case.case_id,
        )

        await send_email(
            to_email=settings.from_email,
            subject=f"Pipeline Failure – Case {case.case_id}",
            html_body=f"<h2>Pipeline Failed</h2><p>Case: {case.case_id}</p><p>Error: {error}</p>",
        )

    async def _handle_unknown_sender(self, phone: str, message: str) -> str:
        from tools.sms_tools import send_sms, INTAKE_WELCOME
        await send_sms(phone, INTAKE_WELCOME)
        return INTAKE_WELCOME

    async def get_case_status(self, case_id: str) -> dict | None:
        case_data = await get_case(case_id)
        if not case_data:
            return None
        case = Case(**case_data)
        return {
            "case_id": case.case_id,
            "status": case.status.value,
            "urgency": case.urgency.value,
            "eviction_type": case.eviction_type.value,
            "court_date": case.court_date.isoformat() if case.court_date else None,
            "documents": len(case.documents),
            "legal_findings": len(case.legal_findings),
            "eligible_programs": sum(1 for r in case.eligibility_results if r.eligible),
            "agencies_contacted": len(case.agencies_contacted),
            "letters_drafted": len(case.drafted_letters),
            "created_at": case.created_at.isoformat(),
            "updated_at": case.updated_at.isoformat(),
        }
