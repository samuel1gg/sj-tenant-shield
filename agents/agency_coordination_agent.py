import json
import anthropic
from models.case import Case, AgencyContact, CaseStatus
from tools.email_tools import notify_agency
from tools.legal_search_tools import SJ_RESOURCES
from utils import get_logger
from db.postgres import save_case, log_agent_event
from config import get_settings
from datetime import datetime

logger = get_logger(__name__)
settings = get_settings()

COORDINATION_SYSTEM = """You are a case coordinator at SJ Tenant Shield.

Given a tenant's case, determine which agencies to contact and draft personalized, professional outreach emails.

For each agency contact, determine:
1. Is this agency relevant to this specific case?
2. What is the priority (1 = contact immediately, 2 = within 24h, 3 = within 48h)?
3. What specific services can they provide?
4. What case details should be included in the email?
5. What action are we requesting from them?

Return JSON with:
- agencies_to_contact: list of {agency_name, email, priority, services_needed, action_requested, email_body_summary}
- skip_agencies: list of agency names to skip and why
- coordination_notes: overall notes about agency coordination strategy"""


class AgencyCoordinationAgent:
    name = "agency_coordination_agent"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.agent_model

    async def coordinate_agencies(self, case: Case) -> Case:
        logger.info("agency.coordination_starting", case_id=case.case_id)

        coordination_plan = self._build_coordination_plan(case)
        agencies_to_contact = coordination_plan.get("agencies_to_contact", [])

        contacted = 0
        for agency_plan in sorted(agencies_to_contact, key=lambda x: x.get("priority", 99)):
            if agency_plan.get("priority", 99) > 2 and case.urgency.value not in ["critical", "high"]:
                continue

            agency_email = self._get_agency_email(agency_plan["agency_name"])
            if not agency_email:
                case.add_note(self.name, f"Skipped {agency_plan['agency_name']}: email not found")
                continue

            situation_summary = self._build_situation_summary(case, agency_plan)

            result = await notify_agency(
                agency_name=agency_plan["agency_name"],
                agency_email=agency_email,
                case_id=case.case_id,
                tenant_name=case.tenant.name,
                tenant_phone=case.tenant.phone,
                situation_summary=situation_summary,
                urgency=case.urgency.value,
            )

            contact_record = AgencyContact(
                agency_name=agency_plan["agency_name"],
                email=agency_email,
                contacted_at=datetime.utcnow(),
                response_received=False,
                notes=agency_plan.get("action_requested", ""),
            )
            case.agencies_contacted.append(contact_record)

            if result.get("success"):
                contacted += 1
                case.add_note(self.name, f"Contacted {agency_plan['agency_name']}: {agency_plan.get('action_requested', '')}")
            else:
                case.add_note(self.name, f"Failed to contact {agency_plan['agency_name']}: {result.get('error', 'Unknown error')}")

        await self._contact_sj_housing_dept(case)

        if case.urgency.value == "critical" and case.court_date:
            await self._emergency_escalation(case)

        case.status = CaseStatus.AGENCY_COORDINATION
        await save_case(case.model_dump(mode="json"))

        await log_agent_event(case.case_id, self.name, "agency_coordination_complete", {
            "agencies_contacted": contacted,
            "agencies_planned": len(agencies_to_contact),
        })

        await self._notify_tenant(case, contacted)

        logger.info("agency.coordination_done", case_id=case.case_id, contacted=contacted)
        return case

    def _build_coordination_plan(self, case: Case) -> dict:
        eligible_programs = [r.program_name for r in case.eligibility_results if r.eligible]
        prompt = f"""
TENANT CASE:
- ID: {case.case_id}
- Name: {case.tenant.name}
- Address: {case.tenant.address}
- Urgency: {case.urgency.value}
- Eviction Type: {case.eviction_type.value}
- Court Date: {case.court_date}
- Monthly Rent: ${case.tenant.monthly_rent or 'Unknown'}
- Has Children: {case.tenant.has_children}
- Has Disabilities: {case.tenant.has_disabilities}

ELIGIBLE PROGRAMS:
{json.dumps(eligible_programs, indent=2)}

AVAILABLE AGENCIES:
{json.dumps([{k: v for k, v in r.items() if k != 'url'} for r in SJ_RESOURCES], indent=2)}

LEGAL FINDINGS COUNT: {len(case.legal_findings)}
DOCUMENTS VIOLATIONS: {sum(len(d.violations_found) for d in case.documents)}
DRAFTED LETTERS: {[d['type'] for d in case.drafted_letters]}

Determine which agencies to contact and how."""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=2000,
            system=COORDINATION_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )

        try:
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception as e:
            logger.error("agency.plan_parse_failed", error=str(e))
            return {
                "agencies_to_contact": [
                    {"agency_name": "Bay Area Legal Aid", "email": settings.bay_area_legal_aid_email, "priority": 1,
                     "action_requested": "Emergency eviction defense consultation"}
                ]
            }

    def _build_situation_summary(self, case: Case, agency_plan: dict) -> str:
        lines = [
            f"This tenant needs: {agency_plan.get('services_needed', 'general assistance')}",
            f"Eviction type: {case.eviction_type.value}",
            f"Urgency: {case.urgency.value}",
        ]
        if case.court_date:
            lines.append(f"Court date: {case.court_date.strftime('%B %d, %Y')}")
        if case.tenant.monthly_rent:
            lines.append(f"Monthly rent: ${case.tenant.monthly_rent:,.0f}")
        if case.tenant.has_children:
            lines.append("Household includes minor children.")
        violations = sum(len(d.violations_found) for d in case.documents)
        if violations:
            lines.append(f"Document analysis found {violations} potential violation(s) of tenant rights.")
        if case.legal_findings:
            lines.append(f"We identified {len(case.legal_findings)} applicable legal protection(s).")
        lines.append(f"\nRequested action: {agency_plan.get('action_requested', 'Please contact tenant ASAP')}")
        return "\n".join(lines)

    def _get_agency_email(self, agency_name: str) -> str | None:
        agency_email_map = {
            "Bay Area Legal Aid": settings.bay_area_legal_aid_email,
            "Bay Area Legal Aid – San Jose": settings.bay_area_legal_aid_email,
            "SJ Office of Tenant Protections": settings.sj_housing_dept_email,
            "San Jose Office of Tenant Protections": settings.sj_housing_dept_email,
            "Law Foundation of Silicon Valley": "info@lawfoundation.org",
            "HomeFirst Services": "info@homefirstscc.org",
            "Sacred Heart Community Service": "info@sacredheartcs.org",
            "San Jose Mediation": settings.sj_mediation_email,
        }
        for key, email in agency_email_map.items():
            if key.lower() in agency_name.lower() or agency_name.lower() in key.lower():
                return email
        return None

    async def _contact_sj_housing_dept(self, case: Case) -> None:
        from tools.email_tools import send_email
        subject = f"Tenant Protection Case {case.case_id} – {case.urgency.value.upper()} – {case.eviction_type.value}"
        html = f"""
        <h2>SJ Tenant Shield – Case Notification</h2>
        <p><strong>Case:</strong> {case.case_id}</p>
        <p><strong>Tenant Address:</strong> {case.tenant.address}</p>
        <p><strong>Eviction Type:</strong> {case.eviction_type.value}</p>
        <p><strong>Urgency:</strong> {case.urgency.value.upper()}</p>
        <p><strong>Issues found:</strong> {sum(len(d.violations_found) for d in case.documents)} potential violations</p>
        <p>Please review this case and contact the tenant if a formal investigation is warranted.</p>
        """
        await send_email(
            to_email=settings.sj_housing_dept_email,
            subject=subject,
            html_body=html,
            case_id=case.case_id,
        )

    async def _emergency_escalation(self, case: Case) -> None:
        from tools.email_tools import send_email
        from tools.sms_tools import send_sms
        from utils.helpers import days_until

        days = days_until(case.court_date) if case.court_date else 0

        subject = f"🚨 EMERGENCY – Court Date in {days} Days – Case {case.case_id}"
        html = f"""
        <h1 style="color:red;">⚠️ EMERGENCY EVICTION CASE</h1>
        <p><strong>Court date in {days} day(s)</strong></p>
        <p>Case: {case.case_id} | Tenant: {case.tenant.name} | {case.tenant.phone}</p>
        <p>Address: {case.tenant.address}</p>
        <p>Please call this tenant TODAY.</p>
        """

        for email in [settings.bay_area_legal_aid_email, "info@lawfoundation.org"]:
            await send_email(
                to_email=email,
                subject=subject,
                html_body=html,
                case_id=case.case_id,
            )

        await send_sms(
            case.tenant.phone,
            f"🚨 URGENT: Court date in {days} day(s). Bay Area Legal Aid has been alerted. "
            f"Call them NOW: 408-400-6080. Tell them your case is {case.case_id}.",
            case_id=case.case_id,
        )

    async def _notify_tenant(self, case: Case, contacted: int) -> None:
        from tools.sms_tools import send_sms
        agencies = [a.agency_name for a in case.agencies_contacted]
        msg = f"📞 We've reached out to {contacted} organization(s) on your behalf:\n\n"
        for agency in agencies[:4]:
            msg += f"• {agency}\n"
        msg += "\nThey'll contact you directly. Your follow-up schedule is now set — we'll check in with you regularly."
        await send_sms(case.tenant.phone, msg, case_id=case.case_id)
