"""Zola rings your phone (Twilio), speaks in its own voice, and you can talk back.

Flow: place_call() -> Twilio calls the user -> Twilio asks /twilio/voice what to say ->
Zola speaks and listens (<Gather input="speech">) -> /twilio/heard runs the agent in the
background -> /twilio/answer polls until the reply is ready, speaks it, listens again.
Only outbound calls exist, so nobody can ring in and pretend to be the user.
"""
import base64
import hashlib
import hmac
import re
import threading
import time
import uuid
from datetime import datetime
from xml.sax.saxutils import escape, quoteattr

import requests

import zola_config as cfg
from zola_storage import add_notification, get_user, main_chat_id, store, touch_chat, user_settings

E164 = re.compile(r"^\+[1-9]\d{7,14}$")
GOODBYE = re.compile(r"\b(bye|goodbye|good bye|that'?s all|nothing( else)?|no thanks?|i'?m good|hang up|end (the )?call)\b", re.I)
AUDIO_CACHE: dict[str, tuple[bytes, float]] = {}
JOBS: dict[str, dict] = {}
MAX_TURNS = 10
ANSWER_WAIT_SECONDS = 45


def configured() -> bool:
    return bool(cfg.TWILIO_ACCOUNT_SID and cfg.TWILIO_AUTH_TOKEN and cfg.TWILIO_FROM_NUMBER and cfg.PUBLIC_BASE_URL)


def valid_phone(number: str) -> bool:
    return bool(E164.match(number or ""))


# ---------------------------------------------------------------- rules
def in_quiet_hours(email: str, now: datetime | None = None) -> bool:
    s = user_settings(email)
    start, end = s.get("quiet_start") or "", s.get("quiet_end") or ""
    if not start or not end or start == end:
        return False
    now = (now or datetime.now(cfg.tz(get_user(email).get("timezone")))).strftime("%H:%M")
    return start <= now < end if start < end else (now >= start or now < end)


def _calls_last_day(email: str) -> int:
    cutoff = time.time() - 86400
    return len([t for t in store.get(f"calls:{email}", []) or [] if t > cutoff])


# ---------------------------------------------------------------- placing calls
def place_call(email: str, message: str, reason: str = "", respect_quiet: bool = True) -> str:
    """Ring the user's phone and say `message`. Returns a short status sentence.
    Without Twilio, Zola "calls" through the app instead (free): see app_call."""
    if not configured():
        return app_call(email, message, reason, respect_quiet)
    phone = user_settings(email).get("phone", "")
    if not valid_phone(phone):
        return "There's no phone number saved. Add one in Settings, under Calls."
    if respect_quiet and in_quiet_hours(email):
        return "Didn't call because it's within quiet hours."
    asked = not respect_quiet  # calls the user asked for are never dropped: they fall back to an app call
    if _calls_last_day(email) >= cfg.MAX_CALLS_PER_DAY:
        if asked:
            return app_call(email, message, reason, respect_quiet)
        return f"Didn't call: the limit of {cfg.MAX_CALLS_PER_DAY} calls a day was reached."

    call_id = "k" + uuid.uuid4().hex[:20]
    chat_id = main_chat_id(email)  # the call carries on the main chat
    store.set(f"call:{call_id}", {"email": email, "message": message, "reason": reason, "chat_id": chat_id,
                                  "created_at": time.time(), "turns": 0})
    try:
        r = requests.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{cfg.TWILIO_ACCOUNT_SID}/Calls.json",
            auth=(cfg.TWILIO_ACCOUNT_SID, cfg.TWILIO_AUTH_TOKEN),
            data={"To": phone, "From": cfg.TWILIO_FROM_NUMBER, "Url": f"{cfg.PUBLIC_BASE_URL}/twilio/voice?call={call_id}",
                  "Method": "POST", "Timeout": "30"},
            timeout=20,
        )
    except Exception as e:
        if asked:
            return f"Couldn't reach Twilio ({e}), so: " + app_call(email, message, reason, respect_quiet)
        return f"Couldn't reach Twilio: {e}"
    if r.status_code >= 300:
        try:
            detail = r.json().get("message", r.text)
        except Exception:
            detail = r.text
        if asked:
            return f"The phone call didn't go through ({str(detail)[:120]}), so: " + app_call(email, message, reason, respect_quiet)
        return f"The call didn't go through: {str(detail)[:200]}"

    store.update(f"calls:{email}", [], lambda ts: (ts.append(time.time()), ts.__setitem__(slice(None, -50), [])))
    touch_chat(email, chat_id, "Zola")
    _seed_thread(email, chat_id, message, reason)
    return "Calling now."


