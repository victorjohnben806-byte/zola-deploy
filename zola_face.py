"""Live talking face for live voice, rendered by Simli (simli.com).

The browser never sees the Simli API key: it asks Zola for a one-session token, opens the face
with Simli's web client, and streams Zola's voice to it. Simli bills per minute the face is open,
so sessions close themselves after a few idle minutes.
"""
import os

import requests

import zola_config as cfg

TOKEN_URL = "https://api.simli.ai/compose/token"
DEFAULT_FACE = "14c60d62-6ebf-424d-b626-1f4f91c33b04"  # Simli's default Trinity-2 face


def configured() -> bool:
    return bool(os.getenv("SIMLI_API_KEY") or cfg.SIMLI_API_KEY)


def allowed(email: str) -> bool:
    """The key is one Simli account (and one bill), so only the owners get the face."""
    return configured() and (email or "").lower() in cfg.OWNER_EMAILS


def face_for(settings: dict) -> str:
    return (settings.get("face_id") or "").strip() or os.getenv("SIMLI_FACE_ID") or cfg.SIMLI_FACE_ID or DEFAULT_FACE


def session_token(face_id: str) -> str:
    """Raises ValueError with a message that's safe to show."""
    key = os.getenv("SIMLI_API_KEY") or cfg.SIMLI_API_KEY
    try:
        r = requests.post(TOKEN_URL, timeout=20, headers={"x-simli-api-key": key, "Content-Type": "application/json"}, json={
            "faceId": face_id,
            "handleSilence": True,  # Zola sends speech in bursts; Simli fills the gaps
            "maxSessionLength": cfg.SIMLI_MAX_MINUTES * 60,
            "maxIdleTime": cfg.SIMLI_IDLE_SECONDS,
        })
    except requests.RequestException as e:
        raise ValueError(f"Couldn't reach Simli ({type(e).__name__}).")
    if r.status_code in (401, 403):
        raise ValueError("Simli rejected the API key. Check SIMLI_API_KEY on Render.")
    if r.status_code == 402 or "credit" in r.text.lower() or "balance" in r.text.lower():
        raise ValueError("The Simli account is out of minutes or credit (app.simli.com > Billing).")
    if r.status_code >= 400:
        detail = r.text[:200]
        if "face" in detail.lower():
            raise ValueError(f"Simli doesn't know that face ID ({face_id}). Check it at app.simli.com.")
        raise ValueError(f"Simli said: {detail}")
    try:
        token = r.json().get("session_token")
    except ValueError:
        token = None
    if not token:
        raise ValueError("Simli didn't return a session.")
    return token


def check() -> tuple[bool, str]:
    """For /setup-check: is the key set (we don't open a session, since that's billed)."""
    if not configured():
        return True, "not set up (optional): add SIMLI_API_KEY for a talking face in live voice"
    face = os.getenv("SIMLI_FACE_ID") or cfg.SIMLI_FACE_ID or DEFAULT_FACE
    return True, f"key set; default face {face}. Open live voice to test it"
