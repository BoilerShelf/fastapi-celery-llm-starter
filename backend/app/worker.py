"""The Celery app and its one task. Start with: celery -A app.worker worker"""

import logging
import random
import sys
from pathlib import Path

from celery import Celery
from celery.exceptions import SoftTimeLimitExceeded

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.providers import build_chat_model
from app.services.errors import chain, describe, is_temporary, retry_after_seconds, status_of
from app.services.jobs import HARD_LIMIT_GRACE, JobStore, Record, connect
from app.services.summarise import InvalidReply, summarise_text

# A provider's own wait is honoured up to this long.
MAX_RETRY_WAIT = 60

# The celery command takes this folder off the import path again once it has started, and
# MODEL_FACTORY needs it to find your module. Appended even if it is there now.
sys.path.append(str(Path(__file__).resolve().parent.parent))

logger = logging.getLogger(__name__)
# The Google library quotes the provider's own error text when it retries.
logging.getLogger("google_genai").setLevel(logging.ERROR)

settings = get_settings()
celery_app = Celery("summaries", broker=settings.redis_url)
celery_app.conf.update(
    # The job record is our own, so Celery keeps no results.
    task_ignore_result=True,
    # A worker takes no job it cannot start now.
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    # When Redis is down, the API answers instead of trying again and again.
    task_publish_retry=False,
    broker_transport_options={"socket_connect_timeout": 2, "socket_timeout": 2},
)
store = JobStore(connect(settings), settings)


def retry_delay(attempt: int, error: BaseException) -> float:
    backoff = settings.retry_base_seconds * 2 ** (attempt - 1) * random.uniform(1, 1.25)
    return max(backoff, min(retry_after_seconds(error), MAX_RETRY_WAIT))


# acks_late stays off (Celery's default): a job whose worker dies is not run again by itself,
# so nobody pays for a second model call without knowing.
@celery_app.task(
    bind=True,
    name="summarise",
    max_retries=None,  # the job record counts the tries
    soft_time_limit=settings.job_timeout_seconds,
    time_limit=settings.job_timeout_seconds + HARD_LIMIT_GRACE,
)
def summarise(self, job_id: str) -> None:
    # Only the id travels through the queue. The text stays in the record, which expires.
    record = store.claim(job_id)
    if record is None:
        return
    attempt = record["attempts"]
    try:
        # Built here and not at import: workers are forked processes.
        model = build_chat_model(settings)
        store.succeed(job_id, attempt, summarise_text(model, record["text"]))
    except SoftTimeLimitExceeded:
        store.fail(job_id, attempt, "JOB_TIMEOUT")
    except InvalidReply as error:
        store.fail(job_id, attempt, "INVALID_REPLY", str(error))
    except AppError as error:  # a model setting the worker is missing; the message is ours
        store.fail(job_id, attempt, "PROVIDER_REJECTED", error.message)
    except Exception as error:
        _handle_failure(self, job_id, record, error)


def _handle_failure(task, job_id: str, record: Record, error: Exception) -> None:
    # A model library may wrap the time limit in an error of its own.
    if any(isinstance(item, SoftTimeLimitExceeded) for item in chain(error)):
        store.fail(job_id, record["attempts"], "JOB_TIMEOUT")
        return
    # The class and status only: the error text can quote the request.
    logger.warning(
        "Job %s, try %s failed: %s, status %s",
        job_id,
        record["attempts"],
        type(error).__name__,
        status_of(error),
    )
    attempt = record["attempts"]
    if not is_temporary(error):
        store.fail(job_id, attempt, "PROVIDER_REJECTED", describe(error))
    elif int(attempt) >= int(record["max_attempts"]):
        store.fail(job_id, attempt, "PROVIDER_UNAVAILABLE", describe(error))
    else:
        delay = retry_delay(int(attempt), error)
        store.wait_for_retry(job_id, attempt, delay, describe(error))
        raise task.retry(countdown=delay)
