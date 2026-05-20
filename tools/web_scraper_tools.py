import asyncio
import httpx
from playwright.async_api import async_playwright, Browser, Page
from typing import Optional
from utils import get_logger

logger = get_logger(__name__)

SJ_OPEN_DATA_BASE = "https://data.sanjoseca.gov/api/3/action"


async def scrape_page_text(url: str, wait_for_selector: Optional[str] = None) -> str:
    async with async_playwright() as pw:
        browser: Browser = await pw.chromium.launch(headless=True)
        page: Page = await browser.new_page()
        try:
            await page.goto(url, timeout=30000)
            if wait_for_selector:
                await page.wait_for_selector(wait_for_selector, timeout=10000)
            await page.wait_for_load_state("networkidle", timeout=15000)
            text = await page.inner_text("body")
            return text[:8000]
        except Exception as e:
            logger.warning("scraper.page_failed", url=url, error=str(e))
            return ""
        finally:
            await browser.close()


async def fetch_sj_open_data(dataset_id: str, query_params: dict = None) -> dict:
    url = f"{SJ_OPEN_DATA_BASE}/datastore_search"
    params = {"resource_id": dataset_id, "limit": 50}
    if query_params:
        params.update(query_params)
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error("sj_open_data.failed", dataset=dataset_id, error=str(e))
        return {"error": str(e), "result": {"records": []}}


async def fetch_scc_superior_court_selfhelp() -> str:
    url = "https://www.scscourt.org/self_help/civil/eviction.shtml"
    return await scrape_page_text(url)


async def fetch_ca_courts_selfhelp(topic: str = "eviction") -> str:
    url = f"https://selfhelp.courts.ca.gov/eviction"
    return await scrape_page_text(url)


async def fetch_sj_tenant_protection_page() -> str:
    url = "https://www.sanjoseca.gov/your-government/departments-offices/housing/tenant-protection-program"
    return await scrape_page_text(url)


async def check_rental_assistance_programs() -> list[dict]:
    programs = []

    # Sacred Heart
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get("https://sacredheartcs.org/get-help/", timeout=8.0)
            if resp.status_code == 200:
                programs.append({
                    "name": "Sacred Heart Community Service",
                    "status": "active",
                    "url": "https://sacredheartcs.org/get-help/",
                    "phone": "408-278-2160"
                })
    except Exception:
        programs.append({"name": "Sacred Heart Community Service", "status": "check_directly", "phone": "408-278-2160"})

    programs.append({
        "name": "SJ Emergency Rental Assistance Program (ERAP)",
        "status": "check_directly",
        "url": "https://www.sanjoseca.gov/your-government/departments-offices/housing/emergency-rental-assistance",
        "phone": "408-975-4480",
        "note": "Check city website for current availability"
    })

    programs.append({
        "name": "211 Santa Clara County",
        "status": "active",
        "url": "https://211.org",
        "phone": "211",
        "note": "Dial 211 for live referral to rental assistance"
    })

    return programs


async def lookup_property_info(address: str, city: str = "San Jose") -> dict:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            geocode_url = f"https://nominatim.openstreetmap.org/search"
            resp = await client.get(geocode_url, params={
                "q": f"{address}, {city}, CA",
                "format": "json",
                "limit": 1,
            }, headers={"User-Agent": "SJTenantShield/1.0"})
            data = resp.json()
            if data:
                return {
                    "found": True,
                    "lat": data[0].get("lat"),
                    "lon": data[0].get("lon"),
                    "display_name": data[0].get("display_name"),
                }
    except Exception as e:
        logger.warning("property_lookup.failed", address=address, error=str(e))
    return {"found": False, "address": address}
