"""Speech-to-text with Deepgram (optional).

The browser streams microphone audio straight to Deepgram, so the server never
handles audio. It only hands out short-lived passes: the real API key stays on
the server, and each pass is only good for opening a connection for ~30 seconds.
Without DEEPGRAM_API_KEY, Zola uses the browser's built-in speech recognition.
"""
import requests

import zola_config as cfg

GRANT_URL = "https://api.deepgram.com/v1/auth/grant"
LISTEN_URL = "wss://api.deepgram.com/v1/listen"

# Nova-3 has these English variants; any other accent uses general English ("en").
_NOVA3_ENGLISH = {"en-US", "en-GB", "en-AU", "en-NZ", "en-IN", "en-CA"}


def configured() -> bool:
    return bool(cfg.DEEPGRAM_API_KEY)


def language_for(listen_lang: str) -> str:
    return listen_lang if listen_lang in _NOVA3_ENGLISH else "en"


def grant_token() -> dict:
    """Exchange the API key for a short-lived token the browser can use once."""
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
