import json
import anthropic
from models.case import Case, CaseStatus
from tools.email_tools import format_tenant_letter_html, send_email
from utils import get_logger
from db.postgres import save_case, log_agent_event
from config import get_settings
from datetime import datetime

logger = get_logger(__name__)
settings = get_settings()

DRAFTING_SYSTEM = """You are a tenant rights attorney drafting legal correspondence for a San Jose tenant.

Draft a formal, legally grounded response letter that:
1. Asserts the tenant's rights under cited statutes
2. Challenges any procedural defects in the notice
3. States the tenant's position clearly
4. Cites specific San Jose Municipal Code and California Civil Code sections
5. Requests specific actions from the landlord
6. Is professional but firm

The letter should:
- Be in standard business letter format
- Cite 3-5 specific statutes
- Include a clear statement of disputed facts
- Request a written response within 7 days
- Warn of legal consequences for continuing the unlawful action
- Not make threats, but state facts and legal rights

Format the body of the letter only (no date/address header, no signature block — those are added separately).
The tone should be: assertive, factual, legally precise, professional."""

UNLAWFUL_DETAINER_RESPONSE_SYSTEM = """You are a tenant rights attorney drafting a formal response to an Unlawful Detainer (eviction lawsuit) filed in Santa Clara County Superior Court.

Draft a formal UD response (Answer to Complaint) that:
1. States which allegations are admitted, denied, or unknown
2. Lists all affirmative defenses available (procedural defects, retaliatory eviction, habitability, waiver)
3. Requests a jury trial if appropriate
4. Raises all applicable San Jose tenant protection defenses
5. Is formatted for California court filing

Return JSON with:
- answer_body: the full legal answer text
- affirmative_defenses: list of specific defenses raised
- jury_trial_demanded: boolean
- key_deadlines: what the tenant must do and by when
- self_representation_guidance: step-by-step for filing themselves
- attorney_required: boolean (true if complex)"""


