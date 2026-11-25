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


# Short phrases come up again and again ("Let me check your calendar."): keep their audio ready.
_CACHE: "OrderedDict[tuple, bytes]" = None  # type: ignore[assignment]
_CACHE_LOCK = None
CACHE_MAX_CHARS, CACHE_ITEMS = 80, 300


def _cache():
    global _CACHE, _CACHE_LOCK
    if _CACHE is None:
        import threading
        from collections import OrderedDict

        _CACHE, _CACHE_LOCK = OrderedDict(), threading.Lock()
    return _CACHE, _CACHE_LOCK


def _cached(key) -> bytes | None:
    cache, lock = _cache()
    with lock:
        audio = cache.get(key)
        if audio is not None:
            cache.move_to_end(key)
        return audio


def _remember(key, audio: bytes):
    if not audio or len(key[0]) > CACHE_MAX_CHARS:
        return
    cache, lock = _cache()
    with lock:
        cache[key] = bytes(audio)
        while len(cache) > CACHE_ITEMS:
            cache.popitem(last=False)


def _prepare(text: str, voice: str, rate) -> tuple[str, str, int]:
    text = speakable(text)
    if not text:
        raise ValueError("Nothing to say.")
    rate = max(-50, min(50, int(rate or 0)))
    voice = voice if valid_voice(voice) else cfg.TTS_DEFAULT_VOICE
    return text, voice, rate


def _edge_chunks(text: str, voice: str, rate: int):
    """Edge voice audio, chunk by chunk as it's made (runs the async client in a helper thread)."""
    import asyncio
    import queue
    import threading

    import edge_tts

    q: queue.Queue = queue.Queue()

    async def pump():
        comm = edge_tts.Communicate(text, voice, rate=f"{rate:+d}%")
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                q.put(chunk["data"])

    def run():
        try:
            asyncio.run(pump())
            q.put(None)
        except Exception as e:  # noqa: BLE001 - handed to the reader
            q.put(e)

    threading.Thread(target=run, daemon=True).start()
    while True:
        item = q.get(timeout=30)
        if item is None:
            return
        if isinstance(item, Exception):
            raise item
        yield item


def _elevenlabs_chunks(text: str, rate: int):
    speed = max(0.7, min(1.2, 1 + rate / 100))
    r = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{cfg.ELEVENLABS_VOICE_ID}/stream",
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": cfg.ELEVENLABS_API_KEY, "Content-Type": "application/json"},
        json={"text": text, "model_id": cfg.ELEVENLABS_MODEL, "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "speed": speed}},
        timeout=30, stream=True,
    )
    r.raise_for_status()
    for chunk in r.iter_content(chunk_size=4096):
        if chunk:
            yield chunk


def synthesize_stream(text: str, voice: str = "", rate: int = 0):
    """Like synthesize(), but yields MP3 bytes as soon as they're made, so playback can start sooner.
    Raises before the first chunk if no voice works."""
    text, voice, rate = _prepare(text, voice, rate)
    key = (text, voice, rate)
    hit = _cached(key)
    if hit:
        yield hit
        return
    sources = ([lambda: _elevenlabs_chunks(text, rate)] if voice == ELEVEN_ID else []) + \
              [lambda: _edge_chunks(text, voice if voice != ELEVEN_ID else cfg.TTS_DEFAULT_VOICE, rate)]
    last = None
    for make in sources:
        got = bytearray()
        try:
            for chunk in make():
                got += chunk
                yield chunk
            _remember(key, got)
            return
        except Exception as e:
            if got:  # already playing: stop here rather than start over in another voice
                print(f"[Voice] stream cut off: {e}")
                return
            print(f"[Voice] streaming voice failed, trying the next: {e}")
            last = e
    raise last or RuntimeError("No audio returned.")


def synthesize(text: str, voice: str = "", rate: int = 0) -> bytes:
    """Returns MP3 bytes. Raises on failure (the browser then uses its own voice)."""
    text, voice, rate = _prepare(text, voice, rate)
    key = (text, voice, rate)
    hit = _cached(key)
    if hit:
        return hit
    audio = None
    if voice == ELEVEN_ID:
        try:
            audio = _elevenlabs(text, rate)
        except Exception as e:
            print(f"[Voice] ElevenLabs failed, using free voice: {e}")
    if not audio:
        audio = asyncio.run(_edge(text, voice if voice != ELEVEN_ID else cfg.TTS_DEFAULT_VOICE, rate))
    if not audio:
        raise RuntimeError("No audio returned.")
    _remember(key, audio)
    return audio
