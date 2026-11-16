"""WhatsApp alerts through Meta's WhatsApp Cloud API.

Meta only lets a business start a conversation with an approved *template*. Create a Utility
template (for example named "zola_alert") whose body has two variables, e.g. "{{1}}: {{2}}",
and set WHATSAPP_TEMPLATE to its name. Without a template, plain text messages are sent, which
only arrive if the user has messaged the Zola number in the last 24 hours.
"""
import re

import requests

import zola_config as cfg
from zola_storage import user_settings


def configured() -> bool:
    return bool(cfg.WHATSAPP_TOKEN and cfg.WHATSAPP_PHONE_NUMBER_ID)


def _param(text: str, limit: int) -> str:
    # Template parameters can't contain new lines, tabs or runs of spaces
    return re.sub(r"\s{2,}", " ", re.sub(r"[\r\n\t]+", " · ", text or "")).strip()[:limit]


def send(email: str, title: str, body: str) -> str:
    if not configured():
        return "WhatsApp isn't set up on the server yet."
    phone = (user_settings(email).get("phone") or "").lstrip("+")
    if not phone.isdigit():
        return "There's no phone number saved. Add one in Settings, under Calls."
    if cfg.WHATSAPP_TEMPLATE:
        payload = {
            "messaging_product": "whatsapp", "to": phone, "type": "template",
            "template": {
                "name": cfg.WHATSAPP_TEMPLATE, "language": {"code": cfg.WHATSAPP_TEMPLATE_LANG},
                "components": [{"type": "body", "parameters": [
                    {"type": "text", "text": _param(title, 60)}, {"type": "text", "text": _param(body, 900)},
                ]}],
            },
        }
    else:
        payload = {"messaging_product": "whatsapp", "to": phone, "type": "text",
                   "text": {"body": f"*{title}*\n{body}"[:4000], "preview_url": False}}
    try:
        r = requests.post(
            f"https://graph.facebook.com/{cfg.WHATSAPP_API_VERSION}/{cfg.WHATSAPP_PHONE_NUMBER_ID}/messages",
            headers={"Authorization": f"Bearer {cfg.WHATSAPP_TOKEN}", "Content-Type": "application/json"},
            json=payload, timeout=15,
        )
    except Exception as e:
        return f"Couldn't reach WhatsApp: {e}"
    if r.status_code >= 300:
        try:
            detail = r.json().get("error", {}).get("message", r.text)
        except Exception:
            detail = r.text
        print(f"[WhatsApp] {email}: {detail}")
        return f"WhatsApp didn't accept the message: {str(detail)[:200]}"
    return "Sent on WhatsApp."
