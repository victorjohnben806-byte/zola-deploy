"""Central configuration. Every secret comes from the environment (or a Render
secret file) - nothing sensitive lives in the code."""
import json
import os
import secrets
from zoneinfo import ZoneInfo

# Render sets RENDER=true on its machines. ZOLA_ENV=production forces it elsewhere.
IS_PRODUCTION = os.getenv("RENDER", "").lower() == "true" or os.getenv("ZOLA_ENV") == "production"

DEFAULT_TIMEZONE = os.getenv("ZOLA_DEFAULT_TIMEZONE", "Africa/Lagos")

def _list(value: str) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


# ---- AI model
# LLM_PROVIDER: "groq" (default) or "openai_compatible" (OpenAI, OpenRouter, Gemini's OpenAI endpoint, etc.)
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq").lower()
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "")          # only for openai_compatible
LLM_API_KEY = os.getenv("LLM_API_KEY", "")            # only for openai_compatible (Groq uses GROQ_API_KEY)
_GROQ = LLM_PROVIDER == "groq"
# Groq's production models (Nov 2026). Each model has its OWN rate limit, so the backup and the
# email screener use a different model from the main one and don't eat into its quota.
LLM_MODEL = os.getenv("LLM_MODEL") or os.getenv("GROQ_MODEL") or ("openai/gpt-oss-120b" if _GROQ else "")
LLM_FALLBACK_MODELS = _list(os.getenv("LLM_FALLBACK_MODELS", "openai/gpt-oss-20b" if _GROQ else ""))
LLM_TRIAGE_MODEL = os.getenv("LLM_TRIAGE_MODEL") or os.getenv("GROQ_TRIAGE_MODEL") or ("openai/gpt-oss-20b" if _GROQ else LLM_MODEL)
LLM_VISION_MODEL = os.getenv("LLM_VISION_MODEL") or os.getenv("GROQ_VISION_MODEL") or ("qwen/qwen3.8-27b" if _GROQ else LLM_MODEL)

# ---- Claude (Anthropic). With ANTHROPIC_API_KEY set, Claude does the chatting and reads photos.
# Groq (if GROQ_API_KEY is set) screens new email, which runs all day and is cheapest there,
# and stands in for Claude if Anthropic is busy or down.
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-haiku-5-5")
# How hard Claude thinks before answering: low | medium | high. Low is fastest, which suits voice.
CLAUDE_EFFORT = os.getenv("CLAUDE_EFFORT", "low")
USE_CLAUDE = bool(ANTHROPIC_API_KEY) and bool(CLAUDE_MODEL)
AGENT_MODEL = os.getenv("AGENT_MODEL", "")  # "" = same as the main model (set below when Claude is on)
if USE_CLAUDE:
    _groq_ok = _GROQ and bool(os.getenv("GROQ_API_KEY"))
    _groq_main = LLM_MODEL if not LLM_MODEL.startswith("claude") else "openai/gpt-oss-120b"
    LLM_MODEL = CLAUDE_MODEL
    LLM_FALLBACK_MODELS = _list(os.getenv("CLAUDE_FALLBACK_MODELS", _groq_main if _groq_ok else ""))
    LLM_TRIAGE_MODEL = (os.getenv("LLM_TRIAGE_MODEL") or os.getenv("GROQ_TRIAGE_MODEL") or "openai/gpt-oss-20b") if _groq_ok else CLAUDE_MODEL
    LLM_VISION_MODEL = os.getenv("CLAUDE_VISION_MODEL", CLAUDE_MODEL)
    # Specialist agents (career, leads, research, your own) do fewer, bigger jobs where quality
    # matters more than speed, so they get the stronger model. Set to claude-haiku-5-5 to save money.
    AGENT_MODEL = os.getenv("AGENT_MODEL", "claude-sonnet-5-5")
# Claude gets room to write a whole document in one go
LLM_MAX_TOKENS = int(os.getenv("LLM_MAX_TOKENS") or os.getenv("GROQ_MAX_TOKENS") or ("4096" if USE_CLAUDE else "2048"))
# Claude's own web search (Anthropic runs the searches: far better results than the free search).
# About $10 per 1,000 searches. Web search must be allowed for your organisation in the Claude Console.
# Set CLAUDE_WEB_SEARCH=0 to use the free search instead.
CLAUDE_WEB_SEARCH = USE_CLAUDE and os.getenv("CLAUDE_WEB_SEARCH", "1").strip().lower() not in ("0", "false", "off", "no")
WEB_SEARCH_MAX_USES = int(os.getenv("WEB_SEARCH_MAX_USES", "5"))  # per reply from Zola
AGENT_WEB_SEARCH_MAX_USES = int(os.getenv("AGENT_WEB_SEARCH_MAX_USES", "10"))  # per step of a specialist agent
LLM_REASONING_EFFORT = os.getenv("LLM_REASONING_EFFORT", "low")  # gpt-oss: low | medium | high
# How much past conversation is sent with each request (characters, ~4 per token)
HISTORY_CHAR_BUDGET = int(os.getenv("ZOLA_HISTORY_CHARS", "16000"))
# Backwards-compatible names
GROQ_MODEL, GROQ_TRIAGE_MODEL, GROQ_VISION_MODEL, GROQ_MAX_TOKENS = LLM_MODEL, LLM_TRIAGE_MODEL, LLM_VISION_MODEL, LLM_MAX_TOKENS

