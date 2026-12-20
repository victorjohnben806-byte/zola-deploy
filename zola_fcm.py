"""Firebase Cloud Messaging for the Zola Android app.

The app gets calls that ring like real phone calls (full-screen call screen, the phone's ringtone on repeat) and
ordinary alerts. Two settings on Render turn it on:
  FIREBASE_SERVICE_ACCOUNT_JSON  - the Firebase service account key (lets Zola send pushes)
  FIREBASE_ANDROID_CONFIG        - the google-services.json Firebase gives for the Android app (lets the app receive them)
"""
import json
import threading

import zola_config as cfg
from zola_storage import get_user, update_user

APP_PACKAGE = "com.zola.assistant"
MAX_TOKENS = 5

_ready = None
_lock = threading.Lock()


def ready() -> bool:
    """True when Zola can send Firebase pushes."""
    global _ready
    if _ready is None:
        with _lock:
            if _ready is None:
                ok = False
                try:
                    sa = cfg.load_json_secret("FIREBASE_SERVICE_ACCOUNT_JSON", "firebase_service_account.json")
                    if sa:
                        import firebase_admin
                        from firebase_admin import credentials

                        if not firebase_admin._apps:
                            firebase_admin.initialize_app(credentials.Certificate(sa))
                        ok = True
                except Exception as e:
                    print(f"[Push] Firebase disabled: {e}")
                _ready = ok
    return _ready


def client_config() -> dict | None:
    """What the Android app needs to start Firebase (all public values), from google-services.json."""
    try:
        raw = cfg.load_json_secret("FIREBASE_ANDROID_CONFIG", "google-services.json")
    except Exception as e:
        print(f"[Push] FIREBASE_ANDROID_CONFIG isn't valid JSON: {e}")
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("app_id") and raw.get("api_key"):  # already in the short form
        return {k: str(raw.get(k) or "") for k in ("app_id", "api_key", "project_id", "sender_id")}
    info = raw.get("project_info") or {}
    clients = raw.get("client") or []
    pick = next((c for c in clients if ((c.get("client_info") or {}).get("android_client_info") or {}).get("package_name") == APP_PACKAGE),
                clients[0] if clients else None)
    if not pick:
        return None
    keys = pick.get("api_key") or [{}]
    conf = {
        "app_id": str((pick.get("client_info") or {}).get("mobilesdk_app_id") or ""),
        "api_key": str(keys[0].get("current_key") or ""),
        "project_id": str(info.get("project_id") or ""),
        "sender_id": str(info.get("project_number") or ""),
    }
    return conf if conf["app_id"] and conf["api_key"] and conf["project_id"] else None


def tokens(email: str) -> list[str]:
    return [t for t in ((get_user(email) or {}).get("fcm_tokens") or []) if isinstance(t, str) and t]


def has_app(email: str) -> bool:
    """She has the Android app installed and signed in, and Zola can reach it."""
    return bool(tokens(email)) and ready()


def add_token(email: str, token: str):
    def _add(u):
        kept = [t for t in u.get("fcm_tokens", []) if t != token]
        u["fcm_tokens"] = (kept + [token])[-MAX_TOKENS:]

    update_user(email, _add)


def remove_token(email: str, token: str):
    update_user(email, lambda u: u.update(fcm_tokens=[t for t in u.get("fcm_tokens", []) if t != token]))


def _gone(e: Exception) -> bool:
    """The app was uninstalled or the token replaced: stop sending to it."""
    name, text = type(e).__name__, str(e)
    return name in ("UnregisteredError", "SenderIdMismatchError") or "registration token is not a valid" in text \
        or "Requested entity was not found" in text


def send(email: str, data: dict, ttl: int = 6 * 3600) -> int:
    """Send a data push to every phone with the app. Returns how many Firebase accepted.
    Data-only and high priority, so the app decides how to show it (a ringing call, or an alert)."""
    toks = tokens(email)
    if not toks or not ready():
        return 0
    from firebase_admin import messaging

    payload = {k: (v if isinstance(v, str) else json.dumps(v)) for k, v in data.items() if v is not None and v != ""}
    sent = 0
    for token in toks:
        try:
            messaging.send(messaging.Message(data=payload, token=token, android=messaging.AndroidConfig(priority="high", ttl=ttl)))
            sent += 1
        except Exception as e:
            if _gone(e):
                remove_token(email, token)
            else:
                print(f"[Push] App push to {email} failed: {e}")
    return sent
