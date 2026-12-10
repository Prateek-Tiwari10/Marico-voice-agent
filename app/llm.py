"""Thin LLM client (OpenAI or Groq, each falling back to the other): one chat call, timed.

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
KEYS = {"openai": lambda: config.OPENAI_API_KEY, "groq": lambda: config.GROQ_API_KEY}

# Provider -> time until which it is skipped (no credit left, or the key was refused).
_down_until: dict[str, float] = {}


@lru_cache(maxsize=2)
def _client(provider: str) -> groq.Groq | openai.OpenAI:
    # A short timeout and one retry: a stuck request must not hold a live phone call.
    options = {"timeout": config.LLM_TIMEOUT_SECONDS, "max_retries": 1}
    if provider == "openai":
        return openai.OpenAI(api_key=config.OPENAI_API_KEY, **options)
    return groq.Groq(api_key=config.GROQ_API_KEY, **options)


def route() -> list[tuple[str, str]]:
    """(provider, model) pairs in the order they are tried: the chosen provider's two models,
    then the other provider's, if its key is set. Providers in their cool-down come last."""
    primary = config.LLM_PROVIDER if config.LLM_PROVIDER in config.LLM_MODELS else "groq"
    pairs = [(primary, config.LLM_MODEL), (primary, config.LLM_FALLBACK_MODEL)]
    for provider, models in config.LLM_MODELS.items():
        if provider != primary:
            pairs += [(provider, model) for model in models]
    pairs = [pair for pair in dict.fromkeys(pairs) if KEYS[pair[0]]()]
    if not pairs:
        raise LLMError("No LLM key is set (GROQ_API_KEY or OPENAI_API_KEY)")
    now = time.monotonic()
    return sorted(pairs, key=lambda pair: _down_until.get(pair[0], 0) > now)


def _lasting(error: Exception) -> bool:
    """A refused key or an empty balance will not fix itself within a call."""
    text = str(error).lower()
    return isinstance(error, AUTH_ERRORS) or "insufficient_quota" in text or "no credits" in text


def _create(options: dict):
    """Runs one chat-completions request along the route; returns (response, model)."""
    errors = []
    for provider, model in route():
        request = {**options, "model": model}
        if model.startswith("openai/gpt-oss"):
            request["reasoning_effort"] = config.LLM_REASONING_EFFORT
        try:
            return _client(provider).chat.completions.create(**request), model
        except API_ERRORS as error:
            logger.warning("LLM request to %s %s failed: %s", provider, model, error)
            errors.append(f"{provider} {model}")
            if _lasting(error):
                _down_until[provider] = time.monotonic() + config.LLM_PROVIDER_COOLDOWN_SECONDS
    raise LLMError(f"No model is responding (tried {', '.join(errors)})")


def chat(messages: list[dict], json_output: bool = False, max_tokens: int = 600) -> LLMResult:
    """Sends a chat request and returns the reply text (and parsed JSON if requested).

    Tries the models along route() until one answers, so one provider failing, or running
    out of credit, does not drop the call.
    """
    started = time.perf_counter()
    options = {"messages": messages, "max_completion_tokens": max_tokens, "temperature": 0.3}
    if json_output:
        options["response_format"] = {"type": "json_object"}
    response, used_model = _create(options)
    text = response.choices[0].message.content or ""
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

    Like chat(), the next model on the route is tried if one fails, which also covers the
    occasional malformed tool call that a provider rejects.
    """
    started = time.perf_counter()
    options = {"messages": messages, "max_completion_tokens": max_tokens, "temperature": 0.3}
    if tools:
        options["tools"] = tools
        options["tool_choice"] = tool_choice
    response, model = _create(options)

    message = response.choices[0].message
    calls = [
        ToolCall(id=call.id, name=call.function.name, arguments=call.function.arguments or "{}")
        for call in message.tool_calls or []
    ]
    ms = round((time.perf_counter() - started) * 1000)
    return ToolReply(text=(message.content or "").strip(), tool_calls=calls, model=model, ms=ms)