# ---------------------------------------------------------------- calls through the app (free)
def app_call(email: str, message: str, reason: str = "", respect_quiet: bool = True) -> str:
    """Ring through Zola itself instead of a phone line: a notification says Zola is calling; tapping it
    opens Zola, which speaks the message in live voice and listens, like a phone call. Costs nothing."""
    if respect_quiet and in_quiet_hours(email):
        return "Didn't call because it's within quiet hours."
    # App calls are free: the daily limit only holds back automatic ones (e.g. urgent-email calls), never calls she asked for
    if respect_quiet and _calls_last_day(email) >= cfg.MAX_CALLS_PER_DAY:
        return f"Didn't call: the limit of {cfg.MAX_CALLS_PER_DAY} automatic calls a day was reached."
    call_id = "a" + uuid.uuid4().hex[:20]
    chat_id = main_chat_id(email)
    store.set(f"appcall:{call_id}", {"email": email, "message": message, "reason": reason, "chat_id": chat_id,
                                     "created_at": time.time(), "answered": False})
    store.set(f"lastappcall:{email}", call_id)
    store.update(f"calls:{email}", [], lambda ts: (ts.append(time.time()), ts.__setitem__(slice(None, -50), [])))
    touch_chat(email, chat_id, "Zola")
    _seed_thread(email, chat_id, message, reason)
    phones_only = user_settings(email).get("call_ring_on", "phone") != "all"
    in_app = 0  # the Zola Android app: a real incoming-call screen with the phone's ringtone
    try:
        import zola_fcm

        in_app = zola_fcm.send(email, {"type": "call", "call": call_id, "reason": reason or "Call"}, ttl=60)
    except Exception as e:
        print(f"[Calls] app call (Android app) failed for {email}: {e}")
    rang = in_app
    try:
        import zola_push

        rang += zola_push.send(email, "📞 Zola is calling", f"{reason or 'Call'}: tap to answer", url=f"/?call={call_id}",
                               tag=f"call-{call_id}", ring=True, only_mobile=phones_only, skip_mobile=bool(in_app))
    except Exception as e:
        print(f"[Calls] app call push failed for {email}: {e}")
    add_notification(email, "Zola called", f"{reason or 'Call'}: {message[:160]}", "call", f"/?call={call_id}")
    print(f"[Calls] {email}: app call {call_id} ({reason or 'Call'}): Android app {in_app}, browser {rang - in_app}")
    if in_app:
        threading.Thread(target=_check_app_rang, args=(email, call_id, reason, phones_only), daemon=True).start()
    if phones_only and not rang:
        return ("Calling through the Zola app, but no phone could ring: install the Zola Android app (or open Zola on "
                "your phone and turn on notifications in Settings > Alerts) so calls can reach it.")
    return "Calling through the Zola app" + (" on your phone." if phones_only else ".")


def app_call_info(email: str, call_id: str) -> dict | None:
    c = store.get(f"appcall:{call_id}")
    if not c or c.get("email") != email or time.time() - c["created_at"] > 6 * 3600:
        return None
    return {"chat_id": c["chat_id"], "message": c["message"], "reason": c.get("reason", ""), "answered": c.get("answered", False)}


