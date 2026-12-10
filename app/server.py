"""FastAPI app: the operator dashboard API and the voice call endpoints.

A call is a CallSession kept in memory. Each turn is speech-to-text, then the agent
(model plus tools), then text-to-speech; every stage is timed and returned.
"""

import base64
import hmac
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import config, fillers, llm, outcomes
from app.agent import AgentReply, greet, respond
from app.data import build_call_context, get_store
from app.llm import LLMError
from app.planner import build_call_plan, due_score, window_status
from app.recommender import build_recommendations
from app.session import CallSession
from app.voice import VoiceError, call_terms, choose_tts_language, synthesize, transcribe

logger = logging.getLogger(__name__)

sessions: dict[str, CallSession] = {}


@asynccontextmanager
async def lifespan(_: FastAPI):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # On a fresh host the outputs folder does not exist yet.
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    store = get_store()
    for issue in store.issues:
        logger.info("Data: %s", issue)
    fillers.warm_up()
    yield


app = FastAPI(title="Marico GT Voice Agent", lifespan=lifespan)


@app.middleware("http")
async def access_code(request: Request, call_next):
    """Asks for the demo access code on API calls when one is configured."""
    path = request.url.path
    if config.DEMO_ACCESS_CODE and path.startswith("/api/") and path != "/api/health":
        given = request.headers.get("X-Access-Code", "")
        if not hmac.compare_digest(given.encode(), config.DEMO_ACCESS_CODE.encode()):
            return JSONResponse(status_code=401, content={"detail": "Access code required"})
    return await call_next(request)


@app.exception_handler(VoiceError)
@app.exception_handler(LLMError)
async def service_error(_: Request, error: Exception) -> JSONResponse:
    # A failing speech or model service is shown to the operator; the call page stays usable.
    stage = "voice" if isinstance(error, VoiceError) else "llm"
    return JSONResponse(status_code=502, content={"error": str(error), "stage": stage})


class StartRequest(BaseModel):
    retailer_id: str


def _session(call_id: str) -> CallSession:
    session = sessions.get(call_id)
    if session is None:
        raise HTTPException(status_code=404, detail=f"No live call {call_id}")
    return session


def _speak(session: CallSession, reply: AgentReply, stt_language: str | None) -> tuple[dict, int]:
    # The reply's own script decides first: the voice must match what the text is written in.
    language = choose_tts_language(reply.language, stt_language, session.language)
    speech = synthesize(reply.text, language)
    payload = {
        "reply": reply.text,
        "reply_language": language,
        "audio_b64": base64.b64encode(speech.audio_bytes).decode("ascii"),
        "tools": reply.tools,
        "model": reply.model,
    }
    return payload, speech.ms


def _call_state(session: CallSession) -> dict:
    return {"cart": session.cart.summary(), "status": session.status(), "flags": session.flags}


def _llm_route() -> list[str]:
    try:
        return [f"{provider} {model}" for provider, model in llm.route()]
    except LLMError:
        return []


@app.get("/api/health")
def health() -> dict:
    return {
        "status": "ok",
        "sarvam_key": bool(config.SARVAM_API_KEY),
        "groq_key": bool(config.GROQ_API_KEY),
        "llm_model": config.LLM_MODEL,
        "llm_route": _llm_route(),
        "stt_model": config.STT_MODEL,
        "tts_model": config.TTS_MODEL,
        "access_code_required": bool(config.DEMO_ACCESS_CODE),
    }


@app.get("/api/retailers")
def retailers() -> list[dict]:
    return [
        {"retailer_id": r.retailer_id, "name": r.name, "city": r.city, "language": r.language,
         "do_not_call": r.do_not_call}
        for r in get_store().retailers.values()
    ]


@app.get("/api/retailers/{retailer_id}")
def retailer_detail(retailer_id: str) -> dict:
    store = get_store()
    retailer = store.get_retailer(retailer_id)
    if retailer is None:
        raise HTTPException(status_code=404, detail=f"Unknown retailer {retailer_id}")
    ctx = build_call_context(retailer.retailer_id, store)
    recs = build_recommendations(ctx, store)
    in_window, window_text, window = window_status(retailer, datetime.now())
    history = [
        {
            "sku_id": r.sku_id, "product": ctx.products[r.sku_id].label, "last_qty": r.last_qty,
            "avg_monthly_qty": r.avg_monthly_qty, "days_since": r.days_since_last_order,
            "stock": ctx.stock.get(r.sku_id, 0), "price": ctx.products[r.sku_id].price,
        }
        for r in ctx.history
    ]
    return {
        "retailer": {
            "retailer_id": retailer.retailer_id, "name": retailer.name, "city": retailer.city,
            "state": retailer.state, "language": retailer.language, "outlet_type": retailer.outlet_type,
            "segment": retailer.segment, "distributor_id": retailer.distributor_id,
            "purchase_frequency_days": retailer.purchase_frequency_days,
            "typical_order_value": retailer.typical_order_value, "calling_window": window,
            "window_status": window_text, "in_window": in_window,
            "cross_sell_opportunity": retailer.cross_sell_opportunity, "do_not_call": retailer.do_not_call,
            "due_score": round(due_score(retailer, store), 2),
        },
        "history": history,
        "recommendations": recs.as_dict(),
        "outcomes": {kind: outcomes.list_outcomes(kind, retailer.retailer_id) for kind in outcomes.KINDS},
    }