# ---- Phone calls (Twilio) and WhatsApp (Meta Cloud API) - optional
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM_NUMBER = os.getenv("TWILIO_FROM_NUMBER", "")
TWILIO_SPEECH_LANGUAGE = os.getenv("TWILIO_SPEECH_LANGUAGE", "en-NG")
TWILIO_SAY_VOICE = os.getenv("TWILIO_SAY_VOICE", "Polly.Joanna-Neural")  # used only if Zola's own voice fails
MAX_CALLS_PER_DAY = int(os.getenv("ZOLA_MAX_CALLS_PER_DAY", "6"))
WHATSAPP_TOKEN = os.getenv("WHATSAPP_TOKEN", "")
WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
WHATSAPP_TEMPLATE = os.getenv("WHATSAPP_TEMPLATE", "")          # approved template with 2 body variables
WHATSAPP_TEMPLATE_LANG = os.getenv("WHATSAPP_TEMPLATE_LANG", "en")
WHATSAPP_API_VERSION = os.getenv("WHATSAPP_API_VERSION", "v26.0")
# Who gets notified about early-access sign-ups, and which sites may send them
ADMIN_EMAILS = {e.strip().lower() for e in os.getenv("ZOLA_ADMIN_EMAILS", "").split(",") if e.strip()}
LANDING_ORIGINS = {o.strip().rstrip("/") for o in os.getenv("ZOLA_LANDING_ORIGINS", "").split(",") if o.strip()}
PUBLIC_BASE_URL = (os.getenv("ZOLA_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").rstrip("/")

# ---- Voice (text-to-speech)
# Free Microsoft neural voices via edge-tts are the default; set ELEVENLABS_API_KEY for premium.
TTS_DEFAULT_VOICE = os.getenv("ZOLA_TTS_VOICE", "en-US-AvaMultilingualNeural")
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "JBFqnCBsd6RMkjVDRZzb")
ELEVENLABS_MODEL = os.getenv("ELEVENLABS_MODEL", "eleven_flash_v2_5")

# Optional: Deepgram speech recognition for voice input (much more accurate than the browser's).
DEEPGRAM_API_KEY = os.getenv("DEEPGRAM_API_KEY", "")
DEEPGRAM_MODEL = os.getenv("DEEPGRAM_MODEL", "nova-3")
# Which speech recognition to use: auto = ElevenLabs Scribe if ELEVENLABS_API_KEY is set (best with accents),
# else Deepgram if DEEPGRAM_API_KEY is set, else the browser's own. Or force: elevenlabs / deepgram / browser.
STT_PROVIDER = os.getenv("STT_PROVIDER", "auto").strip().lower()
ELEVENLABS_STT_MODEL = os.getenv("ELEVENLABS_STT_MODEL", "scribe_v2_realtime")

# ---- Web push (VAPID). Leave empty and Zola generates and stores a key pair itself.
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT") or os.getenv("RENDER_EXTERNAL_URL") or "mailto:zola-admin@example.com"

EMAIL_ALERT_MODES = ("smart", "important", "all", "off")
DEFAULT_SETTINGS = {
    "email_alerts": "smart", "alert_criteria": "", "voice": TTS_DEFAULT_VOICE, "voice_rate": 0,
    "phone": "", "call_urgent": False, "whatsapp_alerts": False, "quiet_start": "22:00", "quiet_end": "07:00",
    "voice_words": "",
    "voice_interrupt": True,
    "call_ring_on": "phone",
    "alert_sound": "on",
    "call_sound": "phone",  # calls ring with the phone's own notification sound ("zola": Zola's ringtone while it's open)  # "calls_only": other alerts arrive silently, so the phone's sound (set to a ringtone) means a call  # calls through the app ring on: phone (mobile devices only) / all
    "nag_until_done": True,  # keep reminding about to-dos until the user says they're done
    "nag_minutes": 60,  # how often, for normal to-dos
    "nag_urgent_minutes": 30,  # how often, for urgent ones  # live voice: talk over Zola to interrupt her
    "turn_pause": "balanced",  # how long a pause ends your turn in live voice: fast / balanced / patient  # names and words voice input should listen out for, comma separated
    "listen_lang": "",  # speech recognition accent for voice input; "" = pick from the browser and timezone
    "learn_memory": True,  # learn lasting facts from chats (Settings > Memory)
    "live_look": "holo",  # live voice shows: holo (holographic face), orb, or video (realistic Simli face)
    "face_id": "",  # Simli face; "" = SIMLI_FACE_ID or Simli's default
}

# Accents offered for voice input (browser speech recognition)
LISTEN_LANGS = {"en-NG": "English (Nigeria)", "en-GB": "English (UK)", "en-US": "English (US)", "en-GH": "English (Ghana)", "en-KE": "English (Kenya)", "en-ZA": "English (South Africa)"}

