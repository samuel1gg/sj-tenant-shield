from fastapi import APIRouter, HTTPException, Query
from agents.orchestrator import Orchestrator
from db.postgres import get_case, AsyncSessionLocal
from sqlalchemy import text
from models.case import Case
from utils import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/cases", tags=["cases"])
orchestrator = Orchestrator()


@router.get("/{case_id}")
async def get_case_status(case_id: str):
    status = await orchestrator.get_case_status(case_id)
    if not status:
        raise HTTPException(404, f"Case {case_id} not found")
    return status


@router.get("/{case_id}/full")
async def get_full_case(case_id: str):
    data = await get_case(case_id)
    if not data:
        raise HTTPException(404, f"Case {case_id} not found")
    return data


@router.get("/{case_id}/letters")
async def get_case_letters(case_id: str):
    data = await get_case(case_id)
    if not data:
        raise HTTPException(404, f"Case {case_id} not found")
    case = Case(**data)
    return {"case_id": case_id, "letters": case.drafted_letters}


@router.post("/{case_id}/send-letter-email")
async def send_letter_to_email(case_id: str, letter_index: int = Query(default=0)):
    data = await get_case(case_id)
    if not data:
        raise HTTPException(404, f"Case {case_id} not found")
    case = Case(**data)
    from agents.response_drafting_agent import ResponseDraftingAgent
    agent = ResponseDraftingAgent()
    result = await agent.send_letter_to_tenant_email(case, letter_index)
    return result


@router.get("/")
async def list_cases(
    status: str = Query(default=None),
    urgency: str = Query(default=None),
    limit: int = Query(default=20, le=100),
):
    async with AsyncSessionLocal() as session:
        query = "SELECT case_id, status, urgency, tenant_name, tenant_phone, court_date, created_at FROM cases"
        conditions = []
        params = {}
        if status:
            conditions.append("status = :status")
            params["status"] = status
        if urgency:
            conditions.append("urgency = :urgency")
            params["urgency"] = urgency
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        query += f" ORDER BY created_at DESC LIMIT {limit}"

        result = await session.execute(text(query), params)
        rows = result.fetchall()
        return [
            {
                "case_id": r[0], "status": r[1], "urgency": r[2],
                "tenant_name": r[3], "tenant_phone": r[4][:6] + "****",
                "court_date": r[5].isoformat() if r[5] else None,
                "created_at": r[6].isoformat(),
            }
            for r in rows
        ]


@router.get("/{case_id}/events")
async def get_case_events(case_id: str):
    async with AsyncSessionLocal() as session:
        result = await session.execute(text("""
            SELECT agent_name, event_type, payload, created_at
            FROM agent_events WHERE case_id = :cid ORDER BY created_at ASC
        """), {"cid": case_id})
        rows = result.fetchall()
        return [
            {"agent": r[0], "event": r[1], "payload": r[2], "timestamp": r[3].isoformat()}
            for r in rows
        ]
