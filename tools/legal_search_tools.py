import hashlib
import httpx
from typing import Optional
from config import get_settings
from utils import get_logger
from db.redis_client import cache_legal_result, get_cached_legal_result
from db.vector_store import search_legal_docs

logger = get_logger(__name__)
settings = get_settings()

SJ_TENANT_PROTECTION_ORDINANCE = """
San Jose Tenant Protection Ordinance (SJTPO) – Key Provisions:

1. JUST CAUSE FOR EVICTION (Applies to units built before 1995, rented 12+ months):
   - Non-payment of rent (must give 3-day notice)
   - Substantial breach of lease (30-day notice required first)
   - Nuisance (must give written warning first)
   - Unauthorized subletting
   - Owner move-in (must pay 3 months relocation assistance)
   - Substantial rehab (must pay 3 months + relocation assistance)
   - Demolition (must pay 6 months relocation assistance)

2. RENT STABILIZATION (Units covered under Measure J):
   - Applies to multi-family units built before Nov 13, 1979
   - Rent increases capped at 5% per year (CPI-based)
   - Any increase above cap requires Rental Hearing Officer approval
   - Landlord must provide 30-day written notice for any increase

3. RELOCATION ASSISTANCE:
   - No-fault evictions: minimum 3 months rent
   - Low-income tenants (80% AMI): 6 months rent
   - Long-term tenants (10+ years): additional 1 month per year over 10

4. NOTICE REQUIREMENTS:
   - 3-day pay or quit: Must specify exact amount owed, no overcharging allowed
   - 30-day notice: For month-to-month tenancies under 1 year
   - 60-day notice: For tenancies over 1 year (state law, CA Civil Code 1946.1)

5. HABITABILITY (CA Civil Code 1941):
   - Landlord must maintain: roof, plumbing, heating, electrical, windows
   - Tenant may withhold rent if uninhabitable (Repair and Deduct – max 1 month rent)
   - City can cite landlord and impose fines

6. PROHIBITED RETALIATORY ACTIONS:
   - Cannot raise rent or serve eviction within 180 days of tenant:
     * Filing a complaint with the city
     * Organizing other tenants
     * Requesting repairs
     * Contacting a government agency
"""

CA_TENANT_LAW_SUMMARY = """
California Tenant Rights – Key Statutes:

CA CIVIL CODE 1940-1954 (Habitability):
- Landlord must provide habitable dwelling
- Tenant repair-and-deduct remedy: up to one month's rent for critical repairs
- Landlord has 30 days to fix serious habitability issues

AB 1482 (Tenant Protection Act of 2019):
- Statewide just cause eviction protection for units 15+ years old
- Rent increase cap: 5% + local CPI, max 10% per year
- Does NOT apply if: single-family home (with proper notice), condo, built after 2009

CA CODE OF CIVIL PROCEDURE 1161 (Unlawful Detainer):
- 3-Day Notice must state exact rent amount owed
- If notice is defective (wrong amount, wrong date) – grounds for dismissal
- Tenant has right to cure within notice period

CA CIVIL CODE 1950.5 (Security Deposits):
- Max 2 months rent (unfurnished), 3 months (furnished)
- Must return within 21 days of move-out with itemized statement
- If wrongfully withheld: tenant may sue for 2x amount

CCP 1179 (COVID-19 Protections Extension):
- Hardship declaration protections still apply in some jurisdictions
- Contact local housing authority for current status

JUST CAUSE (AB 1482):
- At-fault: non-payment, lease violation, illegal activity, refusal to sign renewal
- No-fault: owner move-in, renovation, demolition, withdrawal from rental market
- No-fault requires relocation assistance equal to one month's rent
"""

