# FastAPI Celery LLM Starter: Run LLM Calls in the Background

[![CI](https://github.com/BoilerShelf/fastapi-celery-llm-starter/actions/workflows/ci.yml/badge.svg)](https://github.com/BoilerShelf/fastapi-celery-llm-starter/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Run slow LLM calls in the background with FastAPI, Celery and Redis: the API returns a job id at once, a Celery worker calls the model, and every job ends with a result or a clear reason. It is a small backend for developers who want to move a slow AI task out of the web request.

The example job is a text summary. Replace it with your own slow AI task. You bring the model: add your own API key, or plug in your own LangChain or LlamaIndex model. Without a key the app still starts, and sending a job returns a clear error that names the variable to set.

Need the full application? See [BoilerShelf AI SaaS Core](https://www.boilershelf.com/store/micro-saas-products/boilershelf-ai-saas-core?utm_source=github&utm_medium=readme&utm_campaign=fastapi-celery-llm-starter).

## Example: an LLM job from queued to succeeded

A real run with `gemini-3.5-flash-lite` on a made-up text. The reply to `POST`, at once:

```json
{"job_id": "5e03168311014bdc96ed750252b9845c", "status": "queued"}
```

The same job a few seconds later:

```json
{
  "job_id": "5e03168311014bdc96ed750252b9845c",
  "status": "succeeded",
  "attempts": 1,
  "max_attempts": 3,
  "result": "The Northwind Bakery team met on Monday to plan their move to a new kitchen. Due to supplier delays, the ovens will now arrive two weeks later than originally planned, on 14 March. Sara is responsible for ordering new shelving by Friday, and Tom will measure the old mixer to ensure it fits through the back door. The shop will close for three days from 17 to 19 March, with regular customers notified via a sign and an email. The budget remains unchanged.",
  "error": null,
  "message": null,
  "last_error": null,
  "created_at": "2026-12-29T06:58:35.682024Z",
  "started_at": "2026-12-29T06:58:38.662922Z",
  "next_attempt_at": null,
  "finished_at": "2026-12-29T06:58:41.406632Z",
  "note": "Kept for 60 minutes after the job finishes."
}
```

## Features

- A web request that does not wait for a slow model: `202` with a job id.
- A job record of its own in Redis, so an unknown id is a `404` and not "waiting".
- A status that says what is happening, with the tries used, why the last one failed and when the next one starts.
- Retry for temporary errors only, waiting longer each time, or as long as the provider asks, up to 60 seconds.
- Every job ends: a time limit, a lost worker and a job that no worker starts all become `failed` with a reason.
- One model call per try: no second run of the same message, and no call for a job that has already ended.
- `Idempotency-Key`, so sending a request twice does not pay twice.

**Stack:** Python 3.12, FastAPI, Celery, Redis, LangChain, LlamaIndex (optional), Docker Compose, pytest.

## Quick start: run FastAPI and Celery locally

Needs Docker and an API key from your model provider.

```bash
git clone https://github.com/BoilerShelf/fastapi-celery-llm-starter.git
cd fastapi-celery-llm-starter
cp backend/.env.example backend/.env
```

Open `backend/.env` and set `OPENAI_API_KEY`. For another provider see [Choose a model](#choose-a-model). Then:

```bash
docker compose up
```

In a second terminal:

```bash
curl -X POST http://localhost:8000/api/v1/summaries -H "Content-Type: application/json" \
  -d '{"text": "The ovens arrive on 14 March, two weeks late. Sara orders the shelving by Friday. The shop closes from 17 to 19 March."}'
```

Jobs and results are kept in Redis for one hour after the job finishes, then removed.

Copy `job_id` from the reply and ask for the status:

```bash
curl http://localhost:8000/api/v1/summaries/paste-the-job-id-here
```

The API listens on http://localhost:8000, with interactive docs at http://localhost:8000/docs.

## API: send a job and read its status

| Route | Use |
|---|---|
| `POST /api/v1/summaries` | Body `{"text": "..."}`, 1 to 20,000 characters. Optional header `Idempotency-Key`, up to 200 characters. `202` |
| `GET /api/v1/summaries/{job_id}` | The job now |

`GET /health` returns `{"status": "ok", "redis": "ok"}`, or `"redis": "unreachable"`.

### Status

| `status` | Meaning |
|---|---|
| `queued` | Waiting for a worker |
| `running` | The model call is in progress |
| `retrying` | A try failed. See `last_error` and `next_attempt_at` |
| `succeeded` | `result` holds the summary |
| `failed` | `error` and `message` say why |

There is no percentage: one model call reports none.

### Why a job fails

A failed job is still a `200` answer.

| `error` | Meaning |
|---|---|
| `PROVIDER_UNAVAILABLE` | Temporary errors until the tries ran out |
| `PROVIDER_REJECTED` | An error that another try cannot fix, such as a wrong key |
| `INVALID_REPLY` | The reply was empty, cut off or blocked |
| `JOB_TIMEOUT` | One try took longer than the time limit |
| `WORKER_LOST` | The worker stopped while the job was running |
| `NOT_STARTED` | No worker started the job within 10 minutes |

With `Idempotency-Key`, the same key and text return the same job, also when it failed. To try again, send a new key.

### Request errors

All errors have the shape `{"error": {"code": "...", "message": "...", "details": {}}}`. Text from the provider's own error is not passed to the client.

| Status | `error.code` | Cause |
|---|---|---|
| `422` | `VALIDATION_ERROR` | The request is not valid |
| `404` | `JOB_NOT_FOUND` | Unknown or expired id |
| `409` | `IDEMPOTENCY_KEY_REUSED` | Same key, different text |
| `400` | `PROVIDER_KEY_MISSING` | No key. The message names the variable |
| `400` | `PROVIDER_PACKAGE_MISSING`, `PROVIDER_UNKNOWN`, `MODEL_FACTORY_INVALID` | A model setting needs fixing |
| `503` | `QUEUE_UNAVAILABLE` | Redis cannot be reached |

## How it works: API, Redis and a Celery worker

```text
POST --> API: writes the job record, then queues the job id --> Redis
                                                                 |
                      worker: takes the id, marks "running" <----+
                        |
                        +--> model --> "succeeded" or "failed"
                        |
                        +--> temporary error --> "retrying" --> queued again

GET  --> API: reads the job record from Redis
```

The record is in `backend/app/services/jobs.py`, the task in `backend/app/worker.py` and the model call in `backend/app/services/summarise.py`.

**A lost job is not run again by itself.** Celery can be told to hand a job to another worker when one dies (`acks_late`). This kit leaves that off: the dead worker may already have called the model, and a second run would be paid for without you knowing. The job is reported as `WORKER_LOST` once its time limit plus 10 seconds has passed, and you decide whether to send it again.

**The text stays in the job record.** Only the job id goes through the queue. The text is removed from the record when the job ends.

**Stopping the worker** with `docker compose stop` waits for the running job, up to 150 seconds. Raise `stop_grace_period` in `docker-compose.yml` if you raise the time limit.

**More jobs at once:** raise `--concurrency`, or run more workers. It does not make one job faster.

**Limits of this kit.** A restart of Redis can lose jobs. A queue that is more than 10 minutes long fails the jobs at its end: raise `MAX_WAIT_SECONDS`.

Your text is sent to the model provider you choose. The model is told not to follow instructions inside the text and to use only what it says, but it can still do both. Check your provider's data terms before you use real text.

**This API has no login and spends your key.** For that reason Docker publishes it on `127.0.0.1` only. Put authentication in front of it before anyone else can reach it.

## Choose a model

Set these in `backend/.env`:

| `MODEL_PROVIDER` | `MODEL_NAME` | Key |
|---|---|---|
| `openai` (default) | `gpt-6-luna` (default) | `OPENAI_API_KEY` or `MODEL_API_KEY` |
| `google_genai` | for example `gemini-3.5-flash-lite` | `GOOGLE_API_KEY` or `MODEL_API_KEY` |
| `anthropic`, `groq` | a model id from that provider | `ANTHROPIC_API_KEY`, `GROQ_API_KEY` or `MODEL_API_KEY` |
| `llamaindex:openai` | an OpenAI model id | `OPENAI_API_KEY` or `MODEL_API_KEY` |
| `custom` | not used | your function reads its own |

The packages for all of these are installed by default.

For your own model, set `MODEL_PROVIDER=custom` and `MODEL_FACTORY=module:function`. The function takes no arguments and returns a LangChain chat model or a LlamaIndex LLM. Put the module in `backend/` and rebuild with `docker compose up --build`. Switch off your model's own retries, so that `attempts` counts real calls. A LlamaIndex model does not report why it stopped, so for it only an empty reply is caught, not a cut-off one.

**What has been checked.** On 2026-12-30, on Linux, without Docker, `openai` with `gpt-6-luna` answered three real requests through the API, Redis and a Celery worker: a short text, a longer text and a text that told the model to reply with one other word, which it did not do. On 2026-12-29, on Linux, without Docker, with a Redis 8.0.5 server, the API and a real Celery worker, `google_genai` with `gemini-3.5-flash-lite` answered real requests: a short and a long text, and a text that told the model to reply with one other word, which it did not do. Also run: a job sent before the worker started, a worker stopped during a job, a worker killed during a job, a wrong key and no key.

On 2026-12-30 `docker compose up` was run on Linux with a stand-in model set through `MODEL_FACTORY`: a finished job, a retry, a refused job, a request without a key, and stopping the worker during a job.

Not run: Anthropic, Groq, LlamaIndex and custom models against a real provider, a retry against a real provider, macOS, Windows. Confirm your key and model id on first use.

## Configuration

All settings are environment variables, read from `backend/.env` by the API and the worker. See `backend/.env.example`. After a change run `docker compose up -d` again.

| Variable | Default | Use |
|---|---|---|
| `MODEL_PROVIDER` | `openai` | Who builds the model |
| `MODEL_NAME` | `gpt-6-luna` | Model id |
| `MODEL_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`, `GROQ_API_KEY` | empty | Your key |
| `MODEL_FACTORY` | empty | Only for `custom` |
| `REDIS_URL` | `redis://localhost:6379/0` | Queue and job records. Compose sets it |
| `JOB_TIMEOUT_SECONDS` | `120` | Time limit for one try |
| `MAX_RETRIES` | `2` | Extra tries after a temporary error |
| `RETRY_BASE_SECONDS` | `2` | First wait before a new try, doubled each time |
| `MAX_WAIT_SECONDS` | `600` | How long a job may wait for a worker |
| `JOB_TTL_SECONDS` | `3600` | How long a finished job is kept |

## Run without Docker

Needs Linux or macOS (Celery's worker does not support Windows: use Docker there), Python 3.12 or newer, [uv](https://docs.astral.sh/uv/) and a Redis server.

```bash
cd backend
cp .env.example .env      # then set OPENAI_API_KEY
uv sync
uv run uvicorn main:app --port 8000
```

In a second terminal:

```bash
cd backend
uv run celery -A app.worker worker --loglevel info
```

With plain `pip`: `python -m venv .venv`, activate it, `pip install -e .`, then the same two commands without `uv run`.

## Tests and linting

```bash
cd backend
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

39 tests run with no API key. They need `redis-server` installed, and start a private copy and real workers. To use a Redis you keep for tests, set `TEST_REDIS_URL`: **the tests empty that database.** Their fake models live in `backend/tests/` only. CI runs the linter, the tests and a secret scan on pull requests and on pushes to `main`.

## Project layout

```text
backend/
  main.py                    app factory, /health
  app/worker.py              the Celery app and the task
  app/routers/               the two job routes
  app/schemas/summary.py     request and reply bodies
  app/services/jobs.py       the job record
  app/services/summarise.py  the model call
  app/services/errors.py     temporary or permanent
  app/providers/             LangChain, LlamaIndex and custom providers
  app/core/                  settings and the error shape
  tests/                     fakes and tests
```

## What is not included

A saved job history, cancelling a job, a list of jobs, progress in percent, scheduled jobs, more than one kind of job, several queues or priorities, webhooks or email when done, usage and cost records, a dashboard, accounts, limits per user.

## Taking it further

To use this for real you would add: job records in a database, accounts and limits per user, a cancel button, a record of tokens and cost, and an alert when jobs start failing.

## Free kit or full kit

| | This free kit | [BoilerShelf AI SaaS Core](https://www.boilershelf.com/store/micro-saas-products/boilershelf-ai-saas-core?utm_source=github&utm_medium=readme&utm_campaign=fastapi-celery-llm-starter) |
|---|---|---|
| Interface | API only | Next.js dashboard |
| Celery is used for | The slow model call | Usage logging, calculations and diagnostics |
| Data | Job records in Redis, removed after an hour | PostgreSQL with Alembic migrations |
| Accounts | None | Users, roles and invitations |
| Billing | None | Stripe in the Multi-Tenant edition |

The full kit column comes from its product page. Editions differ.

## FAQ

**Does it need an API key?**
Yes, for a real model: set the key for your provider or plug in your own model through `MODEL_FACTORY`. Without a key the app starts and sending a job returns a clear error.

**Which errors are retried?**
Only temporary ones, up to `MAX_RETRIES` extra tries, waiting longer each time or as long as the provider asks, up to 60 seconds. A wrong key fails at once.

**What happens when a worker dies during a job?**
The job is reported as `WORKER_LOST` and is not run again by itself, because the model call may already have been paid for. You decide whether to send it again.

**Can I use it in a commercial project?**
Yes. It is MIT licensed. Add authentication first: the API has no login and spends your key.

## Learn more

- Guide: [AI SaaS Architecture on FastAPI and Next.js](https://www.boilershelf.com/articles/ai-saas-architecture-how-to-structure-a-fastapi-and-nextjs-product?utm_source=github&utm_medium=readme&utm_campaign=fastapi-celery-llm-starter)
- Full application: [BoilerShelf AI SaaS Core](https://www.boilershelf.com/store/micro-saas-products/boilershelf-ai-saas-core?utm_source=github&utm_medium=readme&utm_campaign=fastapi-celery-llm-starter) is paid source code for a complete AI SaaS foundation.
- All kits: [boilershelf.com](https://www.boilershelf.com/?utm_source=github&utm_medium=readme&utm_campaign=fastapi-celery-llm-starter)

## Contributing

Bug reports and small fixes are welcome. Please open an issue before a large change.

## License

MIT. See [LICENSE](LICENSE).
