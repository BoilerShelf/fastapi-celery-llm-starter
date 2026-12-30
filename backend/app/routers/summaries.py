import logging
from collections.abc import Callable

from fastapi import APIRouter, Depends, Header
from kombu.exceptions import OperationalError
from redis import RedisError

from app.core.exceptions import AppError
from app.routers.dependencies import get_enqueue, get_job_store, get_model_check
from app.schemas.summary import Job, JobAccepted, SummaryRequest
from app.services.jobs import JobStore, Record

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/summaries", tags=["summaries"])


def _queue_unavailable(error: Exception) -> AppError:
    logger.warning("Redis cannot be reached: %s", type(error).__name__)
    return AppError("QUEUE_UNAVAILABLE", "The job queue cannot be reached.", status_code=503)


@router.post("", status_code=202)
def create_summary(
    body: SummaryRequest,
    idempotency_key: str | None = Header(None, min_length=1, max_length=200),
    store: JobStore = Depends(get_job_store),
    check_model: Callable[[], object] = Depends(get_model_check),
    enqueue: Callable[[str], object] = Depends(get_enqueue),
) -> JobAccepted:
    check_model()
    try:
        job_id, new = store.create(body.text, idempotency_key)
        if not new:
            if not store.text_matches(job_id, body.text):
                raise AppError(
                    "IDEMPOTENCY_KEY_REUSED",
                    "This Idempotency-Key was used with another text.",
                    status_code=409,
                )
            record = store.read(job_id)
            return JobAccepted(job_id=job_id, status=record["status"] if record else "queued")
        try:
            enqueue(job_id)
        except (OperationalError, RedisError):
            store.delete(job_id)
            raise
    except (OperationalError, RedisError) as error:
        raise _queue_unavailable(error) from error
    return JobAccepted(job_id=job_id, status="queued")


@router.get("/{job_id}")
def get_summary(job_id: str, store: JobStore = Depends(get_job_store)) -> Job:
    try:
        record: Record | None = store.read(job_id)
    except RedisError as error:
        raise _queue_unavailable(error) from error
    if record is None:
        raise AppError("JOB_NOT_FOUND", "No job with this id. It may have expired.", 404)
    values = {name: value for name, value in record.items() if value != ""}
    minutes = max(1, round(store.settings.job_ttl_seconds / 60))
    return Job(job_id=job_id, note=f"Kept for {minutes} minutes after the job finishes.", **values)