APP_RING_WAIT = 25  # seconds to hear back from the Android app before ringing another way


def rang_in_app(call_id: str):
    if store.get(f"appcall:{call_id}"):
        store.update(f"appcall:{call_id}", {}, lambda c: c.update(rang_at=time.time()))


def _check_app_rang(email: str, call_id: str, reason: str, phones_only: bool):
    """If the Android app didn't say the call is ringing (phone asleep, or the phone stopped Zola running in the
    background), ring the phone's browser instead and tell her why, so a call she asked for is never silent."""
    time.sleep(APP_RING_WAIT)
    try:
        info = store.get(f"appcall:{call_id}", {}) or {}
        if info.get("rang_at") or info.get("answered"):
            print(f"[Calls] {email}: call {call_id} rang in the Android app")
            return
        print(f"[Calls] {email}: the Android app didn't ring for call {call_id}; ringing the phone's browser instead")
        import zola_push

        backup = zola_push.send(email, "📞 Zola is calling", f"{reason or 'Call'}: tap to answer", url=f"/?call={call_id}",
                                tag=f"call-{call_id}", ring=True, only_mobile=phones_only)
        add_notification(email, "Zola's call didn't ring in the app",
                         "Your phone didn't let the Zola app ring" + (", so it rang through Chrome instead" if backup else "") +
                         ". To fix it: Settings > Apps > Zola > Battery > No restrictions (Unrestricted), and turn on "
                         "Auto-start for Zola if your phone has it.", "call", f"/?call={call_id}")
    except Exception as e:
        print(f"[Calls] Couldn't check the app call {call_id}: {e}")


def answered(email: str, call_id: str):
    store.update(f"appcall:{call_id}", {}, lambda c: c.update(answered=True) if c.get("email") == email else None)
    try:  # answered somewhere: stop it ringing on her other phones
        import zola_fcm

        if zola_fcm.tokens(email):
            zola_fcm.send(email, {"type": "call_end", "call": call_id}, ttl=60)
    except Exception as e:
        print(f"[Calls] Couldn't stop the ringing elsewhere: {e}")


def _seed_thread(email, chat_id, message, reason=""):
    """Put what Zola said on the call into the chat, so follow-up questions have context."""
    try:
        import zola_agent as za

        za._note_in_thread(email, chat_id, f"📞 Called you{f' ({reason})' if reason else ''}: {message}")
    except Exception as e:
        print(f"[Calls] Couldn't save call context: {e}")


# ---------------------------------------------------------------- Twilio webhooks
def valid_signature(url: str, params: dict, signature: str) -> bool:
    if not cfg.TWILIO_AUTH_TOKEN or not signature:
        return False
    data = url + "".join(k + params[k] for k in sorted(params))
    digest = base64.b64encode(hmac.new(cfg.TWILIO_AUTH_TOKEN.encode(), data.encode(), hashlib.sha1).digest()).decode()
    return hmac.compare_digest(digest, signature)


def _twiml(*parts: str) -> str:
    return '<?xml version="1.0" encoding="UTF-8"?><Response>' + "".join(parts) + "</Response>"


def audio(audio_id: str) -> bytes | None:
    item = AUDIO_CACHE.get(audio_id)
    if not item or item[1] < time.time():
        return None
    return item[0]


def _speak(email: str, text: str) -> str:
    """Zola's own voice (same as in the app); Twilio's built-in voice if that fails."""
    for k in [k for k, v in AUDIO_CACHE.items() if v[1] < time.time()]:
        AUDIO_CACHE.pop(k, None)
    try:
        import zola_voice

        s = user_settings(email)
        mp3 = zola_voice.synthesize(text, s.get("voice", ""), s.get("voice_rate", 0))
        aid = uuid.uuid4().hex
        AUDIO_CACHE[aid] = (mp3, time.time() + 900)
        return f"<Play>{cfg.PUBLIC_BASE_URL}/twilio/audio/{aid}.mp3</Play>"
    except Exception as e:
        print(f"[Calls] Voice synthesis failed, using Twilio voice: {e}")
        return f"<Say voice={quoteattr(cfg.TWILIO_SAY_VOICE)}>{escape(text)}</Say>"


