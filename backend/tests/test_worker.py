"""The whole path with real worker processes and a fake model."""

import socket
import time

from tests.factory_models import SECRET_REPLY
from tests.helpers import get, send, wait_for


def calls(redis, text: str) -> int:
    return int(redis.get(f"calls:{text}") or 0)


def test_answers_at_once_and_finishes_when_a_worker_starts(client, start_worker, redis):
    response = send(client, "ok text")
    job_id = response.json()["job_id"]

    assert response.status_code == 202
    assert get(client, job_id)["status"] == "queued"
    start_worker()
    job = wait_for(client, job_id)
    assert (job["status"], job["attempts"], job["result"]) == ("succeeded", 1, SECRET_REPLY)
    assert job["started_at"] and job["finished_at"]
    assert not redis.hexists(f"job:{job_id}", "text")


def test_each_kind_of_ending(client, start_worker, redis, worker_log):
    start_worker()
    texts = ["flaky private words", "down", "rejected", "empty", "cut", "slow"]
    ids = {text: send(client, text).json()["job_id"] for text in texts}

    retrying = wait_for(client, ids["down"], "retrying", "failed")
    jobs = {text: wait_for(client, job_id) for text, job_id in ids.items()}

    assert retrying["last_error"] == "The provider answered with status 503."
    assert retrying["next_attempt_at"]
    flaky = jobs["flaky private words"]
    assert (flaky["status"], flaky["attempts"], flaky["last_error"]) == ("succeeded", 2, None)
    assert (jobs["down"]["error"], jobs["down"]["attempts"]) == ("PROVIDER_UNAVAILABLE", 3)
    assert (jobs["rejected"]["error"], jobs["rejected"]["attempts"]) == ("PROVIDER_REJECTED", 1)
    assert "401" in jobs["rejected"]["message"]
    assert jobs["empty"]["error"] == jobs["cut"]["error"] == "INVALID_REPLY"
    assert jobs["slow"]["error"] == "JOB_TIMEOUT"
    assert calls(redis, "down") == 3
    assert calls(redis, "slow") == 1

    log = worker_log.read_text()
    for private in ("private words", SECRET_REPLY, "provider text", "Traceback"):
        assert private not in log


def test_time_limit_inside_a_real_model_client(client, start_worker):
    # A client library may wrap the time limit as a connection error, which would be retried.
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        url = f"http://127.0.0.1:{server.getsockname()[1]}/v1"
        start_worker()
        job_id = send(client, f"openai-slow {url}").json()["job_id"]

        job = wait_for(client, job_id)

    assert (job["error"], job["attempts"]) == ("JOB_TIMEOUT", 1)


def test_killed_worker_gives_worker_lost_and_is_not_run_again(client, start_worker, redis):
    worker = start_worker()
    job_id = send(client, "kill").json()["job_id"]
    wait_for(client, job_id, "running")
    # "running" is written before the model is built, so wait for the call itself.
    deadline = time.time() + 10
    while not calls(redis, "kill") and time.time() < deadline:
        time.sleep(0.05)
    worker.kill()

    assert get(client, job_id)["status"] == "running"
    job = wait_for(client, job_id, "failed", seconds=30)
    assert job["error"] == "WORKER_LOST"

    start_worker()
    after = send(client, "ok after").json()["job_id"]
    wait_for(client, after)
    assert calls(redis, "kill") == 1
