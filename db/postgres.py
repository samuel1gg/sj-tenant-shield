import json
from datetime import datetime
from typing import Optional
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy import text
from config import get_settings
from utils import get_logger

logger = get_logger(__name__)
settings = get_settings()

engine = create_async_engine(settings.database_url, echo=False, pool_pre_ping=True)
AsyncSessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS cases (
                case_id TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'intake',
                urgency TEXT NOT NULL DEFAULT 'medium',
                eviction_type TEXT NOT NULL DEFAULT 'unknown',
                tenant_name TEXT NOT NULL,
                tenant_phone TEXT NOT NULL,
                tenant_email TEXT,
                tenant_address TEXT NOT NULL,
                monthly_rent FLOAT,
                court_date TIMESTAMP,
                notice_date TIMESTAMP,
                response_deadline TIMESTAMP,
                data JSONB NOT NULL DEFAULT '{}',
                created_at TIMESTAMP NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
                resolved_at TIMESTAMP,
                outcome TEXT
            )
        """))
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS sms_messages (
                id SERIAL PRIMARY KEY,
                case_id TEXT REFERENCES cases(case_id),
                direction TEXT NOT NULL,
                from_number TEXT NOT NULL,
                to_number TEXT NOT NULL,
                body TEXT NOT NULL,
                sent_at TIMESTAMP NOT NULL DEFAULT NOW(),
                twilio_sid TEXT
            )
        """))
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS emails_sent (
                id SERIAL PRIMARY KEY,
                case_id TEXT REFERENCES cases(case_id),
                recipient TEXT NOT NULL,
                subject TEXT NOT NULL,
                body TEXT NOT NULL,
                sent_at TIMESTAMP NOT NULL DEFAULT NOW(),
                sendgrid_id TEXT
            )
        """))
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS agent_events (
                id SERIAL PRIMARY KEY,
                case_id TEXT REFERENCES cases(case_id),
                agent_name TEXT NOT NULL,
                event_type TEXT NOT NULL,
                payload JSONB,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            )
        """))
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS follow_up_schedule (
                id SERIAL PRIMARY KEY,
                case_id TEXT REFERENCES cases(case_id),
                scheduled_at TIMESTAMP NOT NULL,
                follow_up_type TEXT NOT NULL,
                message TEXT NOT NULL,
                sent BOOLEAN DEFAULT FALSE,
                sent_at TIMESTAMP
            )
        """))
    logger.info("database.initialized")


async def save_case(case_data: dict) -> None:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            existing = await session.execute(
                text("SELECT case_id FROM cases WHERE case_id = :cid"),
                {"cid": case_data["case_id"]}
            )
            tenant = case_data.get("tenant", {})
            params = {
                "cid": case_data["case_id"],
                "status": case_data.get("status", "intake"),
                "urgency": case_data.get("urgency", "medium"),
                "eviction_type": case_data.get("eviction_type", "unknown"),
                "tenant_name": tenant.get("name", ""),
                "tenant_phone": tenant.get("phone", ""),
                "tenant_email": tenant.get("email"),
                "tenant_address": tenant.get("address", ""),
                "monthly_rent": tenant.get("monthly_rent"),
                "court_date": case_data.get("court_date"),
                "notice_date": case_data.get("notice_date"),
                "response_deadline": case_data.get("response_deadline"),
                "data": json.dumps(case_data),
                "updated_at": datetime.utcnow(),
                "outcome": case_data.get("outcome"),
            }
            if existing.fetchone():
                await session.execute(text("""
                    UPDATE cases SET status=:status, urgency=:urgency, eviction_type=:eviction_type,
                    monthly_rent=:monthly_rent, court_date=:court_date, notice_date=:notice_date,
                    response_deadline=:response_deadline, data=:data::jsonb, updated_at=:updated_at,
                    outcome=:outcome WHERE case_id=:cid
                """), params)
            else:
                await session.execute(text("""
                    INSERT INTO cases (case_id, status, urgency, eviction_type, tenant_name, tenant_phone,
                    tenant_email, tenant_address, monthly_rent, court_date, notice_date, response_deadline,
                    data, updated_at, outcome)
                    VALUES (:cid, :status, :urgency, :eviction_type, :tenant_name, :tenant_phone,
                    :tenant_email, :tenant_address, :monthly_rent, :court_date, :notice_date,
                    :response_deadline, :data::jsonb, :updated_at, :outcome)
                """), params)


async def get_case(case_id: str) -> Optional[dict]:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            text("SELECT data FROM cases WHERE case_id = :cid"),
            {"cid": case_id}
        )
        row = result.fetchone()
        return json.loads(row[0]) if row else None


async def log_agent_event(case_id: str, agent_name: str, event_type: str, payload: dict) -> None:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(text("""
                INSERT INTO agent_events (case_id, agent_name, event_type, payload)
                VALUES (:cid, :agent, :event, :payload::jsonb)
            """), {"cid": case_id, "agent": agent_name, "event": event_type, "payload": json.dumps(payload)})


async def schedule_follow_up(case_id: str, scheduled_at: datetime, follow_up_type: str, message: str) -> None:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(text("""
                INSERT INTO follow_up_schedule (case_id, scheduled_at, follow_up_type, message)
                VALUES (:cid, :scheduled_at, :type, :msg)
            """), {"cid": case_id, "scheduled_at": scheduled_at, "type": follow_up_type, "msg": message})


async def get_pending_follow_ups() -> list[dict]:
    async with AsyncSessionLocal() as session:
        result = await session.execute(text("""
            SELECT id, case_id, follow_up_type, message FROM follow_up_schedule
            WHERE sent = FALSE AND scheduled_at <= NOW()
        """))
        return [{"id": r[0], "case_id": r[1], "type": r[2], "message": r[3]} for r in result.fetchall()]


async def mark_follow_up_sent(follow_up_id: int) -> None:
    async with AsyncSessionLocal() as session:
        async with session.begin():
            await session.execute(text("""
                UPDATE follow_up_schedule SET sent = TRUE, sent_at = NOW() WHERE id = :id
            """), {"id": follow_up_id})
