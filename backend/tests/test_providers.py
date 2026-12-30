"""Your own model through MODEL_FACTORY. No key and no network."""

from types import SimpleNamespace

import pytest

from app.core.config import Settings
from app.core.exceptions import AppError
from app.providers import build_chat_model
from app.services.summarise import summarise_text


class FakeLlamaIndexLLM:
    def chat(self, messages):
        return SimpleNamespace(message=SimpleNamespace(content="Short."))


def build_llm() -> FakeLlamaIndexLLM:
    return FakeLlamaIndexLLM()


def settings(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_llamaindex_model_writes_a_summary():
    model = build_chat_model(settings(model_factory="tests.test_providers:build_llm"))

    assert summarise_text(model, "long text") == "Short."


@pytest.mark.parametrize("factory", ["", "no_such_module:build", "builtins:dict"])
def test_bad_factory_is_named(factory):
    with pytest.raises(AppError) as error:
        build_chat_model(settings(model_factory=factory))

    assert error.value.code == "MODEL_FACTORY_INVALID"


@pytest.mark.parametrize("provider", ["openai", "anthropic", "groq", "google_genai"])
def test_library_retries_are_off(provider):
    model = build_chat_model(
        settings(model_provider=provider, model_name="some-model", model_api_key="not-a-key")
    )

    assert model.max_retries == (1 if provider == "google_genai" else 0)
