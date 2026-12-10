"""Speech-to-text and text-to-speech through Sarvam (Saaras STT, Bulbul TTS).

This is the only module that knows about the speech provider, so switching or adding
a provider changes this file and nothing above it.
"""

import base64
import io
import logging
import time
import wave
from dataclasses import dataclass
from functools import lru_cache

from sarvamai import SarvamAI

from app import config
from app.data import get_store

logger = logging.getLogger(__name__)


class VoiceError(Exception):
    """Raised when the speech service cannot be reached or rejects a request."""


@dataclass(frozen=True)
class Transcript:
    text: str
    language_code: str
    language_probability: float | None
    ms: int


@dataclass(frozen=True)
class Speech:
    audio_bytes: bytes
    language_code: str
    ms: int


@lru_cache(maxsize=1)
def _client() -> SarvamAI:
    if not config.SARVAM_API_KEY:
        raise VoiceError("SARVAM_API_KEY is not set")
    return SarvamAI(api_subscription_key=config.SARVAM_API_KEY)


@lru_cache(maxsize=1)
def brand_terms() -> list[str]:
    """Brand and product names passed to STT as hints, so 'Saffola' is not heard as 'safe ola'."""
    products = get_store().products.values()
    terms = [p.brand for p in products] + [p.name for p in products] + ["Advansed"]
    return list(dict.fromkeys(terms))[: config.STT_MAX_KEYTERMS]


def call_terms(product_names: list[str]) -> list[str]:
    """Hints for one call: every brand, plus only the products this retailer buys or is offered.
    A hint pulls unclear audio towards itself, so a full catalogue list turned "Livon serum"
    into a product the retailer never mentioned."""
    brands = list(dict.fromkeys(p.brand for p in get_store().products.values()))
    terms = brands + list(product_names)
    if any("Advansed" in name for name in product_names):
        terms.append("Advansed")
    return list(dict.fromkeys(terms))[: config.STT_MAX_KEYTERMS]


def _is_meaningful(text: str) -> bool:
    # STT returns punctuation such as "।" or "." for silence or noise; that is not speech.
    return any(character.isalnum() for character in text)


def transcribe(
    audio_bytes: bytes,
    filename: str,
    language_hint: str | None = None,
    duration_s: float | None = None,
    keyterms: list[str] | None = None,
) -> Transcript:
    """Transcribes one retailer turn. Empty or noise-only audio returns empty text, never a guess.

    Without a language hint Saaras auto-detects the language, so a mid-call switch
    from Hindi to English is picked up.
    """
    if duration_s is not None and duration_s > config.STT_MAX_SECONDS:
        raise VoiceError(f"Audio is {duration_s:.0f} s long; one turn can be at most {config.STT_MAX_SECONDS} s")
    if not audio_bytes:
        return Transcript(text="", language_code="", language_probability=None, ms=0)

    options = {"model": config.STT_MODEL, "mode": config.STT_MODE, "keyterms": keyterms or brand_terms()}
    if language_hint:
        options["language_code"] = language_hint

    started = time.perf_counter()
    try:
        response = _client().speech_to_text.transcribe(file=(filename, audio_bytes), **options)
    except VoiceError:
        raise
    except Exception as error:
        # Any failure from the speech service becomes VoiceError so the turn fails cleanly.
        logger.warning("Speech-to-text failed: %s", error)
        raise VoiceError(f"Speech-to-text failed: {error}") from error
    ms = round((time.perf_counter() - started) * 1000)

    text = (response.transcript or "").strip()
    return Transcript(
        text=text if _is_meaningful(text) else "",
        language_code=response.language_code or "",
        language_probability=response.language_probability,
        ms=ms,
    )


def choose_tts_language(*candidates: str | None) -> str:
    """Returns the first candidate language Bulbul can speak, else the default.

    Assamese is not supported for TTS; when it is skipped the fallback is logged.
    """
    for code in candidates:
        if code in config.TTS_LANGUAGES:
            return code
        if code:
            logger.info("TTS does not support %s; trying the next language", code)
    return config.DEFAULT_TTS_LANGUAGE


def _join_wav(chunks: list[bytes]) -> bytes:
    """Joins WAV chunks into one file; Bulbul splits long text into several."""
    if len(chunks) == 1:
        return chunks[0]
    output = io.BytesIO()
    with wave.open(output, "wb") as joined:
        for index, chunk in enumerate(chunks):
            with wave.open(io.BytesIO(chunk), "rb") as part:
                if index == 0:
                    joined.setparams(part.getparams())
                joined.writeframes(part.readframes(part.getnframes()))
    return output.getvalue()


def synthesize(text: str, language_code: str) -> Speech:
    """Converts a reply to WAV audio in the given language."""
    started = time.perf_counter()
    try:
        response = _client().text_to_speech.convert(
            text=text,
            language_code=language_code,
            model=config.TTS_MODEL,
            speaker=config.TTS_SPEAKER,
            speech_sample_rate=config.TTS_SAMPLE_RATE,
        )
    except VoiceError:
        raise
    except Exception as error:
        logger.warning("Text-to-speech failed: %s", error)
        raise VoiceError(f"Text-to-speech failed: {error}") from error
    ms = round((time.perf_counter() - started) * 1000)

    audio = _join_wav([base64.b64decode(chunk) for chunk in response.audios])
    return Speech(audio_bytes=audio, language_code=language_code, ms=ms)
