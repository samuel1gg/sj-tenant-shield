from fastapi import APIRouter, Request, Form, HTTPException, BackgroundTasks
from fastapi.responses import PlainTextResponse
from agents.orchestrator import Orchestrator
from tools.sms_tools import parse_incoming_sms
from utils import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])
orchestrator = Orchestrator()


@router.post("/sms/incoming", response_class=PlainTextResponse)
async def incoming_sms(
    background_tasks: BackgroundTasks,
    From: str = Form(...),
    Body: str = Form(...),
    NumMedia: str = Form(default="0"),
):
    """Twilio webhook for incoming SMS messages."""
    logger.info("webhook.sms_received", from_phone=From[:6] + "****", body_len=len(Body))

    from db.redis_client import get_conversation_history
    history = await get_conversation_history(From)

    # Check if this is a reply to existing case or new intake
    is_existing = len(history) > 0

    if is_existing:
        background_tasks.add_task(orchestrator.handle_tenant_reply, From, Body)
    else:
        background_tasks.add_task(orchestrator.handle_incoming_sms, From, Body)

    # Twilio expects empty TwiML response — we send SMS via API not TwiML
    return ""


@router.post("/sms/status")
async def sms_status(request: Request):
    """Twilio delivery status callback."""
    form = await request.form()
    status = form.get("MessageStatus", "unknown")
    sid = form.get("MessageSid", "")
    logger.info("webhook.sms_status", sid=sid, status=status)
    return {"received": True}


@router.post("/document/upload/{case_id}")
async def upload_document(
    case_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
):
    """Receive document upload for a specific case."""
    from fastapi import UploadFile, File
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type:
        raise HTTPException(400, "Expected multipart/form-data")

    form = await request.form()
    file = form.get("document")
    if not file:
        raise HTTPException(400, "No document field in form")

    pdf_bytes = await file.read()
    filename = getattr(file, "filename", "document.pdf")

    logger.info("webhook.document_received", case_id=case_id, filename=filename, size=len(pdf_bytes))

    background_tasks.add_task(
        orchestrator.handle_document_upload,
        case_id, pdf_bytes, filename
    )

    return {"status": "received", "case_id": case_id, "filename": filename}
