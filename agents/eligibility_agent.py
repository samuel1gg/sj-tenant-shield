import json
import anthropic
from models.case import Case, EligibilityResult, CaseStatus
from tools.legal_search_tools import get_sj_resources
from tools.web_scraper_tools import check_rental_assistance_programs
from utils import get_logger
from db.postgres import save_case, log_agent_event
from config import get_settings
from datetime import datetime

logger = get_logger(__name__)
settings = get_settings()

# 2026 Santa Clara County AMI limits (approximate)
AMI_2026 = {
    1: 95400,
    2: 109000,
    3: 122600,
    4: 136200,
    5: 147100,
    6: 158000,
    7: 168900,
    8: 179800,
}

ELIGIBILITY_SYSTEM = """You are a housing benefits specialist for San Jose, CA.

Given a tenant's case profile, determine eligibility for ALL available assistance programs.

Programs to evaluate:
1. City of San Jose Emergency Rental Assistance (ERAP) - up to $10,000, must be below 80% AMI
2. Sacred Heart Community Service Emergency Aid - up to 2 months rent, income-based
3. HomeFirst Homelessness Prevention - at risk of homelessness, any income
4. Bay Area Legal Aid Free Legal Representation - income below 200% poverty line
5. Law Foundation of Silicon Valley - income below 200% poverty, priority for families/seniors/DV survivors
6. San Jose Rent Stabilization Program (if covered unit) - no income requirement
7. Santa Clara County General Assistance - low-income emergency aid
8. 211 Referral Services - connects to all county programs
9. California COVID/Hardship Protections - if applicable
10. Section 8/HCV Waitlist - long-term housing assistance

For each program return:
- eligible: true/false/unknown
- confidence: high/medium/low
- reason: explanation
- max_assistance_amount: number or null
- application_steps: list of specific steps
- deadline: date string or null
- priority_level: 1-5 (1 = apply immediately)

Return JSON only."""


class EligibilityAgent:
    name = "eligibility_agent"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.agent_model

    async def check_eligibility(self, case: Case) -> Case:
        logger.info("eligibility.checking", case_id=case.case_id)

        ami_percent = self._calculate_ami_percent(case)
        poverty_percent = self._calculate_poverty_percent(case)
        programs_available = await check_rental_assistance_programs()
        resources = await get_sj_resources(["eviction defense", "rental assistance", "legal aid"])

        eligibility_results = self._run_eligibility_check(case, ami_percent, poverty_percent, programs_available)

        for result_data in eligibility_results.get("programs", []):
            result = EligibilityResult(
                program_name=result_data.get("program_name", "Unknown Program"),
                agency=result_data.get("agency", "Unknown"),
                eligible=result_data.get("eligible", False),
                reason=result_data.get("reason", ""),
                max_assistance=result_data.get("max_assistance_amount"),
                contact_info=result_data.get("contact_info", ""),
                application_url=result_data.get("application_url"),
            )
            if result_data.get("deadline"):
                try:
                    from dateutil import parser as dateparser
                    result.deadline = dateparser.parse(result_data["deadline"], fuzzy=True)
                except Exception:
                    pass
            case.eligibility_results.append(result)

        total_eligible = sum(1 for r in case.eligibility_results if r.eligible)
        max_relief = sum(r.max_assistance or 0 for r in case.eligibility_results if r.eligible and r.max_assistance)

        case.add_note(self.name, f"Eligible for {total_eligible} program(s). Max potential relief: ${max_relief:,.0f}")
        case.status = CaseStatus.ELIGIBILITY_CHECK
        await save_case(case.model_dump(mode="json"))

        await log_agent_event(case.case_id, self.name, "eligibility_complete", {
            "total_programs_checked": len(case.eligibility_results),
            "eligible_count": total_eligible,
            "max_relief": max_relief,
            "ami_percent": ami_percent,
        })

        await self._notify_tenant(case, total_eligible, max_relief, eligibility_results)

        logger.info("eligibility.done", case_id=case.case_id, eligible=total_eligible, max_relief=max_relief)
        return case

    def _run_eligibility_check(self, case: Case, ami_percent: float | None, poverty_percent: float | None, programs: list) -> dict:
        prompt = f"""
TENANT PROFILE:
- Name: {case.tenant.name}
- Address: {case.tenant.address}, San Jose, CA
- Monthly Rent: ${case.tenant.monthly_rent or 'Unknown'}
- Months Behind: {case.tenant.months_behind or 0}
- Household Size: {case.tenant.household_size or 1}
- Annual Income: ${case.tenant.annual_income or 'Unknown'}
- AMI Percentage: {ami_percent or 'Unknown'}%
- Poverty Percentage: {poverty_percent or 'Unknown'}%
- Has Children: {case.tenant.has_children}
- Has Disabilities: {case.tenant.has_disabilities}
- Eviction Type: {case.eviction_type.value}
- Urgency: {case.urgency.value}
- Court Date: {case.court_date}

AVAILABLE PROGRAMS (live check):
{json.dumps(programs, indent=2)}

Evaluate ALL programs and return JSON:
{{
  "programs": [
    {{
      "program_name": "...",
      "agency": "...",
      "eligible": true/false,
      "confidence": "high/medium/low",
      "reason": "...",
      "max_assistance_amount": 5000,
      "contact_info": "...",
      "application_url": "...",
      "deadline": "...",
      "application_steps": ["step1", "step2"],
      "priority_level": 1
    }}
  ]
}}"""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=3000,
            system=ELIGIBILITY_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )

        try:
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception as e:
            logger.error("eligibility.parse_failed", error=str(e))
            return {"programs": []}

    def _calculate_ami_percent(self, case: Case) -> float | None:
        if not case.tenant.annual_income or not case.tenant.household_size:
            return None
        household = min(case.tenant.household_size, 8)
        ami = AMI_2026.get(household, AMI_2026[4])
        return round((case.tenant.annual_income / ami) * 100, 1)

    def _calculate_poverty_percent(self, case: Case) -> float | None:
        if not case.tenant.annual_income or not case.tenant.household_size:
            return None
        # 2026 federal poverty level (approximate)
        fpl_base = 15060
        fpl_per_person = 5380
        household = case.tenant.household_size or 1
        fpl = fpl_base + (fpl_per_person * (household - 1))
        return round((case.tenant.annual_income / fpl) * 100, 1)

    async def _notify_tenant(self, case: Case, total_eligible: int, max_relief: float, results: dict) -> None:
        from tools.sms_tools import send_sms

        msg = f"✅ Eligibility check done for case {case.case_id}.\n\n"

        if total_eligible > 0:
            msg += f"🎉 You may qualify for {total_eligible} assistance program(s)!\n"
            if max_relief > 0:
                msg += f"💰 Potential relief: up to ${max_relief:,.0f}\n\n"

            # Top priority program
            programs = sorted(results.get("programs", []), key=lambda x: x.get("priority_level", 99))
            eligible_programs = [p for p in programs if p.get("eligible")]
            if eligible_programs:
                top = eligible_programs[0]
                msg += f"Most urgent: {top['program_name']}\n"
                steps = top.get("application_steps", [])
                if steps:
                    msg += f"First step: {steps[0]}\n"
        else:
            msg += "We didn't find direct eligibility for current programs, but we're still drafting your legal response and connecting you with free attorneys.\n"

        msg += "\nWe're now preparing your response letter to the landlord."
        await send_sms(case.tenant.phone, msg, case_id=case.case_id)
