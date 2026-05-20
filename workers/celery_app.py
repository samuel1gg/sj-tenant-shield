from celery import Celery
from config import get_settings

settings = get_settings()

celery_app = Celery(
    "sj_tenant_shield",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["workers.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="America/Los_Angeles",
    enable_utc=True,
    beat_schedule={
        "process-followups-every-5-minutes": {
            "task": "workers.tasks.process_pending_followups",
            "schedule": 300.0,
        },
        "daily-case-summary": {
            "task": "workers.tasks.send_daily_summary",
            "schedule": 86400.0,
        },
    },
)
