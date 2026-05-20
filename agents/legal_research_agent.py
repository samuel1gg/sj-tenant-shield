import json
import anthropic
from models.case import Case, LegalFinding, CaseStatus
from tools.legal_search_tools import (
    search_sj_law, get_full_sj_ordinance, get_full_ca_law, get_sj_resources
)
from tools.web_scraper_tools import fetch_sj_tenant_protection_page
from utils import get_logger
from db.postgres import save_case, log_agent_event
from config import get_settings

logger = get_logger(__name__)
settings = get_settings()

LEGAL_RESEARCH_SYSTEM = """You are a senior tenant rights attorney specializing in San Jose and California housing law.

Given a tenant's case details and relevant legal sources, identify ALL applicable laws, protections, and defenses.

For each legal finding, provide:
- statute: exact code section (e.g., "San Jose Municipal Code §17.23.1200")
- description: plain-English explanation
- applies_to_case: boolean
- tenant_rights: list of specific rights this statute gives the tenant
- landlord_obligations: list of what the landlord must do under this statute
- source_url: URL if known

Also provide:
- overall_strength: strong/moderate/weak (overall case strength)
- key_arguments: list of the 3 best legal arguments for the tenant
- legal_risks: list of risks or weaknesses in the tenant's position
- recommended_actions: prioritized list of next steps
- should_contact_attorney: boolean with reason

Return valid JSON only."""


LEGAL_TOOLS = [
    {
        "name": "search_sj_law",
        "description": "Search San Jose municipal code and CA tenant law for relevant statutes",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Legal query to search for"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "get_sj_ordinance",
        "description": "Get full text of San Jose Tenant Protection Ordinance",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "get_ca_law",
        "description": "Get California tenant law summary (AB 1482, Civil Code 1940-1954)",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": []
        }
    },
    {
        "name": "get_sj_resources",
        "description": "Get relevant San Jose legal aid resources for this case",
        "input_schema": {
            "type": "object",
            "properties": {
                "issue_types": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Types of issues (e.g. eviction defense, habitability)"
                }
            },
            "required": ["issue_types"]
        }
    },
]


