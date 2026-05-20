from twilio.rest import Client
from twilio.base.exceptions import TwilioRestException
from config import get_settings
from utils import get_logger
from db.postgres import AsyncSessionLocal
from sqlalchemy import text
import json

logger = get_logger(__name__)
settings = get_settings()


def _get_twilio_client() -> Client:
    return Client(settings.twilio_account_sid, settings.twilio_auth_token)


async def send_sms(to_phone: str, message: str, case_id: str = None) -> dict:
    try:
        client = _get_twilio_client()
        msg = client.messages.create(
            body=message,
            from_=settings.tenant_shield_phone,
            to=to_phone
        )
        logger.info("sms.sent", to=to_phone, sid=msg.sid, case_id=case_id)

        if case_id:
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await session.execute(text("""
                        INSERT INTO sms_messages (case_id, direction, from_number, to_number, body, twilio_sid)
                        VALUES (:cid, 'outbound', :from_num, :to, :body, :sid)
                    """), {
                        "cid": case_id, "from_num": settings.tenant_shield_phone,
                        "to": to_phone, "body": message, "sid": msg.sid
                    })

        return {"success": True, "sid": msg.sid, "to": to_phone}
    except TwilioRestException as e:
        logger.error("sms.failed", error=str(e), to=to_phone)
        return {"success": False, "error": str(e)}


async def send_sms_sequence(to_phone: str, messages: list[str], case_id: str = None) -> list[dict]:
    results = []
    for msg in messages:
        result = await send_sms(to_phone, msg, case_id)
        results.append(result)
    return results


def parse_incoming_sms(twilio_payload: dict) -> dict:
    return {
        "from_phone": twilio_payload.get("From", ""),
        "to_phone": twilio_payload.get("To", ""),
        "body": twilio_payload.get("Body", "").strip(),
        "num_media": int(twilio_payload.get("NumMedia", 0)),
        "media_urls": [
            twilio_payload.get(f"MediaUrl{i}")
            for i in range(int(twilio_payload.get("NumMedia", 0)))
        ],
        "message_sid": twilio_payload.get("MessageSid", ""),
    }


INTAKE_WELCOME = """Hi, you've reached SJ Tenant Shield — free tenant legal help in San Jose.

Reply with your situation, including:
• Your address
• What notice or issue you received
• Your landlord's name/company (if known)

This is confidential. We're here to help. 🏠"""

CONFIRMATION_MSG = """✅ Got it! We've opened a case for you (ID: {case_id}).

Our agents are reviewing your situation now. We'll text you within 30 minutes with next steps.

Is there anything urgent we should know right away? (e.g., a court date coming up)"""

ESCALATION_MSG = """⚠️ URGENT: We see you may have a court date coming up.

Please reply YES to confirm we can contact Bay Area Legal Aid on your behalf immediately. This is free."""
