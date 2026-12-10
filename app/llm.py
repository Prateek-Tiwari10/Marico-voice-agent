"""Thin Groq client: one chat call, optional JSON output, timed."""

import json
import logging
import time
from dataclasses import dataclass
from functools import lru_cache

import groq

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


@lru_cache(maxsize=1)
def _client() -> groq.Groq:
    if not config.GROQ_API_KEY:
        raise LLMError("GROQ_API_KEY is not set")
    return groq.Groq(api_key=config.GROQ_API_KEY)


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
        except groq.AuthenticationError as error:
            raise LLMError("Groq rejected the API key") from error
        except groq.APIError as error:
            logger.warning("Groq request to %s failed: %s", model, error)
    else:
        raise LLMError("Groq is not responding; both models failed")
    ms = round((time.perf_counter() - started) * 1000)

    data = None
    if json_output:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise LLMError(f"Model returned invalid JSON: {text[:200]}") from error
    return LLMResult(text=text, data=data, model=used_model, ms=ms)