class LegalResearchAgent:
    name = "legal_research_agent"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.agent_model

    async def research_case(self, case: Case) -> Case:
        logger.info("legal_research.starting", case_id=case.case_id)

        case_summary = self._build_case_summary(case)
        findings_raw, tool_calls = self._run_research_with_tools(case_summary)
        structured = self._structure_findings(findings_raw, case)

        for finding_data in structured.get("findings", []):
            finding = LegalFinding(
                statute=finding_data.get("statute", "Unknown"),
                description=finding_data.get("description", ""),
                applies_to_case=finding_data.get("applies_to_case", True),
                tenant_rights=finding_data.get("tenant_rights", []),
                landlord_obligations=finding_data.get("landlord_obligations", []),
                source_url=finding_data.get("source_url"),
            )
            case.legal_findings.append(finding)

        case.add_note(self.name, f"Case strength: {structured.get('overall_strength', 'unknown').upper()}")
        for arg in structured.get("key_arguments", []):
            case.add_note(self.name, f"Legal argument: {arg}")
        for risk in structured.get("legal_risks", []):
            case.add_note(self.name, f"Risk: {risk}")

        if structured.get("should_contact_attorney"):
            case.add_note(self.name, f"Attorney needed: {structured.get('attorney_reason', 'Complex case')}")

        case.status = CaseStatus.LEGAL_RESEARCH
        await save_case(case.model_dump(mode="json"))

        await log_agent_event(case.case_id, self.name, "legal_research_complete", {
            "findings_count": len(case.legal_findings),
            "strength": structured.get("overall_strength"),
            "tool_calls": len(tool_calls),
        })

        await self._send_legal_summary_sms(case, structured)

        logger.info("legal_research.done", case_id=case.case_id,
                    findings=len(case.legal_findings))
        return case

    def _run_research_with_tools(self, case_summary: str) -> tuple[str, list]:
        messages = [{"role": "user", "content": case_summary}]
        tool_calls_made = []
        current_messages = list(messages)

        while True:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=LEGAL_RESEARCH_SYSTEM,
                tools=LEGAL_TOOLS,
                messages=current_messages,
            )

            tool_uses = [b for b in response.content if b.type == "tool_use"]

            if not tool_uses or response.stop_reason == "end_turn":
                text = " ".join(b.text for b in response.content if b.type == "text")
                return text, tool_calls_made

            current_messages.append({"role": "assistant", "content": response.content})

            tool_results = []
            for tu in tool_uses:
                result = self._dispatch_tool(tu.name, tu.input)
                tool_calls_made.append({"tool": tu.name, "input": tu.input})
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": json.dumps(result, default=str)[:6000],
                })

            current_messages.append({"role": "user", "content": tool_results})

    def _dispatch_tool(self, tool_name: str, tool_input: dict):
        import asyncio
        if tool_name == "search_sj_law":
            return asyncio.get_event_loop().run_until_complete(
                search_sj_law(tool_input["query"])
            )
        elif tool_name == "get_sj_ordinance":
            return get_full_sj_ordinance()
        elif tool_name == "get_ca_law":
            return get_full_ca_law()
        elif tool_name == "get_sj_resources":
            return asyncio.get_event_loop().run_until_complete(
                get_sj_resources(tool_input.get("issue_types", ["eviction"]))
            )
        return {"error": f"Unknown tool: {tool_name}"}

    def _build_case_summary(self, case: Case) -> str:
        doc_violations = []
        for doc in case.documents:
            doc_violations.extend(doc.violations_found)

        return f"""
TENANT CASE FOR LEGAL RESEARCH
================================
Case ID: {case.case_id}
Urgency: {case.urgency.value}
Eviction Type: {case.eviction_type.value}

TENANT INFO:
- Name: {case.tenant.name}
- Address: {case.tenant.address}, San Jose, CA
- Monthly Rent: ${case.tenant.monthly_rent or 'Unknown'}
- Months Behind: {case.tenant.months_behind or 'N/A'}
- Household Size: {case.tenant.household_size or 'Unknown'}
- Has Children: {case.tenant.has_children}

TIMELINE:
- Notice Date: {case.notice_date}
- Court Date: {case.court_date}
- Response Deadline: {case.response_deadline}

DOCUMENT VIOLATIONS FOUND:
{chr(10).join(f'- {v}' for v in doc_violations) or '- None found yet'}

AGENT NOTES:
{chr(10).join(case.agent_notes[-5:]) if case.agent_notes else '- None'}

Please research all applicable San Jose and California tenant protection laws.
Use available tools to find the most relevant statutes and return structured findings."""

    def _structure_findings(self, raw_text: str, case: Case) -> dict:
        if not raw_text.strip():
            return {"findings": [], "overall_strength": "unknown", "key_arguments": [], "legal_risks": []}

        system = "Extract structured legal findings from the attorney analysis. Return valid JSON only."
        prompt = f"""
Attorney analysis:
{raw_text}

Extract into this JSON structure:
{{
  "findings": [
    {{"statute": "...", "description": "...", "applies_to_case": true, "tenant_rights": [], "landlord_obligations": [], "source_url": null}}
  ],
  "overall_strength": "strong|moderate|weak",
  "key_arguments": ["arg1", "arg2", "arg3"],
  "legal_risks": ["risk1"],
  "recommended_actions": ["action1"],
  "should_contact_attorney": true,
  "attorney_reason": "..."
}}"""
        response = self.client.messages.create(
            model=self.model,
            max_tokens=2048,
            system=system,
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception:
            return {"findings": [], "overall_strength": "unknown", "key_arguments": [], "legal_risks": []}

    async def _send_legal_summary_sms(self, case: Case, structured: dict) -> None:
        from tools.sms_tools import send_sms
        strength = structured.get("overall_strength", "unknown")
        args = structured.get("key_arguments", [])
        emoji = {"strong": "💪", "moderate": "⚖️", "weak": "⚠️"}.get(strength, "📋")

        msg = f"{emoji} Legal research complete for case {case.case_id}.\n\n"
        msg += f"Case strength: {strength.upper()}\n"
        if args:
            msg += f"\nYour strongest argument:\n'{args[0]}'\n"
        msg += "\nWe're now checking which assistance programs you qualify for."
        await send_sms(case.tenant.phone, msg, case_id=case.case_id)