DATABASE_URL = os.getenv("DATABASE_URL", "")

# Comma-separated. Empty = any Google account may sign in.
ALLOWED_EMAILS = {e.strip().lower() for e in os.getenv("ALLOWED_EMAILS", "").split(",") if e.strip()}
def _emails(name: str) -> set:
    return {e.strip().lower() for e in os.getenv(name, "").split(",") if e.strip()}


# Notion, Figma, Trello and Fireflies use ONE account-wide key each (set on Render), so only
# these people get those tools. If not set: the admins, or the only allowed sign-in when
# Zola is for one person.
OWNER_EMAILS = _emails("ZOLA_OWNER_EMAILS") or set(ADMIN_EMAILS) or (set(ALLOWED_EMAILS) if len(ALLOWED_EMAILS) == 1 else set())
FIREFLIES_OWNER_EMAILS = _emails("FIREFLIES_OWNER_EMAILS") or OWNER_EMAILS

ENGINE_ENABLED = os.getenv("ZOLA_DISABLE_ENGINE", "").lower() not in ("1", "true", "yes")
ENGINE_INTERVAL_SECONDS = int(os.getenv("ZOLA_ENGINE_INTERVAL", "30"))

MAX_UPLOAD_MB = int(os.getenv("ZOLA_MAX_UPLOAD_MB", "10"))

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://mail.google.com/",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive",  # also covers Docs, Sheets, Slides and Forms
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/contacts",
    "https://www.googleapis.com/auth/contacts.other.readonly",
    "https://www.googleapis.com/auth/youtube",
]
# Friendly names, used when a permission is missing and Google needs reconnecting.
SCOPE_NAMES = {
    "https://mail.google.com/": "Gmail",
    "https://www.googleapis.com/auth/calendar": "Calendar",
    "https://www.googleapis.com/auth/drive": "Drive, Docs, Sheets, Slides and Forms",
    "https://www.googleapis.com/auth/tasks": "Google Tasks",
    "https://www.googleapis.com/auth/contacts": "Contacts",
    "https://www.googleapis.com/auth/contacts.other.readonly": "people you've emailed",
    "https://www.googleapis.com/auth/youtube": "YouTube Music",
}

_SECRET_DIRS = ["/etc/secrets", os.path.dirname(os.path.abspath(__file__))]


def load_json_secret(env_name: str, filename: str):
    """Read a JSON secret from an env var (whole JSON as the value) or from a
    Render secret file (/etc/secrets/<filename>) or a local file next to the code."""
    raw = os.getenv(env_name)
    if raw:
        return json.loads(raw)
    for folder in _SECRET_DIRS:
        path = os.path.join(folder, filename)
        if os.path.exists(path):
            with open(path) as f:
                return json.load(f)
    return None


def flask_secret_key() -> str:
    key = os.getenv("FLASK_SECRET_KEY")
    if key:
        return key
    if IS_PRODUCTION:
        raise RuntimeError(
            "FLASK_SECRET_KEY is not set. Add it in Render > Environment "
            "(generate one with: python -c \"import secrets; print(secrets.token_hex(32))\")."
        )
    print("[Config] FLASK_SECRET_KEY not set - using a temporary key (local dev only).")
    return secrets.token_hex(32)


def tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TIMEZONE)
    except Exception:
        return ZoneInfo(DEFAULT_TIMEZONE)

# ---------------------------------------------------------------- other apps
NOTION_API_KEY = os.getenv("NOTION_API_KEY", "")
NOTION_PARENT_PAGE = os.getenv("NOTION_PARENT_PAGE", "")  # where new pages go if no page is named
FIGMA_TOKEN = os.getenv("FIGMA_TOKEN", "")
FIGMA_TEAM_ID = os.getenv("FIGMA_TEAM_ID", "")  # optional: lets Zola list your Figma projects and files
TRELLO_API_KEY = os.getenv("TRELLO_API_KEY", "")
TRELLO_TOKEN = os.getenv("TRELLO_TOKEN", "")
CANVA_CLIENT_ID = os.getenv("CANVA_CLIENT_ID", "")
CANVA_CLIENT_SECRET = os.getenv("CANVA_CLIENT_SECRET", "")
CANVA_SCOPES = "design:meta:read design:content:read design:content:write profile:read"

# ---------------------------------------------------------------- talking face (Simli)
SIMLI_API_KEY = os.getenv("SIMLI_API_KEY", "")
SIMLI_FACE_ID = os.getenv("SIMLI_FACE_ID", "")
SIMLI_MAX_MINUTES = int(os.getenv("SIMLI_MAX_MINUTES", "30"))  # longest single live-voice session with the face
SIMLI_IDLE_SECONDS = int(os.getenv("SIMLI_IDLE_SECONDS", "120"))  # face closes after this long with nothing said

# ---------------------------------------------------------------- expenses
MONEY_SCAN_MINUTES = int(os.getenv("MONEY_SCAN_MINUTES", "30"))  # how often new bank alert emails are logged
