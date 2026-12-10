"""Short "let me check" clips played while the agent is still working on a reply.

They are synthesised once per language when the server starts, in a background thread,
and kept in memory. The call page plays one only if the real reply is slow, so the
retailer hears a natural pause instead of silence.
"""

import base64
import logging
import threading

from app import config
from app.voice import VoiceError, synthesize

logger = logging.getLogger(__name__)

FILLERS = {
    "hi-IN": ["एक मिनट दीजिए, देख के बताता हूँ।", "जी, एक second।"],
    "en-IN": ["One moment please, let me check.", "Sure, one second."],
    "mr-IN": ["एक मिनिट, बघून सांगतो."],
    "gu-IN": ["એક મિનિટ, જોઈને કહું છું."],
    "bn-IN": ["এক মিনিট, দেখে বলছি।"],
    "ta-IN": ["ஒரு நிமிடம், பார்த்து சொல்கிறேன்."],
    "te-IN": ["ఒక్క నిమిషం, చూసి చెప్తాను."],
    "kn-IN": ["ಒಂದು ನಿಮಿಷ, ನೋಡಿ ಹೇಳ್ತೀನಿ."],
    "ml-IN": ["ഒരു മിനിറ്റ്, നോക്കി പറയാം."],
    "od-IN": ["ଗୋଟେ ମିନିଟ୍, ଦେଖି କହୁଛି।"],
    "pa-IN": ["ਇੱਕ ਮਿੰਟ, ਦੇਖ ਕੇ ਦੱਸਦਾ ਹਾਂ।"],
}

_clips: dict[str, list[str]] = {}


def _build() -> None:
    for language, lines in FILLERS.items():
        try:
            _clips[language] = [base64.b64encode(synthesize(line, language).audio_bytes).decode("ascii") for line in lines]
        except VoiceError as error:
            logger.warning("Filler clips for %s not made: %s", language, error)
    logger.info("Filler clips ready for %d languages", len(_clips))


def warm_up() -> None:
    """Starts building the clips without delaying server start-up."""
    if config.SARVAM_API_KEY:
        threading.Thread(target=_build, name="fillers", daemon=True).start()


def clips(language: str) -> list[str]:
    """Returns base64 WAV clips for the language; empty until they are ready."""
    return _clips.get(language, [])
