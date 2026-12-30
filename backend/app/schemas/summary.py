from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Status = Literal["queued", "running", "retrying", "succeeded", "failed"]


class SummaryRequest(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)

    @field_validator("text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("The text is blank.")
        return value


class JobAccepted(BaseModel):
    job_id: str
    status: Status


class Job(BaseModel):
    job_id: str
    status: Status
    attempts: int
    max_attempts: int
    result: str | None = None
    error: str | None = None
    message: str | None = None
    last_error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    next_attempt_at: datetime | None = None
    finished_at: datetime | None = None
    note: str
