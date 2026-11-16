"""Natural-sounding speech for Zola's replies.

Default: Microsoft's free neural voices through the edge-tts package (no key needed).
Optional: ElevenLabs, if ELEVENLABS_API_KEY is set (choose "Premium" in Settings).
If the server can't produce audio, the browser falls back to its built-in voice.
"""
import asyncio
import re

import requests

import zola_config as cfg

EDGE_VOICES = [
    ("en-US-AvaMultilingualNeural", "Ava · warm, American (female)"),
    ("en-US-AndrewMultilingualNeural", "Andrew · warm, American (male)"),
    ("en-NG-EzinneNeural", "Ezinne · Nigerian English (female)"),
    ("en-NG-AbeoNeural", "Abeo · Nigerian English (male)"),
    ("en-US-EmmaMultilingualNeural", "Emma · bright, American (female)"),
    ("en-GB-SoniaNeural", "Sonia · British (female)"),
    ("en-GB-RyanNeural", "Ryan · British (male)"),
]
ELEVEN_ID = "elevenlabs"
MAX_CHARS = 1200


def voices() -> list[dict]:
    out = []
    if cfg.ELEVENLABS_API_KEY:
        out.append({"id": ELEVEN_ID, "label": "Premium · ElevenLabs"})
    out += [{"id": vid, "label": label} for vid, label in EDGE_VOICES]
    return out


def valid_voice(voice: str) -> bool:
    return voice in {v["id"] for v in voices()}


def speakable(text: str) -> str:
    """Turn a markdown reply into something that sounds natural read aloud."""
    t = text or ""
    t = re.sub(r"```.*?```", " (code omitted) ", t, flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", t)                  # images
    t = re.sub(r"\[([^\]]+)\]\((?:[^)]+)\)", r"\1", t)          # [label](url) -> label
    t = re.sub(r"https?://\S+", "", t)                           # bare links
    t = re.sub(r"<[^>]+>", "", t)                                # html
    t = re.sub(r"^\s{0,3}#{1,6}\s*", "", t, flags=re.M)          # headings
    t = re.sub(r"^\s*[-*+•]\s+", "", t, flags=re.M)              # bullets
    t = re.sub(r"^\s*\d+[.)]\s+", "", t, flags=re.M)             # numbered lists
    t = re.sub(r"[*_`~|>]+", "", t)
    t = re.sub(r"\(\s*\)", "", t)
    # end list lines with a pause so items don't run together
    t = re.sub(r"([^\s.!?:;,])\n", r"\1.\n", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:MAX_CHARS]


async def _edge(text: str, voice: str, rate: int) -> bytes:
    import edge_tts

    comm = edge_tts.Communicate(text, voice, rate=f"{rate:+d}%")
    audio = bytearray()
    async for chunk in comm.stream():
        if chunk.get("type") == "audio":
            audio += chunk["data"]
    return bytes(audio)


def _elevenlabs(text: str, rate: int) -> bytes:
    speed = max(0.7, min(1.2, 1 + rate / 100))
    r = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{cfg.ELEVENLABS_VOICE_ID}",
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": cfg.ELEVENLABS_API_KEY, "Content-Type": "application/json"},
        json={"text": text, "model_id": cfg.ELEVENLABS_MODEL, "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "speed": speed}},
        timeout=30,
    )
    r.raise_for_status()
    return r.content


def synthesize(text: str, voice: str = "", rate: int = 0) -> bytes:
    """Returns MP3 bytes. Raises on failure (the browser then uses its own voice)."""
    text = speakable(text)
    if not text:
        raise ValueError("Nothing to say.")
    rate = max(-50, min(50, int(rate or 0)))
    voice = voice if valid_voice(voice) else cfg.TTS_DEFAULT_VOICE
    if voice == ELEVEN_ID:
        try:
            return _elevenlabs(text, rate)
        except Exception as e:
            print(f"[Voice] ElevenLabs failed, using free voice: {e}")
            voice = cfg.TTS_DEFAULT_VOICE
    audio = asyncio.run(_edge(text, voice, rate))
    if not audio:
        raise RuntimeError("No audio returned.")
    return audio
