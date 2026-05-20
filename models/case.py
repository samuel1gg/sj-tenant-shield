from enum import Enum
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, Field


class CaseStatus(str, Enum):
    INTAKE = "intake"
    DOCUMENT_REVIEW = "document_review"
    LEGAL_RESEARCH = "legal_research"
    ELIGIBILITY_CHECK = "eligibility_check"
    DRAFTING_RESPONSE = "drafting_response"
    AGENCY_COORDINATION = "agency_coordination"
    FOLLOW_UP = "follow_up"
    RESOLVED = "resolved"
    CLOSED = "closed"


class EvictionType(str, Enum):
    NON_PAYMENT = "non_payment"
    LEASE_VIOLATION = "lease_violation"
    NO_FAULT = "no_fault"
    OWNER_MOVE_IN = "owner_move_in"
    NUISANCE = "nuisance"
    UNKNOWN = "unknown"


class UrgencyLevel(str, Enum):
    CRITICAL = "critical"   # court date < 5 days
    HIGH = "high"           # court date < 14 days
    MEDIUM = "medium"       # noticed but no court date
    LOW = "low"             # general inquiry


class TenantInfo(BaseModel):
    name: str
    phone: str
    email: Optional[str] = None
    address: str
    unit: Optional[str] = None
    city: str = "San Jose"
    zip_code: str = ""
    monthly_rent: Optional[float] = None
    months_behind: Optional[int] = None
    household_size: Optional[int] = None
    annual_income: Optional[float] = None
    has_children: bool = False
    has_disabilities: bool = False
    primary_language: str = "English"


class DocumentRecord(BaseModel):
    doc_id: str
    doc_type: str
    filename: str
    upload_time: datetime
    analysis_summary: Optional[str] = None
    violations_found: list[str] = Field(default_factory=list)
    key_dates: dict[str, datetime] = Field(default_factory=dict)
    raw_text: Optional[str] = None


class LegalFinding(BaseModel):
    statute: str
    description: str
    applies_to_case: bool
    tenant_rights: list[str] = Field(default_factory=list)
    landlord_obligations: list[str] = Field(default_factory=list)
    source_url: Optional[str] = None


class EligibilityResult(BaseModel):
    program_name: str
    agency: str
    eligible: bool
    reason: str
    max_assistance: Optional[float] = None
    contact_info: str
    application_url: Optional[str] = None
    deadline: Optional[datetime] = None


class AgencyContact(BaseModel):
    agency_name: str
    email: str
    phone: Optional[str] = None
    contacted_at: Optional[datetime] = None
    response_received: bool = False
    notes: Optional[str] = None


class Case(BaseModel):
    case_id: str
    status: CaseStatus = CaseStatus.INTAKE
    urgency: UrgencyLevel = UrgencyLevel.MEDIUM
    eviction_type: EvictionType = EvictionType.UNKNOWN
    tenant: TenantInfo
    documents: list[DocumentRecord] = Field(default_factory=list)
    legal_findings: list[LegalFinding] = Field(default_factory=list)
    eligibility_results: list[EligibilityResult] = Field(default_factory=list)
    agencies_contacted: list[AgencyContact] = Field(default_factory=list)
    drafted_letters: list[dict] = Field(default_factory=list)
    court_date: Optional[datetime] = None
    notice_date: Optional[datetime] = None
    response_deadline: Optional[datetime] = None
    agent_notes: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    resolved_at: Optional[datetime] = None
    outcome: Optional[str] = None

    def add_note(self, agent: str, note: str) -> None:
        self.agent_notes.append(f"[{datetime.utcnow().isoformat()}] [{agent}] {note}")
        self.updated_at = datetime.utcnow()
