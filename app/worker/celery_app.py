"""Celery application (the background worker).

Celery is roughly a job queue + worker pool: the API pushes a message onto Redis
(`task.delay(...)`), and the separate `worker` container pulls it and runs the
function. It has `ping`, and in the evening it seals the demand forecast for tomorrow.

Start a worker: celery -A app.worker.celery_app worker --loglevel=INFO -B
(`-B` also starts the clock, `beat`: like a cron job inside the same process.)
"""

import logging

from celery import Celery
from celery.schedules import crontab

from app.core.config import get_settings
from app.core.errors import AppError

_settings = get_settings()

celery_app = Celery("aeolus", broker=_settings.redis_url, backend=_settings.redis_url)
celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,  # a job is only removed from the queue after it finishes
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={  # UTC; 8:10, 9:40 and 11:10 pm in Dhaka. Once sealed, later tries do nothing.
        f"seal-{hour}": {
            "task": "aeolus.seal_tomorrow",
            "schedule": crontab(hour=hour, minute=minute),
        }
        for hour, minute in ((14, 10), (15, 40), (17, 10))
    },
)

logger = logging.getLogger(__name__)


@celery_app.task(name="aeolus.ping")
def ping() -> str:
    """No-op task to prove the API -> Redis -> worker path works."""
    return "pong"


@celery_app.task(name="aeolus.seal_tomorrow")
def seal_tomorrow() -> str:
    """Write down the forecast for tomorrow while nobody can know tomorrow."""
    from app.services import sealed_service

    try:
        return sealed_service.seal()["sha256"]
    except AppError as exc:
        logger.info("tomorrow was not sealed", extra={"why": exc.message})
        return exc.code