SJ_RESOURCES = [
    {
        "name": "Bay Area Legal Aid – San Jose",
        "phone": "408-400-6080",
        "email": "intake@baylegal.org",
        "address": "480 N. 1st Street, Suite 300, San Jose, CA 95112",
        "services": ["eviction defense", "unlawful detainer", "habitability", "discrimination"],
        "eligibility": "income-based (usually under 200% poverty level)",
        "url": "https://baylegal.org",
    },
    {
        "name": "Law Foundation of Silicon Valley",
        "phone": "408-280-2424",
        "email": "info@lawfoundation.org",
        "address": "152 N. 3rd Street, Suite 400, San Jose, CA 95112",
        "services": ["eviction defense", "housing discrimination", "tenant rights", "domestic violence housing"],
        "eligibility": "low-income, priority for families and seniors",
        "url": "https://www.lawfoundation.org",
    },
    {
        "name": "SJ Office of Tenant Protections",
        "phone": "408-975-4480",
        "email": "housinginfo@sanjoseca.gov",
        "address": "200 E. Santa Clara St., 5th Floor, San Jose, CA 95113",
        "services": ["rent stabilization", "just cause complaints", "relocation assistance"],
        "eligibility": "all San Jose tenants",
        "url": "https://www.sanjoseca.gov/your-government/departments-offices/housing/tenant-protection-program",
    },
    {
        "name": "HomeFirst Services",
        "phone": "408-539-2100",
        "email": "info@homefirstscc.org",
        "services": ["emergency rental assistance", "homelessness prevention"],
        "eligibility": "households at risk of homelessness",
        "url": "https://homefirstscc.org",
    },
    {
        "name": "Sacred Heart Community Service",
        "phone": "408-278-2160",
        "email": "info@sacredheartcs.org",
        "services": ["rental assistance", "utility assistance", "food pantry"],
        "eligibility": "Santa Clara County residents, income-based",
        "url": "https://sacredheartcs.org",
    },
    {
        "name": "Santa Clara County Superior Court – Self Help Center",
        "phone": "408-882-2900",
        "address": "191 N. 1st Street, San Jose, CA 95113",
        "services": ["court forms", "unlawful detainer response guidance", "self-representation"],
        "eligibility": "all",
        "url": "https://www.scscourt.org/self_help/selfhelp.shtml",
    },
]


def _hash_query(query: str) -> str:
    return hashlib.md5(query.lower().encode()).hexdigest()


async def search_sj_law(query: str) -> dict:
    cache_key = _hash_query(f"sj_law:{query}")
    cached = await get_cached_legal_result(cache_key)
    if cached:
        logger.info("legal_search.cache_hit", query=query[:60])
        return cached

    # Search vector store for relevant legal docs
    vector_results = await search_legal_docs(query, n_results=5)

    # Build response with static law + vector results
    result = {
        "query": query,
        "sj_ordinance_relevant_sections": _extract_relevant_sections(query, SJ_TENANT_PROTECTION_ORDINANCE),
        "ca_law_relevant_sections": _extract_relevant_sections(query, CA_TENANT_LAW_SUMMARY),
        "vector_results": vector_results,
    }
    await cache_legal_result(cache_key, result)
    return result


async def get_sj_resources(issue_types: list[str], income_eligible: bool = True) -> list[dict]:
    relevant = []
    for resource in SJ_RESOURCES:
        services = resource.get("services", [])
        for issue in issue_types:
            if any(issue.lower() in s.lower() for s in services):
                relevant.append(resource)
                break
    return relevant if relevant else SJ_RESOURCES[:3]


async def scrape_sj_rental_assistance_availability() -> dict:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(
                "https://www.sanjoseca.gov/your-government/departments-offices/housing",
                headers={"User-Agent": "SJTenantShield/1.0 (tenant-assistance-bot)"}
            )
            return {
                "status": "scraped",
                "url": str(response.url),
                "note": "Live scraping disabled in demo mode. Using known resource data.",
            }
    except Exception as e:
        logger.warning("legal_search.scrape_failed", error=str(e))
        return {"status": "unavailable", "note": str(e)}


def _extract_relevant_sections(query: str, document: str) -> list[str]:
    query_terms = set(query.lower().split())
    sections = document.split("\n\n")
    scored = []
    for section in sections:
        if not section.strip():
            continue
        section_lower = section.lower()
        score = sum(1 for term in query_terms if term in section_lower)
        if score > 0:
            scored.append((score, section.strip()))
    scored.sort(reverse=True)
    return [s[1] for s in scored[:4]]


def get_full_sj_ordinance() -> str:
    return SJ_TENANT_PROTECTION_ORDINANCE


def get_full_ca_law() -> str:
    return CA_TENANT_LAW_SUMMARY
