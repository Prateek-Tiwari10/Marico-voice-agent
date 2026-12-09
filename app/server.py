"""FastAPI app: serves the call page and runs one voice turn per request.

A turn is speech-to-text, then the LLM reply with item extraction, then catalogue and
unit resolution in Python, then text-to-speech. Each stage is timed and returned.
"""

import base64
import json
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import config
from app.catalog import match_product
from app.data import Retailer, get_store
from app.llm import LLMError, LLMResult, chat
from app.prompts import UNCLEAR_SPEECH, greeting_instruction, system_prompt
from app.units import resolve
from app.voice import VoiceError, choose_tts_language, synthesize, transcribe

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    store = get_store()
    for issue in store.issues:
        logger.info("Data: %s", issue)
    yield


app = FastAPI(title="Marico GT Voice Agent", lifespan=lifespan)


@app.exception_handler(VoiceError)
@app.exception_handler(LLMError)
async def service_error(_: Request, error: Exception) -> JSONResponse:
    # A failing speech or model service is shown to the operator; the call page stays usable.
    stage = "voice" if isinstance(error, VoiceError) else "llm"
    return JSONResponse(status_code=502, content={"error": str(error), "stage": stage})


class StartRequest(BaseModel):
    retailer_id: str


def _retailer(retailer_id: str) -> Retailer:
    retailer = get_store().get_retailer(retailer_id)
    if retailer is None:
        raise HTTPException(status_code=404, detail=f"Unknown retailer {retailer_id}")
    return retailer


def _history_messages(history_json: str) -> list[dict]:
    """Converts the browser's transcript into chat messages, keeping the most recent ones."""
    try:
        history = json.loads(history_json or "[]")
    except json.JSONDecodeError as error:
        raise HTTPException(status_code=400, detail="history must be a JSON list") from error
    roles = {"retailer": "user", "agent": "assistant"}
    messages = [
        {"role": roles[entry["role"]], "content": str(entry["text"])}
        for entry in history
        if isinstance(entry, dict) and entry.get("role") in roles and entry.get("text")
    ]
    return messages[-config.LLM_MAX_HISTORY_MESSAGES:]


def ask_agent(retailer: Retailer, history: list[dict], retailer_text: str) -> LLMResult:
    """Gets the agent's next reply and the items extracted from the retailer's last message."""
    messages = [
        {"role": "system", "content": system_prompt(retailer, get_store())},
        *history,
        {"role": "user", "content": retailer_text},
    ]
    result = chat(messages, json_output=True)
    if not isinstance(result.data, dict) or not str(result.data.get("reply", "")).strip():
        raise LLMError("Model reply was empty")
    return result


def _option(sku_id: str, packs: int | None) -> dict:
    product = get_store().get_product(sku_id)
    return {"sku_id": sku_id, "product": product.label if product else sku_id, "packs": packs}


def understand_items(items: list, retailer_id: str) -> list[dict]:
    """Resolves extracted items to SKUs and pack counts, or to what still needs asking."""
    store = get_store()
    history = store.get_history(retailer_id)
    understood = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        product_text = str(item.get("product_text") or "")
        match = match_product(product_text, store)
        resolution = resolve(match.candidates, item.get("quantity"), item.get("unit_said"), history)
        entry = {
            "product_text": product_text,
            "quantity": item.get("quantity"),
            "unit_said": item.get("unit_said"),
            "status": "no_match" if match.status == "no_match" else resolution.kind,
            "sku_id": resolution.sku_id,
            "packs": resolution.packs,
            "needs_confirmation": resolution.needs_confirmation,
            "options": [_option(sku, packs) for sku, packs in resolution.options],
            "alternatives": [product.label for product in match.alternatives],
        }
        if match.status == "no_match":
            entry["summary"] = f"Not a Marico catalogue product: {product_text}"
        elif resolution.kind == "resolved":
            product = store.get_product(resolution.sku_id)
            entry["summary"] = f"{product.sku_id} {product.label} × {resolution.packs}"
            if resolution.needs_confirmation:
                entry["summary"] += " (usual pack, to confirm)"
        else:
            entry["summary"] = f"Needs clarification: {resolution.message}"
        understood.append(entry)
    return understood


def _reply_payload(retailer: Retailer, result: LLMResult, stt_language: str | None) -> tuple[dict, int]:
    reply = str(result.data["reply"]).strip()
    # The reply's own language goes first: TTS must match the script the text is written in.
    preferred = config.LANGUAGE_CODES.get(retailer.language)
    language = choose_tts_language(result.data.get("language"), stt_language, preferred)
    speech = synthesize(reply, language)
    payload = {
        "reply": reply,
        "reply_language": language,
        "audio_b64": base64.b64encode(speech.audio_bytes).decode("ascii"),
        "model": result.model,
    }
    return payload, speech.ms


@app.get("/")
def index() -> RedirectResponse:
    return RedirectResponse("/call.html")


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "sarvam_key": bool(config.SARVAM_API_KEY),
        "groq_key": bool(config.GROQ_API_KEY),
        "llm_model": config.LLM_MODEL,
        "stt_model": config.STT_MODEL,
        "tts_model": config.TTS_MODEL,
    }


@app.get("/api/retailers")
def retailers() -> list[dict]:
    return [
        {
            "retailer_id": r.retailer_id,
            "name": r.name,
            "city": r.city,
            "language": r.language,
            "do_not_call": r.do_not_call,
        }
        for r in get_store().retailers.values()
    ]


@app.post("/api/voice/start")
def start_call(request: StartRequest) -> dict:
    """Generates and speaks the opening greeting in the retailer's preferred language."""
    started = time.perf_counter()
    retailer = _retailer(request.retailer_id)
    result = ask_agent(retailer, [], greeting_instruction(retailer))
    payload, tts_ms = _reply_payload(retailer, result, None)
    total_ms = round((time.perf_counter() - started) * 1000)
    return {**payload, "timings": {"stt_ms": 0, "llm_ms": result.ms, "tts_ms": tts_ms, "total_ms": total_ms}}


@app.post("/api/voice/turn")
def voice_turn(
    audio: UploadFile = File(...),
    retailer_id: str = Form(...),
    history: str = Form("[]"),
    duration_ms: int | None = Form(None),
) -> dict:
    """Runs one retailer turn: STT, LLM reply and extraction, resolution, TTS."""
    started = time.perf_counter()
    retailer = _retailer(retailer_id)
    messages = _history_messages(history)

    transcript = transcribe(
        audio.file.read(),
        audio.filename or "turn.webm",
        duration_s=duration_ms / 1000 if duration_ms else None,
    )
    result = ask_agent(retailer, messages, transcript.text or UNCLEAR_SPEECH)
    understood = understand_items(result.data.get("items", []), retailer.retailer_id) if transcript.text else []
    payload, tts_ms = _reply_payload(retailer, result, transcript.language_code)

    timings = {
        "stt_ms": transcript.ms,
        "llm_ms": result.ms,
        "tts_ms": tts_ms,
        "total_ms": round((time.perf_counter() - started) * 1000),
    }
    logger.info("Turn %s %s", retailer.retailer_id, timings)
    return {
        "transcript": transcript.text,
        "stt_language": transcript.language_code,
        "stt_confidence": transcript.language_probability,
        "understood": understood,
        **payload,
        "timings": timings,
    }


app.mount("/", StaticFiles(directory=config.BASE_DIR / "web", html=True), name="web")
