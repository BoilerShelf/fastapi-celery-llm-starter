"""The API and the job record, without a worker."""

import time

import pytest
from redis import RedisError

from app.core.config import Settings, get_settings
from app.routers.dependencies import get_enqueue
from app.worker import summarise
from main import create_app
from tests.helpers import JOBS, get, send


def age(redis, job_id: str, field: str, seconds: float) -> None:
    redis.hset(f"job:{job_id}", field, str(time.time() - seconds))


@pytest.mark.parametrize("text", ["", "   ", "x" * 20_001])
def test_bad_text(client, text):
    response = send(client, text)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_unknown_id(client):
    response = client.get(f"{JOBS}/nope")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "JOB_NOT_FOUND"


def test_missing_key_queues_nothing(redis):
    settings = Settings(_env_file=None, model_provider="openai")
    app = create_app(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    from fastapi.testclient import TestClient

    response = send(TestClient(app), "hello")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "PROVIDER_KEY_MISSING"
    assert redis.dbsize() == 0


def test_same_key_and_text_is_the_same_job(client, redis):
    first = send(client, "hello", "key-1").json()
    second = send(client, "hello", "key-1").json()

    assert first["job_id"] == second["job_id"]
    assert len(redis.keys("job:*")) == 1
    assert redis.llen("celery") == 1


def test_same_key_other_text(client):
    send(client, "hello", "key-1")

    response = send(client, "other", "key-1")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_only_the_id_is_queued(client, redis):
    send(client, "words that stay in the record")

    message = redis.lindex("celery", 0)

    assert "words that stay" not in message


def test_queue_failure_leaves_nothing(settings, redis):
    def fail(job_id: str) -> None:
        raise RedisError

    app = create_app(settings)
    app.dependency_overrides[get_enqueue] = lambda: fail
    from fastapi.testclient import TestClient

    response = send(TestClient(app), "hello", "key-1")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "QUEUE_UNAVAILABLE"
    assert redis.dbsize() == 0


def test_redis_down():
    from fastapi.testclient import TestClient

    client = TestClient(create_app(Settings(_env_file=None, redis_url="redis://127.0.0.1:1/0")))

    assert send(client, "hello").status_code == 503
    assert client.get(f"{JOBS}/abc").status_code == 503
    assert client.get("/health").json() == {"status": "ok", "redis": "unreachable"}


def test_health(client):
    assert client.get("/health").json() == {"status": "ok", "redis": "ok"}


def test_job_nobody_starts_is_not_started_and_never_runs(client, redis, store):
    job_id = send(client, "hello", "key-1").json()["job_id"]
    age(redis, job_id, "created_at", 601)

    summarise.apply((job_id,))  # a worker that turns up late

    job = get(client, job_id)
    assert (job["status"], job["error"], job["attempts"]) == ("failed", "NOT_STARTED", 0)
    assert redis.get("calls:hello") is None
    assert 3500 < redis.ttl(f"job:{job_id}") <= 3600
    assert 3500 < redis.ttl("idem:key-1") <= 3600


def test_second_delivery_does_not_call_again(client, redis, store):
    job_id = send(client, "hello").json()["job_id"]

    summarise.apply((job_id,))
    summarise.apply((job_id,))

    assert redis.get("calls:hello") == "1"


def test_late_worker_cannot_overwrite_worker_lost(client, redis, store):
    job_id = send(client, "hello").json()["job_id"]
    record = store.claim(job_id)
    age(redis, job_id, "started_at", 100)

    assert get(client, job_id)["error"] == "WORKER_LOST"
    store.succeed(job_id, record["attempts"], "late")

    assert get(client, job_id)["result"] is None


def test_expired_record_is_not_run(redis):
    summarise.apply(("gone",))

    assert redis.dbsize() == 0
