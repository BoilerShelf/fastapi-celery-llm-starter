"""Our own record of each job, as a Redis hash.

Celery reports PENDING both for a waiting job and for an id that never existed, so its
state cannot answer "where is my job?". Every change here is a check and a write in one
Redis transaction: a late worker or a second delivery of the same message cannot undo
what has already been decided.
"""

import hashlib
import time
import uuid
from collections.abc import Callable

from redis import Redis

from app.core.config import Settings

Record = dict[str, str]
Decide = Callable[[Record], Record | None]

WAITING = ("queued", "retrying")
FINISHED = ("succeeded", "failed")
# The hard time limit comes this long after the soft one.
HARD_LIMIT_GRACE = 5
# A job still "running" this long after its time limit has no worker any more.
LOST_AFTER_GRACE = 10

MESSAGES = {
    "PROVIDER_UNAVAILABLE": "The provider kept failing and the tries are used up.",
    "PROVIDER_REJECTED": "The model call failed in a way another try cannot fix.",
    "INVALID_REPLY": "The model did not return a whole summary.",
    "JOB_TIMEOUT": "The job took longer than its time limit.",
    "WORKER_LOST": "The worker stopped during the job. It is not run again by itself.",
    "NOT_STARTED": "No worker started the job in time. Check that a worker is running.",
}


def connect(settings: Settings) -> Redis:
    return Redis.from_url(
        settings.redis_url, decode_responses=True, socket_connect_timeout=2, socket_timeout=2
    )


def _job_key(job_id: str) -> str:
    return f"job:{job_id}"


class JobStore:
    def __init__(self, redis: Redis, settings: Settings) -> None:
        self.redis = redis
        self.settings = settings
        # An unfinished job must outlive the longest it can wait and run.
        self.open_ttl = (
            settings.max_wait_seconds + settings.job_timeout_seconds + settings.job_ttl_seconds
        )

    def create(self, text: str, idempotency_key: str | None) -> tuple[str, bool]:
        """Returns the job id and whether it is new. The same key returns the same job."""
        job_id = uuid.uuid4().hex
        record = {
            "status": "queued",
            "text": text,
            "text_hash": hashlib.sha256(text.encode()).hexdigest(),
            "attempts": "0",
            "max_attempts": str(self.settings.max_retries + 1),
            "created_at": str(time.time()),
        }
        if idempotency_key:
            record["idempotency_key"] = idempotency_key
        key = _job_key(job_id)
        self.redis.pipeline().hset(key, mapping=record).expire(key, self.open_ttl).execute()
        if not idempotency_key:
            return job_id, True
        # The record is written first, so a second request never gets an id without a record.
        name = f"idem:{idempotency_key}"
        while not self.redis.set(name, job_id, nx=True, ex=self.open_ttl):
            earlier = self.redis.get(name)
            if earlier and self.redis.exists(_job_key(earlier)):
                self.redis.delete(key)
                return earlier, False
            self.redis.delete(name)
        return job_id, True

    def text_matches(self, job_id: str, text: str) -> bool:
        return self.redis.hget(_job_key(job_id), "text_hash") == (
            hashlib.sha256(text.encode()).hexdigest()
        )

    def delete(self, job_id: str) -> None:
        """For a job that could not be queued."""
        idempotency_key = self.redis.hget(_job_key(job_id), "idempotency_key")
        names = [_job_key(job_id)]
        if idempotency_key:
            names.append(f"idem:{idempotency_key}")
        self.redis.delete(*names)

    def read(self, job_id: str) -> Record | None:
        """The record. A job that nobody can finish any more is closed here."""
        record = self.redis.hgetall(_job_key(job_id))
        if record and self._dead(record):
            record, _ = self._change(job_id, self._dead)
        return record or None

    def claim(self, job_id: str) -> Record | None:
        """Marks a waiting job as running. None means: do not call the model."""

        def decide(record: Record) -> Record | None:
            if dead := self._dead(record):
                return dead
            if record["status"] not in WAITING:
                return None
            return {
                "status": "running",
                "attempts": str(int(record["attempts"]) + 1),
                "started_at": str(time.time()),
                "next_attempt_at": "",
            }

        record, changed = self._change(job_id, decide)
        return record if changed and record["status"] == "running" else None

    def succeed(self, job_id: str, attempt: str, result: str) -> None:
        self._finish_attempt(
            job_id, attempt, {**self._finished("succeeded"), "result": result, "last_error": ""}
        )

    def fail(self, job_id: str, attempt: str, error: str, message: str = "") -> None:
        self._finish_attempt(job_id, attempt, self._failed(error, message))

    def wait_for_retry(self, job_id: str, attempt: str, delay: float, reason: str) -> None:
        self._finish_attempt(
            job_id,
            attempt,
            {
                "status": "retrying",
                "next_attempt_at": str(time.time() + delay),
                "last_error": reason,
            },
        )

    def _finish_attempt(self, job_id: str, attempt: str, changes: Record) -> None:
        def decide(record: Record) -> Record | None:
            current = record["status"] == "running" and record["attempts"] == attempt
            return changes if current else None

        self._change(job_id, decide)

    def _dead(self, record: Record) -> Record | None:
        status, now = record["status"], time.time()
        if status == "running":
            limit = self.settings.job_timeout_seconds + LOST_AFTER_GRACE
            if now - float(record["started_at"]) > limit:
                return self._failed("WORKER_LOST")
        if status in WAITING:
            due = record.get("next_attempt_at") or record["created_at"]
            if now - float(due) > self.settings.max_wait_seconds:
                return self._failed("NOT_STARTED")
        return None

    def _finished(self, status: str) -> Record:
        return {"status": status, "finished_at": str(time.time()), "next_attempt_at": ""}

    def _failed(self, error: str, message: str = "") -> Record:
        return {**self._finished("failed"), "error": error, "message": message or MESSAGES[error]}

    def _change(self, job_id: str, decide: Decide) -> tuple[Record, bool]:
        key = _job_key(job_id)

        def apply(pipe) -> tuple[Record, bool]:
            record = pipe.hgetall(key)
            changes = decide(record) if record else None
            pipe.multi()
            if not changes:
                return record, False
            record |= changes
            pipe.hset(key, mapping=changes)
            if record["status"] in FINISHED:
                # The text is not needed any more, and the hour starts now.
                record.pop("text", None)
                pipe.hdel(key, "text")
                pipe.expire(key, self.settings.job_ttl_seconds)
                if idempotency_key := record.get("idempotency_key"):
                    pipe.expire(f"idem:{idempotency_key}", self.settings.job_ttl_seconds)
            else:
                pipe.expire(key, self.open_ttl)
                if idempotency_key := record.get("idempotency_key"):
                    pipe.expire(f"idem:{idempotency_key}", self.open_ttl)
            return record, True

        return self.redis.transaction(apply, key, value_from_callable=True)
