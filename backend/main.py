import logging

from fastapi import FastAPI
from redis import RedisError

from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.routers import summaries
from app.services.jobs import JobStore, connect

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="fastapi-celery-llm-starter")
    app.state.jobs = JobStore(connect(settings), settings)
    register_exception_handlers(app)
    app.include_router(summaries.router, prefix="/api/v1")

    @app.get("/health")
    def health() -> dict[str, str]:
        try:
            app.state.jobs.redis.ping()
        except RedisError:
            return {"status": "ok", "redis": "unreachable"}
        return {"status": "ok", "redis": "ok"}

    return app


app = create_app()
