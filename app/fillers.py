"""Short sounds played while the agent is still working on a reply.

Two kinds per language: a quick acknowledgement ("हम्म", "अच्छा") for a normal pause, and
one longer "ek second dijiye" used only when a reply is slow, which is usually a product
lookup. They are synthesised once when the server starts, in a background thread, and
kept in memory.
"""

import base64
import logging
import threading

from app import config
from app.voice import VoiceError, synthesize

logger = logging.getLogger(__name__)

SHORT = {"hi-IN": ["हम्म।", "अच्छा।", "जी।"], "en-IN": ["Hmm.", "Okay.", "Right."]}
LONG = {
    "hi-IN": "एक second का समय दीजिए।",
    "en-IN": "Just a second, please.",
    "mr-IN": "एक सेकंद थांबा.",
    "gu-IN": "એક સેકન્ડ આપો.",
    "bn-IN": "এক সেকেন্ড দিন।",
    "ta-IN": "ஒரு நொடி கொடுங்கள்.",
    "te-IN": "ఒక్క సెకను ఇవ్వండి.",
    "kn-IN": "ಒಂದು ಸೆಕೆಂಡ್ ಕೊಡಿ.",
    "ml-IN": "ഒരു സെക്കൻഡ് തരൂ.",
    "od-IN": "ଗୋଟେ ସେକେଣ୍ଡ ଦିଅନ୍ତୁ।",
    "pa-IN": "ਇੱਕ ਸਕਿੰਟ ਦਿਓ।",
}

_clips: dict[str, dict[str, list[str]]] = {}


def _audio(text: str, language: str) -> str:
    return base64.b64encode(synthesize(text, language).audio_bytes).decode("ascii")


def _build() -> None:
    for language, long_line in LONG.items():
        try:
            # Languages without their own acknowledgements use "Hmm", which every voice says naturally.
            short = [_audio(line, language) for line in SHORT.get(language, ["Hmm."])]
            _clips[language] = {"short": short, "long": [_audio(long_line, language)]}
        except VoiceError as error:
            logger.warning("Filler clips for %s not made: %s", language, error)
    logger.info("Filler clips ready for %d languages", len(_clips))


def warm_up() -> None:
    """Starts building the clips without delaying server start-up."""
    if config.SARVAM_API_KEY:
        threading.Thread(target=_build, name="fillers", daemon=True).start()


def clips(language: str) -> dict[str, list[str]]:
    """Returns base64 WAV clips for the language as {"short": [...], "long": [...]}; empty until ready."""
    return _clips.get(language, {"short": [], "long": []})
