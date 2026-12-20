"""Web Push: notifications on phones and computers even when Zola isn't open.

Keys (VAPID) are generated once and kept in the database, so there is nothing
to configure. Set VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY to use your own instead.
"""
import base64
import json
import re

import zola_config as cfg
from zola_storage import get_user, store, update_user, user_settings

MAX_DEVICES = 10


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def generate_vapid_keys() -> dict:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    private_raw = key.private_numbers().private_value.to_bytes(32, "big")
    public_raw = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"public": _b64url(public_raw), "private": _b64url(private_raw)}


def vapid_keys() -> dict:
    if cfg.VAPID_PUBLIC_KEY and cfg.VAPID_PRIVATE_KEY:
        return {"public": cfg.VAPID_PUBLIC_KEY, "private": cfg.VAPID_PRIVATE_KEY}

    def _ensure(d):
        if not d.get("public"):
            d.update(generate_vapid_keys())
        return dict(d)

    return store.update("meta:vapid", {}, _ensure)


_MOBILE_UA = re.compile(r"Android|iPhone|iPad|iPod|Mobile|Mobi", re.I)


def device_kind(said: str = "", user_agent: str = "") -> str:
    """'mobile' or 'desktop': what the browser says about itself, else a guess from its user agent."""
    if said in ("mobile", "desktop"):
        return said
    return "mobile" if _MOBILE_UA.search(user_agent or "") else "desktop"


def subscribe(email: str, subscription: dict, device: str = "") -> int:
    endpoint = str(subscription.get("endpoint") or "")
    keys = subscription.get("keys") or {}
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise ValueError("Invalid push subscription.")
    sub = {"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]}, "device": device or "desktop"}

    def _add(u):
        subs = [s for s in u.get("web_push", []) if s.get("endpoint") != endpoint]
        u["web_push"] = (subs + [sub])[-MAX_DEVICES:]
        return len(u["web_push"])

    return update_user(email, _add)


def unsubscribe(email: str, endpoint: str):
    def _rm(u):
        u["web_push"] = [s for s in u.get("web_push", []) if s.get("endpoint") != endpoint]

    update_user(email, _rm)


def devices(email: str) -> dict:
    subs = (get_user(email) or {}).get("web_push") or []
    return {"mobile": sum(1 for s in subs if s.get("device") == "mobile"), "desktop": sum(1 for s in subs if s.get("device") != "mobile")}


def send(email: str, title: str, body: str, url: str = "/", tag: str = "", actions: list | None = None, act: dict | None = None,
         ring: bool = False, only_mobile: bool = False, skip_mobile: bool = False) -> int:
    """Push to every device the user turned notifications on for (or only their phones, or only her computers when
    her phone already got it through the Zola Android app). Returns how many got it."""
    subs = get_user(email).get("web_push") or []
    if only_mobile:
        subs = [x for x in subs if x.get("device") == "mobile"]
    if skip_mobile:
        subs = [x for x in subs if x.get("device") != "mobile"]
    if not subs:
        return 0
    try:
        from pywebpush import WebPushException, webpush
    except ImportError:
        print("[Push] pywebpush not installed - web push disabled.")
        return 0
    keys = vapid_keys()
    # "Only calls make a sound": everything else arrives silently, so the sound the user picked for Zola
    # on their phone (a ringtone) only plays for calls.
    silent = not ring and (user_settings(email).get("alert_sound") == "calls_only")
    payload = json.dumps({"title": title, "body": body, "url": url or "/", "tag": tag,
                          **({"actions": actions[:2], "act": act} if actions and act else {}), **({"ring": True} if ring else {}),
                          **({"silent": True} if silent else {}),
                          **({"ring_mode": user_settings(email).get("call_sound", "phone")} if ring else {})})
    delivered, dead = 0, []
    for sub in subs:
        try:
            webpush(
                subscription_info=sub,
                data=payload,
                vapid_private_key=keys["private"],
                vapid_claims={"sub": cfg.VAPID_SUBJECT},  # fresh dict each time: pywebpush adds to it
                ttl=6 * 3600,
                timeout=10,
            )
            delivered += 1
        except WebPushException as e:
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status in (404, 410):  # device unsubscribed or expired
                dead.append(sub["endpoint"])
            else:
                print(f"[Push] {email}: {e}")
        except Exception as e:
            print(f"[Push] {email}: {e}")
    for endpoint in dead:
        unsubscribe(email, endpoint)
    return delivered
