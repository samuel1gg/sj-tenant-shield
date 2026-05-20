import json
import anthropic
from models.case import Case, DocumentRecord, CaseStatus
from tools.document_tools import analyze_document
from utils import get_logger
from db.postgres import save_case, log_agent_event
from config import get_settings
import uuid
from datetime import datetime

logger = get_logger(__name__)
settings = get_settings()

DOCUMENT_ANALYSIS_SYSTEM = """You are a legal document analyst specializing in California tenant law and San Jose housing ordinances.

You will receive a structured analysis of a tenant document along with the raw text excerpt.

Your job is to:
1. Identify the exact type of document and its legal implications
2. Find ALL violations of tenant rights (San Jose Tenant Protection Ordinance, CA Civil Code, AB 1482)
3. Find any procedural defects that could invalidate the document (wrong dates, amounts, missing information)
4. Extract all critical deadlines and key dates
5. Determine if this notice is legally valid
6. Provide specific tenant rights that apply

Be precise and cite specific laws. Format your response as JSON with these fields:
- document_summary: string
- is_legally_valid: boolean
- validity_issues: list of strings explaining why it may be invalid
- tenant_rights_violated: list of {right, statute, description}
- critical_deadlines: list of {deadline, date_text, consequence}
- landlord_violations: list of strings
- recommended_defenses: list of strings
- urgency_assessment: critical/high/medium/low
- next_steps: list of ordered action items"""


class DocumentAgent:
    name = "document_agent"

    def __init__(self):
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        self.model = settings.agent_model

    async def analyze_uploaded_document(self, case: Case, pdf_bytes: bytes, filename: str) -> Case:
        logger.info("document_agent.analyzing", case_id=case.case_id, filename=filename)

        raw_analysis = analyze_document(pdf_bytes, filename)
        doc_id = str(uuid.uuid4())[:8]

        claude_analysis = self._run_claude_analysis(raw_analysis, case)

        doc_record = DocumentRecord(
            doc_id=doc_id,
            doc_type=raw_analysis.get("doc_type", "unknown"),
            filename=filename,
            upload_time=datetime.utcnow(),
            analysis_summary=claude_analysis.get("document_summary", ""),
            violations_found=(
                raw_analysis.get("violations", []) +
                claude_analysis.get("tenant_rights_violated", [])
            ),
            raw_text=raw_analysis.get("raw_text_preview", ""),
        )

        for deadline_info in claude_analysis.get("critical_deadlines", []):
            try:
                from dateutil import parser as dateparser
                parsed = dateparser.parse(deadline_info.get("date_text", ""), fuzzy=True)
                if parsed:
                    doc_record.key_dates[deadline_info.get("deadline", "unknown")] = parsed
            except Exception:
                pass

        case.documents.append(doc_record)

        if not claude_analysis.get("is_legally_valid", True):
            case.add_note(
                self.name,
                f"NOTICE MAY BE LEGALLY INVALID: {'; '.join(claude_analysis.get('validity_issues', []))}"
            )

        for defense in claude_analysis.get("recommended_defenses", []):
            case.add_note(self.name, f"Defense strategy: {defense}")

        urgency = claude_analysis.get("urgency_assessment", "medium")
        if urgency == "critical":
            from models.case import UrgencyLevel
            case.urgency = UrgencyLevel.CRITICAL

        case.status = CaseStatus.DOCUMENT_REVIEW
        await save_case(case.model_dump(mode="json"))

        await log_agent_event(case.case_id, self.name, "document_analyzed", {
            "doc_type": doc_record.doc_type,
            "violations": len(doc_record.violations_found),
            "is_valid": claude_analysis.get("is_legally_valid"),
            "urgency": urgency,
        })

        await self._notify_tenant_of_findings(case, claude_analysis)

        logger.info("document_agent.done", case_id=case.case_id,
                    violations=len(doc_record.violations_found))
        return case

    def _run_claude_analysis(self, raw_analysis: dict, case: Case) -> dict:
        prompt = f"""
Document Analysis Results:
{json.dumps(raw_analysis, indent=2, default=str)}

Tenant Context:
- Address: {case.tenant.address}
- Monthly Rent: ${case.tenant.monthly_rent or 'Unknown'}
- Months Behind: {case.tenant.months_behind or 'Unknown'}
- Eviction Type: {case.eviction_type.value}

Analyze this document under San Jose tenant protection laws and California law."""

        response = self.client.messages.create(
            model=self.model,
            max_tokens=2048,
            system=DOCUMENT_ANALYSIS_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
        )

        try:
            text = response.content[0].text.strip()
            if "```" in text:
                text = text.split("```")[1].lstrip("json").strip()
            return json.loads(text)
        except Exception as e:
            logger.error("document_agent.parse_failed", error=str(e))
            return {
                "document_summary": raw_analysis.get("doc_type", "Document analyzed"),
                "is_legally_valid": True,
                "validity_issues": [],
                "tenant_rights_violated": [],
                "critical_deadlines": [],
                "landlord_violations": [],
                "recommended_defenses": [],
                "urgency_assessment": "medium",
                "next_steps": ["Consult with a legal aid attorney"],
            }

    async def _notify_tenant_of_findings(self, case: Case, analysis: dict) -> None:
        from tools.sms_tools import send_sms
        findings = []

        if not analysis.get("is_legally_valid", True):
            findings.append("⚠️ Your notice may have legal defects that could protect you!")

        violations = analysis.get("tenant_rights_violated", [])
        if violations:
            findings.append(f"📋 We found {len(violations)} potential violation(s) of your tenant rights.")

        defenses = analysis.get("recommended_defenses", [])
        if defenses:
            findings.append(f"🛡️ You may have {len(defenses)} defense(s) available.")

        deadlines = analysis.get("critical_deadlines", [])
        if deadlines:
            findings.append(f"⏰ Critical deadline: {deadlines[0].get('date_text', 'See details')}")

        if findings:
            msg = f"Document review complete for case {case.case_id}:\n\n" + "\n".join(findings)
            msg += "\n\nWe're now researching your legal options. More info coming soon."
            await send_sms(case.tenant.phone, msg, case_id=case.case_id)
