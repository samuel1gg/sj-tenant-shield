from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail, Attachment, FileContent, FileName, FileType, Disposition
import base64
from config import get_settings
from utils import get_logger
from db.postgres import AsyncSessionLocal
from sqlalchemy import text

logger = get_logger(__name__)
settings = get_settings()


async def send_email(
    to_email: str,
    subject: str,
    html_body: str,
    case_id: str = None,
    attachments: list[dict] = None,
    cc: list[str] = None,
) -> dict:
    try:
        message = Mail(
            from_email=(settings.from_email, settings.from_name),
            to_emails=to_email,
            subject=subject,
            html_content=html_body,
        )
        if cc:
            message.cc = cc

        if attachments:
            for att in attachments:
                encoded = base64.b64encode(att["content"]).decode()
                attachment = Attachment(
                    FileContent(encoded),
                    FileName(att["filename"]),
                    FileType(att.get("mime", "application/pdf")),
                    Disposition("attachment")
                )
                message.attachment = attachment

        sg = SendGridAPIClient(settings.sendgrid_api_key)
        response = sg.send(message)
        sg_id = response.headers.get("X-Message-Id", "")

        logger.info("email.sent", to=to_email, subject=subject, sg_id=sg_id)

        if case_id:
            async with AsyncSessionLocal() as session:
                async with session.begin():
                    await session.execute(text("""
                        INSERT INTO emails_sent (case_id, recipient, subject, body, sendgrid_id)
                        VALUES (:cid, :recipient, :subject, :body, :sg_id)
                    """), {
                        "cid": case_id, "recipient": to_email,
                        "subject": subject, "body": html_body, "sg_id": sg_id
                    })

        return {"success": True, "sg_id": sg_id, "status_code": response.status_code}
    except Exception as e:
        logger.error("email.failed", error=str(e), to=to_email)
        return {"success": False, "error": str(e)}


async def notify_agency(
    agency_name: str,
    agency_email: str,
    case_id: str,
    tenant_name: str,
    tenant_phone: str,
    situation_summary: str,
    urgency: str,
    attached_letter: bytes = None,
) -> dict:
    subject = f"[{urgency.upper()}] Tenant Assistance Request – Case {case_id}"
    html = f"""
    <h2>SJ Tenant Shield – Agency Referral</h2>
    <p><strong>Case ID:</strong> {case_id}</p>
    <p><strong>Urgency:</strong> {urgency.upper()}</p>
    <p><strong>Tenant:</strong> {tenant_name} | {tenant_phone}</p>
    <hr>
    <h3>Situation Summary</h3>
    <p>{situation_summary}</p>
    <hr>
    <p>Please contact this tenant as soon as possible. They have consented to this referral.</p>
    <p>— SJ Tenant Shield Automated System</p>
    """
    attachments = []
    if attached_letter:
        attachments.append({
            "content": attached_letter,
            "filename": f"tenant_response_letter_{case_id}.pdf",
            "mime": "application/pdf"
        })

    return await send_email(
        to_email=agency_email,
        subject=subject,
        html_body=html,
        case_id=case_id,
        attachments=attachments or None,
    )


def format_tenant_letter_html(
    tenant_name: str,
    landlord_name: str,
    address: str,
    body: str,
    case_id: str,
) -> str:
    return f"""
    <html><body style="font-family: Arial, sans-serif; max-width: 700px; margin: auto; padding: 20px;">
    <p>Date: {__import__('datetime').datetime.utcnow().strftime('%B %d, %Y')}</p>
    <p><strong>{tenant_name}</strong><br>{address}</p>
    <br>
    <p><strong>{landlord_name}</strong></p>
    <br>
    <p>Re: Case {case_id}</p>
    <br>
    {body}
    <br><br>
    <p>Sincerely,</p>
    <p><strong>{tenant_name}</strong></p>
    <hr style="margin-top:40px">
    <p style="font-size:11px;color:#888;">Prepared with assistance from SJ Tenant Shield.
    This letter reflects tenant rights under San Jose Municipal Code and California Civil Code.</p>
    </body></html>
    """
