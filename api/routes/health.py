from fastapi import APIRouter
from db.redis_client import get_redis
from db.postgres import AsyncSessionLocal
from sqlalchemy import text
import anthropic
from config import get_settings

router = APIRouter(tags=["health"])
settings = get_settings()


@router.get("/health")
async def health_check():
    checks = {}

    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as e:
        checks["postgres"] = f"error: {str(e)}"

    try:
        r = await get_redis()
        await r.ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"error: {str(e)}"

    checks["anthropic_key_set"] = bool(settings.anthropic_api_key)
    checks["twilio_configured"] = bool(settings.twilio_account_sid)
    checks["sendgrid_configured"] = bool(settings.sendgrid_api_key)

    all_ok = checks["postgres"] == "ok" and checks["redis"] == "ok"
    return {"status": "healthy" if all_ok else "degraded", "checks": checks}


@router.get("/")
async def root():
    return {
        "service": "SJ Tenant Shield",
        "description": "Multi-agent eviction prevention system for San Jose tenants",
        "version": "1.0.0",
        "agents": [
            "IntakeAgent", "DocumentAgent", "LegalResearchAgent",
            "EligibilityAgent", "ResponseDraftingAgent",
            "AgencyCoordinationAgent", "FollowUpAgent"
        ]
    }
