from types import SimpleNamespace

import httpx
import openai

from app import config, llm


def _no_credit():
    request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx.Response(429, request=request)
    return openai.RateLimitError("You have no credits remaining", response=response, body=None)


class FakeClient:
    def __init__(self, provider, calls):
        self.provider, self.calls = provider, calls
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **options):
        self.calls.append((self.provider, options["model"]))
        if self.provider == "openai":
            raise _no_credit()
        message = SimpleNamespace(content="namaste", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def test_falls_back_to_groq_and_skips_a_provider_without_credit(monkeypatch):
    calls = []
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "LLM_MODEL", "gpt-4.1-mini")
    monkeypatch.setattr(config, "LLM_FALLBACK_MODEL", "gpt-4o-mini")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "x")
    monkeypatch.setattr(config, "GROQ_API_KEY", "y")
    monkeypatch.setattr(llm, "_client", lambda provider: FakeClient(provider, calls))
    monkeypatch.setattr(llm, "_down_until", {})

    reply = llm.chat_with_tools([{"role": "user", "content": "hi"}], None)
    assert reply.model == "openai/gpt-oss-120b" and reply.text == "namaste"
    assert calls[:2] == [("openai", "gpt-4.1-mini"), ("openai", "gpt-4o-mini")]

    calls.clear()
    llm.chat_with_tools([{"role": "user", "content": "hi"}], None)
    assert calls == [("groq", "openai/gpt-oss-120b")]


def test_no_fallback_without_the_other_key(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai")
    monkeypatch.setattr(config, "OPENAI_API_KEY", "x")
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    assert {provider for provider, _ in llm.route()} == {"openai"}
