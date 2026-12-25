"""Speech model stub for Android APK (uses cloud word-level STT instead of local 480 MB models)."""
DEFAULT = "auto"
MODELS = {
    "auto": ("Auto-detect (English / Hindi / Hinglish)", "", (), 0, "Groq Whisper / Gemini Audio"),
    "en": ("English (Cloud STT)", "", (), 0, "Groq Whisper / Gemini Audio"),
    "hi": ("Hindi / Hinglish (Cloud STT)", "", (), 0, "Groq Whisper / Gemini Audio"),
}
state = {k: {"percent": 100, "error": None} for k in MODELS}


def known(lang: str) -> bool:
    return lang in MODELS


def label(lang: str) -> str:
    return MODELS.get(lang, MODELS[DEFAULT])[0]


def ensure(lang=DEFAULT):
    return None


def ready(lang=DEFAULT) -> bool:
    return True


def status(lang=DEFAULT) -> str:
    return "ready"


def start(lang=DEFAULT):
    return None


def remove(lang=DEFAULT):
    raise RuntimeError("Cloud speech-to-text is built in and cannot be removed.")
