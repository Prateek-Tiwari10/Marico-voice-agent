"""Thin LLM client (Groq or OpenAI): one chat call, optional JSON output, timed.

Both providers expose the same chat-completions API, so the rest of the app does not
know which one is in use.
"""

import json
import logging
import time
from dataclasses import dataclass
from functools import lru_cache

import groq
import openai

from app import config

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Raised when the model cannot be reached or returns unusable output."""


@dataclass(frozen=True)
class LLMResult:
    text: str
    data: dict | None
    model: str
    ms: int


# Error types of both SDKs, so a failure from either provider is handled the same way.
AUTH_ERRORS = (groq.AuthenticationError, openai.AuthenticationError)
API_ERRORS = (groq.APIError, openai.APIError)


@lru_cache(maxsize=1)
def _client() -> groq.Groq | openai.OpenAI:
    # A short timeout and one retry: a stuck request must not hold a live phone call.
    options = {"timeout": config.LLM_TIMEOUT_SECONDS, "max_retries": 1}
    if config.LLM_PROVIDER == "openai":
        if not config.OPENAI_API_KEY:
            raise LLMError("OPENAI_API_KEY is not set")
        return openai.OpenAI(api_key=config.OPENAI_API_KEY, **options)
    if not config.GROQ_API_KEY:
        raise LLMError("GROQ_API_KEY is not set")
    return groq.Groq(api_key=config.GROQ_API_KEY, **options)


def _request(model: str, messages: list[dict], json_output: bool, max_tokens: int) -> str:
    options = {"model": model, "messages": messages, "max_completion_tokens": max_tokens, "temperature": 0.3}
    if model.startswith("openai/gpt-oss"):
        options["reasoning_effort"] = config.LLM_REASONING_EFFORT
    if json_output:
        options["response_format"] = {"type": "json_object"}
    response = _client().chat.completions.create(**options)
    return response.choices[0].message.content or ""


def chat(messages: list[dict], json_output: bool = False, max_tokens: int = 600) -> LLMResult:
    """Sends a chat request and returns the reply text (and parsed JSON if requested).

    Falls back to the secondary model once if the primary one fails, so a single
    provider hiccup does not drop the call.
    """
    started = time.perf_counter()
    text, used_model = "", config.LLM_MODEL
    for model in dict.fromkeys([config.LLM_MODEL, config.LLM_FALLBACK_MODEL]):
        used_model = model
        try:
            text = _request(model, messages, json_output, max_tokens)
            break
        except AUTH_ERRORS as error:
            raise LLMError(f"{config.LLM_PROVIDER} rejected the API key") from error
        except API_ERRORS as error:
            logger.warning("LLM request to %s failed: %s", model, error)
    else:
        raise LLMError(f"{config.LLM_PROVIDER} is not responding; both models failed")
    ms = round((time.perf_counter() - started) * 1000)

    data = None
    if json_output:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise LLMError(f"Model returned invalid JSON: {text[:200]}") from error
    return LLMResult(text=text, data=data, model=used_model, ms=ms)


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ToolReply:
    text: str
    tool_calls: list[ToolCall]
    model: str
    ms: int

    def as_message(self) -> dict:
        """The assistant message to append to the history before the tool results."""
        message = {"role": "assistant", "content": self.text}
        if self.tool_calls:
            message["tool_calls"] = [
                {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
                for call in self.tool_calls
            ]
        return message


def chat_with_tools(
    messages: list[dict], tools: list[dict] | None, max_tokens: int = 500, tool_choice: str = "auto"
) -> ToolReply:
    """Sends a chat request with tool schemas; the model replies with text or tool calls.

    Like chat(), the fallback model is tried once if the primary one fails, which also
    covers the occasional malformed tool call that the provider rejects.
    """
    started = time.perf_counter()
    for model in dict.fromkeys([config.LLM_MODEL, config.LLM_FALLBACK_MODEL]):
        options = {"model": model, "messages": messages, "max_completion_tokens": max_tokens, "temperature": 0.3}
        if tools:
            options["tools"] = tools
            options["tool_choice"] = tool_choice
        if model.startswith("openai/gpt-oss"):
            options["reasoning_effort"] = config.LLM_REASONING_EFFORT
        try:
            response = _client().chat.completions.create(**options)
            break
        except AUTH_ERRORS as error:
            raise LLMError(f"{config.LLM_PROVIDER} rejected the API key") from error
        except API_ERRORS as error:
            logger.warning("LLM request to %s failed: %s", model, error)
    else:
        raise LLMError(f"{config.LLM_PROVIDER} is not responding; both models failed")

    message = response.choices[0].message
    calls = [
        ToolCall(id=call.id, name=call.function.name, arguments=call.function.arguments or "{}")
        for call in message.tool_calls or []
    ]
    ms = round((time.perf_counter() - started) * 1000)
    return ToolReply(text=(message.content or "").strip(), tool_calls=calls, model=model, ms=ms)