@app.get("/api/call-plan")
def call_plan() -> dict:
    return build_call_plan().as_dict()


# Calls that ended without a usable result: a person picks these up.
FAILED_OUTCOMES = {"wrong_person", "escalated", "complaint"}


@app.get("/api/outcomes")
def all_outcomes() -> dict:
    data = outcomes.all_outcomes()
    review_keys = ("call_id", "retailer_id", "retailer_name", "started_at", "outcome", "review_reason")
    review = [{key: call.get(key) for key in review_keys} for call in data["calls"] if call.get("review_needed")]
    failed = [
        {key: call.get(key) for key in review_keys}
        for call in data["calls"]
        if call.get("review_needed") or call.get("outcome") in FAILED_OUTCOMES
    ]
    calls = [
        {key: call.get(key) for key in ("call_id", "retailer_id", "retailer_name", "started_at", "outcome", "order_id")}
        for call in data["calls"]
    ]
    return {"summary": outcomes.summary(), **{k: v for k, v in data.items() if k != "calls"}, "calls": calls, "review": review, "failed": failed}


@app.get("/api/calls/{call_id}")
def call_detail(call_id: str) -> dict:
    if call_id in sessions:
        return sessions[call_id].call_record()
    record = outcomes.load("calls", call_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Unknown call {call_id}")
    return record


@app.get("/api/fillers/{language}")
def filler_clips(language: str) -> dict:
    return {"language": language, **fillers.clips(language)}


@app.post("/api/calls")
def start_call(request: StartRequest) -> dict:
    """Builds the call context first, then speaks the greeting in the preferred language."""
    started = time.perf_counter()
    store = get_store()
    retailer = store.get_retailer(request.retailer_id)
    if retailer is None:
        raise HTTPException(status_code=404, detail=f"Unknown retailer {request.retailer_id}")
    if retailer.do_not_call or outcomes.list_outcomes("do_not_call", retailer.retailer_id):
        raise HTTPException(status_code=403, detail=f"{retailer.name} is on the do-not-call list")

    session = CallSession(retailer.retailer_id, store)
    sessions[session.call_id] = session
    context_ms = round((time.perf_counter() - started) * 1000)
    reply = greet(session)
    payload, tts_ms = _speak(session, reply, None)
    timings = {"context_ms": context_ms, "stt_ms": 0, "llm_ms": reply.llm_ms, "tts_ms": tts_ms,
               "total_ms": round((time.perf_counter() - started) * 1000)}
    return {"call_id": session.call_id, "retailer_id": retailer.retailer_id, "retailer_name": retailer.name,
            **payload, **_call_state(session), "timings": timings}


@app.post("/api/calls/{call_id}/turn")
def call_turn(call_id: str, audio: UploadFile = File(...), duration_ms: int | None = Form(None)) -> dict:
    """Runs one retailer turn: STT, agent with tools, TTS."""
    started = time.perf_counter()
    session = _session(call_id)
    if session.saved:
        raise HTTPException(status_code=409, detail="The call has ended")
    transcript = transcribe(
        audio.file.read(), audio.filename or "turn.webm", duration_s=duration_ms / 1000 if duration_ms else None,
        keyterms=call_terms(session.product_names()),
    )
    if not transcript.text and (duration_ms or 0) < config.NOISE_CLIP_MS:
        # A short clip with no words is background noise, not the retailer: keep listening.
        return {"ignored": True, "transcript": "", **_call_state(session),
                "timings": {"stt_ms": transcript.ms, "total_ms": round((time.perf_counter() - started) * 1000)}}
    reply = respond(session, transcript.text, transcript.language_code or None)
    payload, tts_ms = _speak(session, reply, transcript.language_code)
    if session.ended:
        session.finish()

    timings = {"stt_ms": transcript.ms, "llm_ms": reply.llm_ms, "tts_ms": tts_ms,
               "total_ms": round((time.perf_counter() - started) * 1000)}
    logger.info("Turn %s %s tools=%s", call_id, timings, reply.tools)
    return {
        "transcript": transcript.text,
        "stt_language": transcript.language_code,
        **payload,
        **_call_state(session),
        "timings": timings,
    }


@app.post("/api/calls/{call_id}/end")
def end_call(call_id: str) -> dict:
    """Saves the transcript and outcome; returns them with the order record if one was made."""
    session = _session(call_id)
    record = session.finish()
    order = outcomes.load("orders", session.order_id) if session.order_id else None
    return {"call": record, "order": order, **_call_state(session)}


app.mount("/", StaticFiles(directory=config.BASE_DIR / "web", html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=config.PORT)
