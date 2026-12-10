"""The agent loop: retailer text in, agent reply out, with tool calls in between.

Messages and tool schemas go to the model; any tool calls are run in Python and their
results appended; this repeats until the model answers in text (at most MAX_TOOL_ROUNDS
rounds). The system prompt is rebuilt every round, so it switches to the full context the
moment identity is verified.
"""

import json
import logging
import re
import time
from dataclasses import dataclass, field

from app import config
from app.llm import LLMError, chat_with_tools
from app.prompts import GREETING_INSTRUCTION, GREETINGS, UNCLEAR_SPEECH, system_prompt
from app.session import CallSession
from app.tool_schemas import schemas_for
from app.tools import PRE_VERIFICATION_TOOLS, run_tool

logger = logging.getLogger(__name__)

UNCLEAR_REPLIES = {
    "hi-IN": "माफ़ कीजिए जी, आवाज़ साफ़ नहीं आई। क्या आप एक बार फिर बोल सकते हैं?",
    "en-IN": "Sorry ji, I could not hear that clearly. Could you please say it again?",
}
FALLBACK_REPLIES = {
    "hi-IN": "माफ़ कीजिए जी, एक बार फिर बताइए?",
    "en-IN": "Sorry ji, could you say that once more?",
}

# Unicode blocks of the scripts the speech service speaks, mapped to a language code.
SCRIPTS = [
    ("ঀ", "৿", "bn-IN"), ("਀", "੿", "pa-IN"), ("઀", "૿", "gu-IN"),
    ("଀", "୿", "od-IN"), ("஀", "௿", "ta-IN"), ("ఀ", "౿", "te-IN"),
    ("ಀ", "೿", "kn-IN"), ("ഀ", "ൿ", "ml-IN"), ("ऀ", "ॿ", "hi-IN"),
]


@dataclass
class AgentReply:
    text: str
    language: str
    llm_ms: int = 0
    model: str = ""
    tools: list[str] = field(default_factory=list)


def script_language(text: str, session_language: str) -> str | None:
    """Returns the language of the script the text is written in; None for Latin-only text.

    Devanagari is shared by Hindi and Marathi, so the session language decides between them.
    """
    counts: dict[str, int] = {}
    for character in text:
        for start, end, code in SCRIPTS:
            if start <= character <= end:
                counts[code] = counts.get(code, 0) + 1
    if not counts:
        return None
    code = max(counts, key=counts.get)
    if code == "hi-IN" and session_language == "mr-IN":
        return "mr-IN"
    return code


def is_meaningful(text: str) -> bool:
    return bool(text) and text != UNCLEAR_SPEECH and any(character.isalnum() for character in text)


def _clean(text: str) -> str:
    # Replies are spoken, so formatting characters are dropped.
    return re.sub(r"[*_#`]+", "", text).strip()


def _messages(session: CallSession) -> list[dict]:
    return [{"role": "system", "content": system_prompt(session)}, *session.messages]


def _text_only(session: CallSession, max_tokens: int):
    """A reply with tools switched off; the history may already hold tool messages."""
    names = None if session.identity_verified else PRE_VERIFICATION_TOOLS
    return chat_with_tools(_messages(session), schemas_for(names), max_tokens=max_tokens, tool_choice="none")


def _check_suggestion(session: CallSession, text: str) -> None:
    suggestion = session.recs.suggestion
    if suggestion and not session.suggestion_made:
        name = session.ctx.products[suggestion.sku_id].name.lower()
        if name in text.lower():
            session.suggestion_made = True


def greet(session: CallSession) -> AgentReply:
    """Opens the call. Hindi and English use a fixed line, so the first words need no model call."""
    retailer = session.retailer
    if session.language in GREETINGS:
        text = GREETINGS[session.language].format(shop=retailer.name)
        reply = AgentReply(text=text, language=session.language)
    else:
        instruction = GREETING_INSTRUCTION.format(language=retailer.language, shop=retailer.name)
        messages = [{"role": "system", "content": system_prompt(session)}, {"role": "user", "content": instruction}]
        result = chat_with_tools(messages, None, max_tokens=200)
        text = _clean(result.text)
        reply = AgentReply(text=text, language=script_language(text, session.language) or session.language,
                           llm_ms=result.ms, model=result.model)
    session.messages.append({"role": "assistant", "content": reply.text})
    session.add_turn("agent", reply.text, reply.language)
    return reply


def _ask_to_repeat(session: CallSession, spoken_language: str | None) -> AgentReply:
    """Unclear or empty speech: ask again without calling any tool, so nothing is guessed."""
    session.unclear_count += 1
    if session.unclear_count >= config.UNCLEAR_LIMIT:
        session.flag("unclear_speech", "repeated unclear speech")
    language = spoken_language if spoken_language in UNCLEAR_REPLIES else session.language
    started = time.perf_counter()
    if language in UNCLEAR_REPLIES:
        text, model = UNCLEAR_REPLIES[language], ""
    else:
        session.messages.append({"role": "user", "content": UNCLEAR_SPEECH})
        result = _text_only(session, max_tokens=150)
        session.messages.pop()
        text, model = _clean(result.text), result.model
    session.messages += [{"role": "user", "content": UNCLEAR_SPEECH}, {"role": "assistant", "content": text}]
    session.add_turn("agent", text, language)
    return AgentReply(text=text, language=language, llm_ms=round((time.perf_counter() - started) * 1000), model=model)


def respond(session: CallSession, retailer_text: str, spoken_language: str | None = None) -> AgentReply:
    """Runs one retailer turn through the model and tools and returns what the agent says."""
    retailer_text = (retailer_text or "").strip()
    session.add_turn("retailer", retailer_text or UNCLEAR_SPEECH, spoken_language)
    if spoken_language in config.TTS_LANGUAGES:
        session.language = spoken_language
    if not is_meaningful(retailer_text):
        return _ask_to_repeat(session, spoken_language)
    session.unclear_count = 0

    session.messages.append({"role": "user", "content": retailer_text})
    llm_ms, model, used_tools, text = 0, "", [], ""
    for _ in range(config.MAX_TOOL_ROUNDS):
        names = None if session.identity_verified else PRE_VERIFICATION_TOOLS
        reply = chat_with_tools(_messages(session), schemas_for(names))
        llm_ms += reply.ms
        model = reply.model
        if not reply.tool_calls:
            text = reply.text
            break
        session.messages.append(reply.as_message())
        for call in reply.tool_calls:
            result = run_tool(session, call.name, call.arguments)
            used_tools.append(call.name)
            session.messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result, ensure_ascii=False)})
    if not text:
        # Out of tool rounds, or an empty answer: one last request with tools switched off.
        try:
            final = _text_only(session, max_tokens=300)
            llm_ms += final.ms
            text = final.text
        except LLMError as error:
            logger.warning("Final reply failed: %s", error)
    text = _clean(text) or FALLBACK_REPLIES.get(session.language, FALLBACK_REPLIES["hi-IN"])

    # The prompt asks for Hindi in Devanagari, so a reply in Latin script only is English.
    language = script_language(text, session.language) or "en-IN"
    session.messages.append({"role": "assistant", "content": text})
    session.add_turn("agent", text, language)
    _check_suggestion(session, text)
    return AgentReply(text=text, language=language, llm_ms=llm_ms, model=model, tools=used_tools)