class ResponseDraftingAgent:
    name = "response_drafting_agent"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.agent_model

    async def draft_all_documents(self, case: Case) -> Case:
        logger.info("drafting.starting", case_id=case.case_id)

        has_ud = any("unlawful_detainer" in doc.doc_type for doc in case.documents)
        has_eviction_notice = any("eviction_notice" in doc.doc_type for doc in case.documents)

        if has_eviction_notice and not has_ud:
            letter = self._draft_landlord_response_letter(case)
            case.drafted_letters.append({
                "type": "landlord_response_letter",
                "created_at": datetime.utcnow().isoformat(),
                "body": letter,
                "status": "ready",
            })
            case.add_note(self.name, "Drafted landlord response letter")

        if has_ud:
            ud_response = self._draft_ud_answer(case)
            case.drafted_letters.append({
                "type": "ud_court_answer",
                "created_at": datetime.utcnow().isoformat(),
                "body": ud_response.get("answer_body", ""),
                "defenses": ud_response.get("affirmative_defenses", []),
                "filing_guidance": ud_response.get("self_representation_guidance", ""),
                "status": "ready",
            })
            case.add_note(self.name, f"Drafted UD Answer with {len(ud_response.get('affirmative_defenses', []))} defenses")

        repair_needed = self._check_habitability_issues(case)
        if repair_needed:
            repair_demand = self._draft_repair_demand(case)
            case.drafted_letters.append({
                "type": "repair_demand_letter",
                "created_at": datetime.utcnow().isoformat(),
                "body": repair_demand,
                "status": "ready",
            })
            case.add_note(self.name, "Drafted repair demand letter (habitability issues noted)")

        case.status = CaseStatus.DRAFTING_RESPONSE
        await save_case(case.model_dump(mode="json"))

        await log_agent_event(case.case_id, self.name, "drafting_complete", {
            "documents_drafted": len(case.drafted_letters),
            "types": [d["type"] for d in case.drafted_letters],
        })

        await self._send_tenant_next_steps(case)

        logger.info("drafting.done", case_id=case.case_id, docs=len(case.drafted_letters))
        return case

    def _draft_landlord_response_letter(self, case: Case) -> str:
        legal_findings_text = "\n".join([
            f"- {f.statute}: {f.description}"
            for f in case.legal_findings if f.applies_to_case
        ])
        violations_text = "\n".join([
            violation
            for doc in case.documents
            for violation in doc.violations_found
        ])

        prompt = f"""
CASE DETAILS:
- Tenant: {case.tenant.name}
- Address: {case.tenant.address}, San Jose, CA {case.tenant.zip_code}
- Monthly Rent: ${case.tenant.monthly_rent or 'Unknown'}
- Eviction Type: {case.eviction_type.value}
- Urgency: {case.urgency.value}

APPLICABLE LAWS:
{legal_findings_text or 'San Jose Tenant Protection Ordinance, CA Civil Code 1940-1954, AB 1482'}

VIOLATIONS/DEFECTS FOUND:
{violations_text or 'Notice requires further review'}

TENANT RIGHTS TO ASSERT:
{chr(10).join([right for f in case.legal_findings for right in f.tenant_rights][:8]) or 'Right to habitable dwelling, right to proper notice'}

Draft the body of a formal response letter from the tenant to their landlord."""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=2000,
            system=DRAFTING_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text.strip()

    def _draft_ud_answer(self, case: Case) -> dict:
        defenses = []
        for finding in case.legal_findings:
            defenses.extend(finding.tenant_rights[:2])

        prompt = f"""
UNLAWFUL DETAINER CASE:
- Tenant: {case.tenant.name}
- Address: {case.tenant.address}, San Jose, CA
- Court Date: {case.court_date}
- Eviction Type: {case.eviction_type.value}

LEGAL FINDINGS:
{json.dumps([f.model_dump() for f in case.legal_findings[:5]], indent=2, default=str)}

DOCUMENT VIOLATIONS:
{json.dumps([v for doc in case.documents for v in doc.violations_found], indent=2)}

Draft the UD Answer for this tenant."""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=3000,
            system=UNLAWFUL_DETAINER_RESPONSE_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        try:
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception:
            return {
                "answer_body": response.content[0].text,
                "affirmative_defenses": defenses[:5],
                "jury_trial_demanded": True,
                "self_representation_guidance": "Visit Santa Clara County Court Self Help at 191 N. 1st St, San Jose",
                "attorney_required": True,
            }

    def _draft_repair_demand(self, case: Case) -> str:
        prompt = f"""
Tenant: {case.tenant.name}
Address: {case.tenant.address}, San Jose, CA
Relevant notes: {'; '.join(case.agent_notes[-3:])}

Draft a formal habitability repair demand letter under California Civil Code 1941
and the implied warranty of habitability. Cite specific statutes."""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=1200,
            system=DRAFTING_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )
        return response.content[0].text.strip()

    def _check_habitability_issues(self, case: Case) -> bool:
        notes_lower = " ".join(case.agent_notes).lower()
        habitability_keywords = ["mold", "heat", "plumbing", "leak", "pest", "rodent",
                                 "habitab", "repair", "broken", "unsafe", "water"]
        return any(kw in notes_lower for kw in habitability_keywords)

    async def send_letter_to_tenant_email(self, case: Case, letter_index: int = 0) -> dict:
        if not case.tenant.email or not case.drafted_letters:
            return {"success": False, "reason": "no email or no letters"}

        letter = case.drafted_letters[letter_index]
        landlord_name = "Your Landlord/Property Manager"
        for doc in case.documents:
            if doc.doc_type in ["eviction_notice", "lease_agreement"]:
                landlord_name = "Landlord"
                break

        html = format_tenant_letter_html(
            tenant_name=case.tenant.name,
            landlord_name=landlord_name,
            address=case.tenant.address,
            body=letter["body"].replace("\n", "<br>"),
            case_id=case.case_id,
        )

        return await send_email(
            to_email=case.tenant.email,
            subject=f"Your Response Letter – SJ Tenant Shield Case {case.case_id}",
            html_body=html,
            case_id=case.case_id,
        )

    async def _send_tenant_next_steps(self, case: Case) -> None:
        from tools.sms_tools import send_sms
        letter_types = [d["type"] for d in case.drafted_letters]
        msg = f"📄 Documents ready for case {case.case_id}:\n\n"
        if "landlord_response_letter" in letter_types:
            msg += "✉️ Response letter to landlord\n"
        if "ud_court_answer" in letter_types:
            msg += "⚖️ Court Answer (Unlawful Detainer response)\n"
        if "repair_demand_letter" in letter_types:
            msg += "🔧 Repair demand letter\n"
        msg += "\nWe're now contacting legal aid agencies on your behalf. Stay close to your phone."
        await send_sms(case.tenant.phone, msg, case_id=case.case_id)
