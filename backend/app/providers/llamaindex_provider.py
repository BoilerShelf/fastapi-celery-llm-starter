"""LlamaIndex providers: `MODEL_PROVIDER=llamaindex:openai`, and the wrapper all LlamaIndex
models use.

llama-index-core is imported only when the model is called. A plain `uv sync` installs it.
"""

import importlib
import os
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from app.core.config import Settings
from app.core.exceptions import AppError
from app.providers.base import Provider, api_key, require_key

_ROLES = {"human": "user", "ai": "assistant", "system": "system"}

# choice -> (module, class). Add a line here to support another LlamaIndex LLM class.
LLAMAINDEX_LLMS = {"openai": ("llama_index.llms.openai", "OpenAI")}


class LlamaIndexChatModel(BaseChatModel):
    """Presents a LlamaIndex LLM as a LangChain chat model."""

    llm: Any

    @property
    def _llm_type(self) -> str:
        return "llamaindex"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        from llama_index.core.llms import ChatMessage

        converted = [ChatMessage(role=_ROLES.get(m.type, "user"), content=m.text) for m in messages]
        text = self.llm.chat(converted).message.content or ""
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text))])


class LlamaIndexProvider(Provider):
    def build(self, settings: Settings) -> BaseChatModel:
        target = LLAMAINDEX_LLMS.get(self.choice)
        if target is None:
            raise AppError(
                "PROVIDER_UNKNOWN",
                f"MODEL_PROVIDER={settings.model_provider} is not supported. "
                f"Use llamaindex:{' or llamaindex:'.join(LLAMAINDEX_LLMS)}, "
                "or MODEL_PROVIDER=custom.",
                status_code=400,
            )
        key = api_key(settings, self.choice)
        require_key(key, self.choice, os.environ)
        try:
            module_name, class_name = target
            llm_class = getattr(importlib.import_module(module_name), class_name)
        except ImportError as error:
            raise AppError(
                "PROVIDER_PACKAGE_MISSING",
                "LlamaIndex is not installed. Run: uv sync --extra llamaindex",
                status_code=400,
            ) from error
        # No retries here either: the worker does them.
        options: dict[str, object] = {"max_retries": 0}
        if key:
            options["api_key"] = key
        return LlamaIndexChatModel(llm=llm_class(model=settings.model_name, **options))
