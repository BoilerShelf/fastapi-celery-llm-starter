"""Fake models for MODEL_PROVIDER=custom. The text of a job picks what the model does."""

import time
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from redis import Redis

from app.core.config import get_settings

SECRET_REPLY = "A summary that must never reach a log."


class ProviderError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__("provider text that must never reach a client")
        self.status_code = status_code


class FakeModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "fake"

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        text = messages[-1].text
        # Counted in Redis, because the calls happen in worker processes.
        redis = Redis.from_url(get_settings().redis_url)
        calls = redis.incr(f"calls:{text}")
        word = text.split()[0]
        if word == "down" or (word == "flaky" and calls == 1):
            raise ProviderError(503)
        if word == "rejected":
            raise ProviderError(401)
        if word in ("slow", "kill"):
            time.sleep(60)
        if word == "openai-slow":
            _call_slow_server(text.split()[1])
        metadata = {"finish_reason": "length"} if word == "cut" else {}
        reply = "" if word == "empty" else SECRET_REPLY
        message = AIMessage(content=reply, response_metadata=metadata)
        return ChatResult(generations=[ChatGeneration(message=message)])


def _call_slow_server(url: str) -> None:
    """A real OpenAI client stuck on a server that never answers."""
    from openai import OpenAI

    client = OpenAI(api_key="not-a-key", base_url=url, max_retries=0, http_client=httpx.Client())
    client.chat.completions.create(model="m", messages=[{"role": "user", "content": "hi"}])


def build() -> FakeModel:
    return FakeModel()
