from collections.abc import Callable

from fastapi import Depends, Request

from app.core.config import Settings, get_settings
from app.providers import build_chat_model
from app.services.jobs import JobStore
from app.worker import summarise


def get_job_store(request: Request) -> JobStore:
    return request.app.state.jobs


def get_model_check(settings: Settings = Depends(get_settings)) -> Callable[[], object]:
    """Builds the model once, so a missing key is answered now and not by a failed job.

    Called after the body is checked, so a blank text gets 422 even without a key.
    """
    return lambda: build_chat_model(settings)


def get_enqueue() -> Callable[[str], object]:
    # apply_async blocks, which is why the routes are plain `def`.
    return lambda job_id: summarise.apply_async((job_id,), task_id=job_id)
