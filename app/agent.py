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
from app.tools import PRE_VERIFICATION_TOOLS, escalate_to_human, mark_do_not_call, run_tool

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


# Common Hindi words: a Latin-script reply containing several of them is Hinglish, not English.
HINGLISH_WORDS = {
    "ji", "hai", "hain", "ka", "ke", "ki", "aap", "aapka", "aapke", "kya", "nahi", "theek", "liye",
    "chahiye", "kar", "main", "hoon", "dhanyavaad", "baat", "abhi", "pichhli", "baar", "haan",
    "bhej", "dijiye", "karo", "kijiye", "wala", "wali", "aur", "bas", "sahi", "mujhe", "hum",
}

# Requests that must leave a record even if the model forgets the tool call. Python makes
# sure the ticket exists; the model still words the reply.
SAFETY_NETS = [
    ("discount_request", re.compile(r"discount|dis count|chhoot|chhut|डिस्काउंट|छूट|margin|मार्जिन|udhaar|उधार|credit", re.I)),
    ("human_request", re.compile(r"sales ?(rep|representative|man|person)|सेल्समैन|insaan|इंसान|manager|मैनेजर|"
                                 r"real person|human", re.I)),
    ("do_not_call", re.compile(r"(call|phone|फ़ोन|फोन|कॉल) mat|(call|phone) (mat|na) kar|don'?t call|do not call|"
                               r"(कॉल|फोन|फ़ोन) (मत|ना) कर", re.I)),
]


# A plain "yes, it's me" at the identity check. Any negation sends it to the model instead.
IDENTITY_YES = re.compile(r"main hi|mai hi|bol raha|bol rahi|haan|han ji|ji haan|\byes\b|speaking|it'?s me|"
                          r"मैं ही|बोल रहा|बोल रही|हाँ|हां", re.I)
# "Same order repeat kar do", "wahi order", "पिछला ऑर्डर": the last order again.
REPEAT_ORDER = re.compile(r"same\s+order|order\s+repeat|repeat\s+(?:kar|kr|order|it)|(?:wahi|vahi)\s+order\s+(?:bhej|de|kar)|"
                          r"(?:pichh?la|last)\s+order\s+(?:hi\s+)?(?:bhej|de|repeat|dobara|wala|jaisa)|same\s+as\s+last|"
                          r"(?:वही|पिछला)\s+(?:ऑर्डर|आर्डर)\s+(?:ही\s+)?(?:भेज|दे|रिपीट|दोबारा)|(?:ऑर्डर|आर्डर)\s+रिपीट|"
                          r"सेम\s+(?:ऑर्डर|आर्डर)", re.I)
# A complaint about the last order is never a request to repeat it.
COMPLAINT_WORDS = re.compile(r"galat|kam\s+aay|nahi\s+aay|nahin\s+aay|complaint|kharab|damage|wrong|"
                             r"गलत|कम\s+आ|नहीं\s+आ|शिकायत|खराब", re.I)
IDENTITY_NO = re.compile(r"nahi|nahin|nai\b|kaun|galat|wrong|\bnot\b|\bno\b|नहीं|गलत|कौन", re.I)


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


def reply_language(text: str, session_language: str) -> str:
    """The language the reply's voice should use: its script, or for Latin text, English
    unless it reads as Hinglish."""
    scripted = script_language(text, session_language)
    if scripted:
        return scripted
    words = set(re.findall(r"[a-z]+", text.lower()))
    if len(words & HINGLISH_WORDS) >= 2 and session_language != "en-IN":
        return session_language
    return "en-IN"


def spoken_language(text: str, session_language: str) -> str:
    """Infers the retailer's language from their words when speech-to-text gave none (text mode)."""
    scripted = script_language(text, session_language)
    if scripted:
        return scripted
    words = set(re.findall(r"[a-z]+", text.lower()))
    if words & HINGLISH_WORDS:
        return session_language if session_language != "en-IN" else "hi-IN"
    return "en-IN" if len(words) >= 2 else session_language


def _safety_nets(session: CallSession, retailer_text: str, used_tools: list[str]) -> None:
    """Records discount, human and do-not-call requests the model did not record itself."""
    if not session.identity_verified:
        return
    flags = set(session.flags)
    for kind, pattern in SAFETY_NETS:
        if not pattern.search(retailer_text):
            continue
        if kind == "do_not_call":
            if "mark_do_not_call" not in used_tools and "do_not_call" not in session.flags:
                mark_do_not_call(session)
        elif "escalate_to_human" not in used_tools and kind not in flags and "escalation" not in flags:
            escalate_to_human(session, f"Retailer said: {retailer_text}", kind)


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


def respond(session: CallSession, retailer_text: str, language_said: str | None = None) -> AgentReply:
    """Runs one retailer turn through the model and tools and returns what the agent says."""
    retailer_text = (retailer_text or "").strip()
    if not language_said and is_meaningful(retailer_text):
        language_said = spoken_language(retailer_text, session.language)
    session.add_turn("retailer", retailer_text or UNCLEAR_SPEECH, language_said)
    if language_said in config.TTS_LANGUAGES:
        session.language = language_said
    if not is_meaningful(retailer_text):
        return _ask_to_repeat(session, language_said)
    session.unclear_count = 0

    session.messages.append({"role": "user", "content": retailer_text})
    llm_ms, model, used_tools, text = 0, "", [], ""
    if not session.identity_verified and IDENTITY_YES.search(retailer_text) and not IDENTITY_NO.search(retailer_text):
        # A clear confirmation is recorded in code, so the call never stalls at the identity step.
        run_tool(session, "verify_retailer", '{"confirmed": true}')
        used_tools.append("verify_retailer")
    elif session.identity_verified and REPEAT_ORDER.search(retailer_text) and not COMPLAINT_WORDS.search(retailer_text):
        # "Same order repeat": last time's lines go into the order in code, so the model only has
        # to apply the changes the retailer named.
        result = run_tool(session, "repeat_last_order", "{}")
        used_tools.append("repeat_last_order")
        note = (f"The retailer asked to repeat the last order. Already added in code: {', '.join(result['added']) or 'nothing new'}. "
                "Confirm that in one short sentence. Apply only the changes the retailer named in the same "
                "sentence: update_item for a new count of a product already in the order ('33 ke badle 50' = 50), "
                "find_product for anything new.")
        if result["short_of_stock"]:
            note += (" Not added, short of stock (unless the retailer gave a new count for it, ask if the "
                     "available number is fine): " + "; ".join(
                         f"{s['product']}: last time {s['last_qty']}, only {s['stock']} available"
                         for s in result["short_of_stock"]))
        note += " A count the retailer said belongs only to the product they said it with; never move it to another."
        session.messages.append({"role": "system", "content": note})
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
    # Models sometimes repeat an earlier line of theirs after the answer; that line is dropped.
    said_before = {turn["text"] for turn in session.transcript if turn["speaker"] == "agent"}
    text = "\n".join(line for line in _clean(text).splitlines() if line.strip() not in said_before).strip()
    text = text or FALLBACK_REPLIES.get(session.language, FALLBACK_REPLIES["hi-IN"])

    _safety_nets(session, retailer_text, used_tools)
    language = reply_language(text, session.language)
    session.messages.append({"role": "assistant", "content": text})
    session.add_turn("agent", text, language)
    _check_suggestion(session, text)
    return AgentReply(text=text, language=language, llm_ms=llm_ms, model=model, tools=used_tools)

