"""Speech-to-text for voice input (optional, but much more accurate than the browser's own).

The browser streams microphone audio straight to the speech service, so the server never handles
audio. It only hands out short-lived single-use passes: the real API keys stay on the server.

Two services are supported:
  - ElevenLabs Scribe (realtime) - used first when ELEVENLABS_API_KEY is set; very good with accents.
  - Deepgram Nova-3 - when DEEPGRAM_API_KEY is set.
Both are given a list of words to listen out for (the user's name, people and companies they talk
about, apps, and any words they add in Settings > Voice), which fixes most misheard names.
Without either, Zola uses the browser's built-in speech recognition.
"""
import re

import requests

import zola_config as cfg

GRANT_URL = "https://api.deepgram.com/v1/auth/grant"
LISTEN_URL = "wss://api.deepgram.com/v1/listen"
ELEVEN_TOKEN_URL = "https://api.elevenlabs.io/v1/single-use-token/realtime_scribe"
ELEVEN_LISTEN_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"

# Nova-3 has these English variants; any other accent uses general English ("en").
_NOVA3_ENGLISH = {"en-US", "en-GB", "en-AU", "en-NZ", "en-IN", "en-CA"}
BASE_WORDS = ["Zola", "Gmail", "Google Drive", "Google Docs", "Google Calendar", "WhatsApp", "Canva", "Figma",
              "Notion", "Trello", "YouTube Music", "Google Meet", "Zoom", "LinkedIn"]
MAX_WORDS = 60
_STOP = {"The", "This", "That", "They", "Their", "There", "These", "Those", "When", "What", "Which", "Who", "With",
         "From", "Into", "About", "After", "Before", "Every", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
         "Saturday", "Sunday", "January", "February", "March", "April", "June", "July", "August", "September",
         "October", "November", "December", "She", "Her", "His", "Him", "And", "But", "For", "Has", "Have", "Was",
         "Is", "Are", "Prefers", "Likes", "Works", "Lives", "Uses", "Wants", "Needs", "Senior", "Junior", "Role"}


def deepgram_configured() -> bool:
    return bool(cfg.DEEPGRAM_API_KEY)


def eleven_configured() -> bool:
    return bool(cfg.ELEVENLABS_API_KEY)


def providers() -> list[str]:
    """Usable providers, best first, following STT_PROVIDER."""
    want = getattr(cfg, "STT_PROVIDER", "auto")
    have = [p for p, ok in (("elevenlabs", eleven_configured()), ("deepgram", deepgram_configured())) if ok]
    if want == "browser":
        return []
    if want in have:
        return [want] + [p for p in have if p != want]
    return have


def configured() -> bool:
    return bool(providers())


def language_for(listen_lang: str) -> str:
    return listen_lang if listen_lang in _NOVA3_ENGLISH else "en"


def vocabulary(email: str, user: dict, settings: dict) -> list[str]:
    """Words to listen out for: the user's own list first, then their name, then names from memory, then apps."""
    words: list[str] = []
    for w in re.split(r"[,\n;]+", settings.get("voice_words") or ""):
        words.append(w)
    name = (user or {}).get("name") or ""
    words += name.split()
    try:
        import zola_memory

        for f in zola_memory.facts(email):
            # capitalised words after the start of the sentence are usually names (people, companies, places)
            for m in re.finditer(r"(?<=[\s'(])([A-Z][A-Za-z0-9&.-]{2,}(?:\s[A-Z][A-Za-z0-9&.-]{2,})?)", f.get("text", "")):
                if m.group(1).split()[0] not in _STOP:
                    words.append(m.group(1))
    except Exception:
        pass
    words += BASE_WORDS
    out, seen = [], set()
    for w in words:
        w = re.sub(r"\s+", " ", w).strip(" .,'\"")[:40]
        if len(w) >= 2 and w.lower() not in seen:
            seen.add(w.lower())
            out.append(w)
    return out[:MAX_WORDS]


def grant_token() -> dict:
    """Deepgram: exchange the API key for a short-lived token the browser can use once."""
    r = requests.post(
        GRANT_URL,
        headers={"Authorization": f"Token {cfg.DEEPGRAM_API_KEY}", "Content-Type": "application/json"},
        json={"ttl_seconds": 30},
        timeout=8,
    )
    if r.status_code in (401, 403):
        raise PermissionError("Deepgram refused the API key. It needs Member (or higher) permissions.")
    r.raise_for_status()
    data = r.json()
    return {"token": data["access_token"], "expires_in": data.get("expires_in", 30)}


def eleven_token() -> str:
    """ElevenLabs: a single-use token for one realtime transcription session."""
    r = requests.post(ELEVEN_TOKEN_URL, headers={"xi-api-key": cfg.ELEVENLABS_API_KEY}, timeout=8)
    if r.status_code in (401, 403):
        raise PermissionError("ElevenLabs refused the key for speech-to-text. Give the API key the "
                              "'Speech to Text' permission in ElevenLabs, or set STT_PROVIDER=deepgram.")
    r.raise_for_status()
    return r.json()["token"]


def grant_for(provider: str, listen_lang: str, words: list[str]) -> dict:
    """Everything the browser needs to open one listening session with this provider."""
    if provider == "elevenlabs":
        return {"provider": "elevenlabs", "token": eleven_token(), "url": ELEVEN_LISTEN_URL,
                "model": cfg.ELEVENLABS_STT_MODEL, "language": "en", "keyterms": words}
    g = grant_token()
    return {"provider": "deepgram", "token": g["token"], "url": LISTEN_URL, "model": cfg.DEEPGRAM_MODEL,
            "language": language_for(listen_lang), "keyterms": words}
