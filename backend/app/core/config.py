"""Settings. The only place that reads the environment."""

from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # openai, anthropic, google_genai, groq (LangChain), llamaindex:openai, or custom.
    model_provider: str = "openai"
    model_name: str = "gpt-6-luna"
    # Secrets: loaded from the environment only, masked in repr and logs, never given a value here.
    model_api_key: SecretStr = SecretStr("")
    # Each provider's own variable, so that it also works from backend/.env without Docker.
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    google_api_key: SecretStr = SecretStr("")
    groq_api_key: SecretStr = SecretStr("")
    # Used with MODEL_PROVIDER=custom: your own model function, as "module:function".
    model_factory: str = ""

    redis_url: str = "redis://localhost:6379/0"
    job_timeout_seconds: int = Field(120, ge=1)
    max_retries: int = Field(2, ge=0)
    retry_base_seconds: float = Field(2, gt=0)
    max_wait_seconds: int = Field(600, ge=1)
    job_ttl_seconds: int = Field(3600, ge=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
