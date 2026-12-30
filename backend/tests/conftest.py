"""A private Redis, the app, and real Celery workers as subprocesses.

Set TEST_REDIS_URL to use a Redis you already run for tests (CI does). Its database is
emptied. Without it a private redis-server is started on a free port and stopped by its
own process.
"""

import atexit
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
from redis import Redis, RedisError

BACKEND = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _start_redis() -> str:
    if url := os.environ.get("TEST_REDIS_URL"):
        return url
    binary = shutil.which("redis-server")
    if not binary:
        raise pytest.UsageError("Install redis-server, or set TEST_REDIS_URL.")
    port = _free_port()
    folder = tempfile.mkdtemp(prefix="test-redis-")
    server = subprocess.Popen(
        [binary, "--port", str(port), "--bind", "127.0.0.1", "--save", "", "--dir", folder],
        stdout=subprocess.DEVNULL,
    )

    def stop() -> None:
        server.terminate()
        server.wait(10)
        shutil.rmtree(folder, ignore_errors=True)

    atexit.register(stop)
    url = f"redis://127.0.0.1:{port}/0"
    for _ in range(100):
        try:
            Redis.from_url(url).ping()
            return url
        except RedisError:
            time.sleep(0.05)
    raise pytest.UsageError("redis-server did not start.")


# Set before the app is imported. An environment variable wins over backend/.env, so no
# test can use a real key or a real provider.
TEST_ENVIRONMENT = {
    "REDIS_URL": _start_redis(),
    "MODEL_PROVIDER": "custom",
    "MODEL_FACTORY": "tests.factory_models:build",
    "MODEL_NAME": "fake",
    "MODEL_API_KEY": "",
    "OPENAI_API_KEY": "",
    "ANTHROPIC_API_KEY": "",
    "GOOGLE_API_KEY": "",
    "GROQ_API_KEY": "",
    "JOB_TIMEOUT_SECONDS": "2",
    "MAX_RETRIES": "2",
    "RETRY_BASE_SECONDS": "0.2",
    "MAX_WAIT_SECONDS": "600",
    "JOB_TTL_SECONDS": "3600",
}
os.environ.update(TEST_ENVIRONMENT)

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.services.jobs import JobStore, connect  # noqa: E402
from main import create_app  # noqa: E402


class Worker:
    """A real Celery worker in its own process group, stopped only through that group."""

    def __init__(self, log: Path) -> None:
        self.log = log
        with log.open("a") as out:
            self.process = subprocess.Popen(
                # The command from the README. "python -m celery" has another import path.
                [
                    str(Path(sys.executable).parent / "celery"),
                    "-A",
                    "app.worker",
                    "worker",
                    "-c",
                    "4",
                ]
                + ["-l", "info", "-n", f"test-{time.time_ns()}@%h"],
                cwd=BACKEND,
                env=os.environ.copy(),
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    def kill(self) -> None:
        if self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(10)

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.kill()


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None)


@pytest.fixture(autouse=True)
def redis(settings) -> Redis:
    client = connect(settings)
    client.flushdb()
    return client


@pytest.fixture
def store(redis, settings) -> JobStore:
    return JobStore(redis, settings)


@pytest.fixture
def client(settings) -> TestClient:
    return TestClient(create_app(settings))


@pytest.fixture
def worker_log(tmp_path) -> Path:
    return tmp_path / "worker.log"


@pytest.fixture
def start_worker(worker_log):
    started: list[Worker] = []

    def start() -> Worker:
        started.append(Worker(worker_log))
        return started[-1]

    yield start
    for worker in started:
        worker.stop()