def _gather(call_id: str, inner: str) -> str:
    return (
        f'<Gather input="speech" action="{cfg.PUBLIC_BASE_URL}/twilio/heard?call={call_id}" method="POST" '
        f'speechTimeout="auto" timeout="6" language="{cfg.TWILIO_SPEECH_LANGUAGE}" actionOnEmptyResult="true">{inner}</Gather>'
    )


def _goodbye(email: str, text: str = "Okay. Talk soon!") -> str:
    return _twiml(_speak(email, text), "<Hangup/>")


def voice_start(call_id: str) -> str:
    sess = store.get(f"call:{call_id}")
    if not sess:
        return _twiml("<Hangup/>")
    email = sess["email"]
    name = (get_user(email).get("name") or "there").split(" ")[0]
    opening = f"Hi {name}, it's Zola. {sess['message']}"
    return _twiml(
        _speak(email, opening),
        _gather(call_id, _speak(email, "Anything you'd like me to do? Just say it, or hang up.")),
        _speak(email, "Okay. Talk soon!"),
        "<Hangup/>",
    )


def heard(call_id: str, speech: str) -> str:
    sess = store.get(f"call:{call_id}")
    if not sess:
        return _twiml("<Hangup/>")
    email = sess["email"]
    speech = (speech or "").strip()
    if not speech or GOODBYE.search(speech) and len(speech.split()) <= 5:
        return _goodbye(email)
    if sess.get("turns", 0) >= MAX_TURNS:
        return _goodbye(email, "Let's continue in the app. Talk soon!")
    store.update(f"call:{call_id}", {}, lambda s: s.__setitem__("turns", s.get("turns", 0) + 1))

    job_id = uuid.uuid4().hex
    JOBS[job_id] = {"done": False, "reply": "", "started": time.time(), "notify": False}

    def work():
        job = JOBS[job_id]
        try:
            import zola_agent as za

            touch_chat(email, sess["chat_id"], "Zola")
            job["reply"] = za.run_chat(email, sess["chat_id"], speech, None, channel="phone")["response"]
        except Exception as e:
            print(f"[Calls] Agent failed during call: {e!r}")
            job["reply"] = "Sorry, I ran into a problem doing that. Please try again in the app."
        job["done"] = True
        if job["notify"]:
            add_notification(email, "From your call", job["reply"][:300], "call", f"/?chat={sess['chat_id']}")

    threading.Thread(target=work, daemon=True).start()
    return _twiml(_speak(email, "One moment."), f'<Redirect method="POST">{cfg.PUBLIC_BASE_URL}/twilio/answer?call={call_id}&amp;job={job_id}</Redirect>')


def answer(call_id: str, job_id: str) -> str:
    sess = store.get(f"call:{call_id}")
    job = JOBS.get(job_id)
    if not sess or not job:
        return _twiml("<Hangup/>")
    email = sess["email"]
    if not job["done"]:
        if time.time() - job["started"] < ANSWER_WAIT_SECONDS:
            return _twiml('<Pause length="2"/>', f'<Redirect method="POST">{cfg.PUBLIC_BASE_URL}/twilio/answer?call={call_id}&amp;job={job_id}</Redirect>')
        job["notify"] = True
        return _goodbye(email, "This is taking longer than expected. I'll send the answer to your Zola app. Talk soon!")
    reply = JOBS.pop(job_id)["reply"]
    return _twiml(
        _gather(call_id, _speak(email, reply)),
        _speak(email, "Okay. Talk soon!"),
        "<Hangup/>",
    )
