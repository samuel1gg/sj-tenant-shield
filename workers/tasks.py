import asyncio
from workers.celery_app import celery_app
from utils import get_logger

logger = get_logger(__name__)


def run_async(coro):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@celery_app.task(name="workers.tasks.process_pending_followups", bind=True, max_retries=3)
def process_pending_followups(self):
    from agents.followup_agent import FollowUpAgent

    async def _run():
        agent = FollowUpAgent()
        sent = await agent.process_pending_followups()
        logger.info("tasks.followups_processed", sent=sent)
        return sent

    try:
        return run_async(_run())
    except Exception as exc:
        logger.error("tasks.followup_failed", error=str(exc))
        raise self.retry(exc=exc, countdown=60)


@celery_app.task(name="workers.tasks.run_case_pipeline", bind=True, max_retries=2)
def run_case_pipeline(self, case_id: str):
    from agents.orchestrator import Orchestrator
    from db.postgres import get_case
    from models.case import Case

    async def _run():
        orchestrator = Orchestrator()
        case_data = await get_case(case_id)
        if not case_data:
            logger.error("tasks.case_not_found", case_id=case_id)
            return
        case = Case(**case_data)
        await orchestrator._run_full_pipeline(case)

    try:
        run_async(_run())
    except Exception as exc:
        logger.error("tasks.pipeline_failed", case_id=case_id, error=str(exc))
        raise self.retry(exc=exc, countdown=120)


@celery_app.task(name="workers.tasks.send_daily_summary")
def send_daily_summary():
    from tools.email_tools import send_email
    from db.postgres import AsyncSessionLocal
    from sqlalchemy import text

    async def _run():
        async with AsyncSessionLocal() as session:
            result = await session.execute(text("""
                SELECT
                    COUNT(*) as total,
                    COUNT(CASE WHEN status = 'follow_up' THEN 1 END) as active,
                    COUNT(CASE WHEN urgency = 'critical' THEN 1 END) as critical,
                    COUNT(CASE WHEN DATE(created_at) = CURRENT_DATE THEN 1 END) as new_today,
                    COUNT(CASE WHEN status = 'resolved' THEN 1 END) as resolved
                FROM cases
            """))
            row = result.fetchone()
            if not row:
                return

            total, active, critical, new_today, resolved = row
            html = f"""
            <h2>SJ Tenant Shield – Daily Summary</h2>
            <table border="1" cellpadding="8">
              <tr><td>Total Cases</td><td>{total}</td></tr>
              <tr><td>Active Cases</td><td>{active}</td></tr>
              <tr><td>Critical (court soon)</td><td style="color:red">{critical}</td></tr>
              <tr><td>New Today</td><td>{new_today}</td></tr>
              <tr><td>Resolved</td><td style="color:green">{resolved}</td></tr>
            </table>
            """
            from config import get_settings
            s = get_settings()
            await send_email(
                to_email=s.from_email,
                subject=f"SJ Tenant Shield Daily Summary – {new_today} new cases today",
                html_body=html,
            )
            logger.info("tasks.daily_summary_sent", total=total, active=active, critical=critical)

    run_async(_run())


@celery_app.task(name="workers.tasks.check_court_dates")
def check_court_dates():
    from tools.sms_tools import send_sms
    from db.postgres import AsyncSessionLocal
    from sqlalchemy import text
    from models.case import Case

    async def _run():
        async with AsyncSessionLocal() as session:
            result = await session.execute(text("""
                SELECT data FROM cases
                WHERE court_date IS NOT NULL
                AND court_date > NOW()
                AND court_date < NOW() + INTERVAL '3 days'
                AND status NOT IN ('resolved', 'closed')
            """))
            rows = result.fetchall()
            for row in rows:
                import json
                case = Case(**json.loads(row[0]))
                from utils.helpers import days_until
                days = days_until(case.court_date)
                msg = (
                    f"🚨 COURT DATE IN {days} DAY(S) – Case {case.case_id}\n"
                    f"📍 191 N. 1st St, San Jose (Santa Clara Superior Court)\n"
                    f"Arrive 30 min early. Bring ALL documents.\n"
                    f"Need help? Call Bay Area Legal Aid NOW: 408-400-6080"
                )
                await send_sms(case.tenant.phone, msg, case_id=case.case_id)
                logger.info("tasks.court_date_reminder_sent", case_id=case.case_id, days=days)

    run_async(_run())
