import time

from fastapi.testclient import TestClient

JOBS = "/api/v1/summaries"


def send(client: TestClient, text: str, key: str | None = None):
    headers = {"Idempotency-Key": key} if key else {}
    return client.post(JOBS, json={"text": text}, headers=headers)


def get(client: TestClient, job_id: str) -> dict:
    return client.get(f"{JOBS}/{job_id}").json()


def wait_for(client: TestClient, job_id: str, *statuses: str, seconds: float = 30) -> dict:
    end = time.time() + seconds
    while time.time() < end:
        job = get(client, job_id)
        if job["status"] in (statuses or ("succeeded", "failed")):
            return job
        time.sleep(0.05)
    raise AssertionError(f"still {job['status']} after {seconds} s")
