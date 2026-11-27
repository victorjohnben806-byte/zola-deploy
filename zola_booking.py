"""Booking page: other people ask Zola for time on the owner's calendar.

Visitors open https://<zola>/book/<slug>, write what it's about and pick a free time.
Free times come from the owner's Google Calendar (free/busy only - visitors never see event
details) within the owner's booking hours. Each request becomes a card in the owner's
"Booking requests" chat: Confirm creates the event with a Meet link and emails the invite;
Cancel emails the visitor a polite "please pick another time". Unconfirmed requests expire
before their start time and the visitor is told. Optionally, bookings can go straight in.

The visitor's message is untrusted text: it's shown to the owner, never acted on.
"""
import hashlib
import re
import threading
import time
from datetime import date, datetime, timedelta

import zola_config as cfg
from zola_storage import get_user, store

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULTS = {
    "enabled": False, "slug": "", "title": "", "intro": "",
    "days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00", "end": "17:00",
    "lengths": [30, 60], "notice_hours": 12, "days_ahead": 14, "buffer": 0, "auto": False,
}
LENGTHS = (15, 30, 45, 60, 90)
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,38}[a-z0-9])$")
EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[A-Za-z]{2,}$")
RESERVED = {"api", "admin", "login", "static", "book", "zola", "setup", "help", "support"}
MAX_OPEN_REQUESTS = 25
STEP_MIN = 30
_FB_CACHE: dict = {}
_FB_LOCK = threading.Lock()


class BookingError(Exception):
    """Something to show the visitor or owner as-is."""


def settings(email: str) -> dict:
    return {**DEFAULTS, **(store.get(f"booking:{email}", {}) or {})}


def owner_for(slug: str) -> str | None:
    slug = (slug or "").lower()
    if not SLUG_RE.match(slug):
        return None
    email = store.get(f"bookslug:{slug}")
    return email if email and settings(email).get("enabled") and settings(email).get("slug") == slug else None


def first_name(email: str) -> str:
    u = get_user(email) or {}
    return ((u.get("name") or "").split(" ")[0] or email.split("@")[0]).strip().title()


def link(email: str) -> str:
    s = settings(email)
    return f"{cfg.PUBLIC_BASE_URL}/book/{s['slug']}" if s.get("slug") else ""


def chat_id(email: str) -> str:
    """Booking requests land in the main chat."""
    from zola_storage import main_chat_id

    return main_chat_id(email)


def _hm(text: str) -> tuple[int, int]:
    h, m = text.split(":")
    return int(h), int(m)


def _suggest_slug(email: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", first_name(email).lower()).strip("-") or "me"
    base = (base + "-zola") if len(base) < 2 or base in RESERVED else base
    slug, n = base[:30], 2
    while store.get(f"bookslug:{slug}") not in (None, email):
        slug, n = f"{base[:28]}-{n}", n + 1
    return slug


def update(email: str, **changes) -> dict:
    """Validate and save booking settings. Returns the saved settings."""
    s = settings(email)
    out = dict(s)
    if "slug" in changes and changes["slug"] is not None:
        slug = str(changes["slug"]).strip().lower()
        if not SLUG_RE.match(slug) or slug in RESERVED:
            raise BookingError("The link name can use 3-40 lowercase letters, numbers and dashes, like 'favour' or 'favour-design'.")
        taken = store.get(f"bookslug:{slug}")
        if taken and taken != email:
            raise BookingError(f"'{slug}' is already taken. Try another link name.")
        out["slug"] = slug
    for k in ("title", "intro"):
        if isinstance(changes.get(k), str):
            out[k] = re.sub(r"\s+", " ", changes[k]).strip()[:80 if k == "title" else 400]
    if changes.get("days") is not None:
        days = [d for d in DAYS if d in {str(x).lower()[:3] for x in changes["days"]}]
        if not days:
            raise BookingError("Pick at least one day people can book.")
        out["days"] = days
    for k in ("start", "end"):
        v = changes.get(k)
        if v is not None:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(v)):
                raise BookingError("Times look like 09:00 or 17:30.")
            out[k] = str(v)
    if _hm(out["start"]) >= _hm(out["end"]):
        raise BookingError("The end time must be after the start time.")
    if changes.get("lengths") is not None:
        lengths = sorted({int(x) for x in changes["lengths"] if int(x) in LENGTHS})
        if not lengths:
            raise BookingError(f"Meeting lengths can be {', '.join(map(str, LENGTHS))} minutes.")
        out["lengths"] = lengths
    for k, lo, hi in (("notice_hours", 0, 168), ("days_ahead", 1, 60), ("buffer", 0, 60)):
        if changes.get(k) is not None:
            out[k] = max(lo, min(hi, int(changes[k])))
    for k in ("enabled", "auto"):
        if isinstance(changes.get(k), bool):
            out[k] = changes[k]
    if out["enabled"] and not out["slug"]:
        out["slug"] = _suggest_slug(email)
    if out["slug"] != s.get("slug"):
        if s.get("slug") and store.get(f"bookslug:{s['slug']}") == email:
            store.delete(f"bookslug:{s['slug']}")
        store.set(f"bookslug:{out['slug']}", email)
    store.set(f"booking:{email}", {k: out[k] for k in DEFAULTS})
    return out


def describe(email: str) -> str:
    s = settings(email)
    if not s["enabled"]:
        return "Booking page is off." + (f" (Link when on: {link(email)})" if s["slug"] else "")
    days = ", ".join(d.title() for d in s["days"])
    return (f"Booking page is ON: {link(email)} - {days}, {s['start']}-{s['end']}, "
            f"{' or '.join(str(x) for x in s['lengths'])}-minute meetings, at least {s['notice_hours']}h notice, "
            f"up to {s['days_ahead']} days ahead. " + ("Bookings go straight into the calendar." if s["auto"] else "Each request waits for the owner's Confirm."))


# ---------------------------------------------------------------- free times
def _busy(services, email: str, t0: datetime, t1: datetime) -> list[tuple[datetime, datetime]]:
    key = (email, t0.date(), t1.date())
    with _FB_LOCK:
        hit = _FB_CACHE.get(key)
        if hit and time.time() - hit[0] < 60:
            return list(hit[1])
    r = services.calendar.freebusy().query(body={
        "timeMin": t0.isoformat(), "timeMax": t1.isoformat(), "items": [{"id": "primary"}]}).execute()
    busy = [(datetime.fromisoformat(b["start"].replace("Z", "+00:00")), datetime.fromisoformat(b["end"].replace("Z", "+00:00")))
            for b in (r.get("calendars", {}).get("primary", {}).get("busy") or [])]
    with _FB_LOCK:
        _FB_CACHE[key] = (time.time(), busy)
    return busy


def forget_cache(email: str):
    with _FB_LOCK:
        for k in [k for k in _FB_CACHE if k[0] == email]:
            del _FB_CACHE[k]


def held(email: str) -> list[tuple[datetime, datetime]]:
    """Times already requested and waiting for the owner, so two people can't ask for the same slot."""
    import zola_agent

    out = []
    for a in zola_agent.open_actions(email, kind="booking"):
        p = a["payload"]
        start = datetime.fromisoformat(p["start"])
        out.append((start, start + timedelta(minutes=int(p["minutes"]))))
    return out


def free_slots(services, email: str, minutes: int, now: datetime | None = None) -> list[datetime]:
    s = settings(email)
    if minutes not in s["lengths"]:
        raise BookingError("Pick one of the meeting lengths shown.")
    tz = cfg.tz((get_user(email) or {}).get("timezone") or cfg.DEFAULT_TIMEZONE)
    now = (now or datetime.now(tz)).astimezone(tz)
    earliest = now + timedelta(hours=int(s["notice_hours"]))
    last_day = now.date() + timedelta(days=int(s["days_ahead"]))
    t0 = datetime.combine(now.date(), datetime.min.time(), tz)
    t1 = datetime.combine(last_day + timedelta(days=1), datetime.min.time(), tz)
    pad = timedelta(minutes=int(s["buffer"]))
    blocks = [(a - pad, b + pad) for a, b in _busy(services, email, t0, t1)] + held(email)
    sh, sm = _hm(s["start"])
    eh, em = _hm(s["end"])
    slots, d = [], now.date()
    while d <= last_day:
        if DAYS[d.weekday()] in s["days"]:
            start = datetime(d.year, d.month, d.day, sh, sm, tzinfo=tz)
            day_end = datetime(d.year, d.month, d.day, eh, em, tzinfo=tz)
            while start + timedelta(minutes=minutes) <= day_end:
                end = start + timedelta(minutes=minutes)
                if start >= earliest and not any(a < end and start < b for a, b in blocks):
                    slots.append(start)
                start += timedelta(minutes=STEP_MIN)
        d += timedelta(days=1)
    return slots


def public_info(email: str) -> dict:
    s = settings(email)
    first = first_name(email)
    tzname = (get_user(email) or {}).get("timezone") or cfg.DEFAULT_TIMEZONE
    return {"name": first, "title": s["title"] or f"Book time with {first}", "intro": s["intro"],
            "lengths": s["lengths"], "timezone": tzname, "auto": s["auto"]}


# ---------------------------------------------------------------- requests
def clean_request(data: dict) -> dict:
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:80]
    email = str(data.get("email") or "").strip().lower()[:200]
    about = re.sub(r"[ \t]+", " ", str(data.get("about") or "")).strip()[:1000]
    if len(name) < 2:
        raise BookingError("Please add your name.")
    if not EMAIL_RE.match(email):
        raise BookingError("Enter an email address like you@example.com, so the invite can reach you.")
    if len(about) < 3:
        raise BookingError("Say briefly what the meeting is about.")
    try:
        minutes = int(data.get("minutes"))
        start = datetime.fromisoformat(str(data.get("start")))
    except (TypeError, ValueError):
        raise BookingError("Pick a time.") from None
    if start.tzinfo is None:
        raise BookingError("Pick a time.")
    return {"name": name, "email": email, "about": about, "minutes": minutes, "start": start}


def when_text(start: datetime, minutes: int, tzname: str) -> str:
    local = start.astimezone(cfg.tz(tzname))
    return f"{local.strftime('%a %d %b, %H:%M')} ({minutes} min, {tzname})"


def request_time(services, owner: str, data: dict, now: datetime | None = None) -> dict:
    """A visitor asks for a time. Returns {"status": "requested"|"booked", "message": ...}."""
    import zola_agent

    if not settings(owner)["enabled"]:
        raise BookingError("This booking page is turned off.")
    req = clean_request(data)
    if len(zola_agent.open_actions(owner, kind="booking")) >= MAX_OPEN_REQUESTS:
        raise BookingError("There are already lots of requests waiting. Please try again in a day or two.")
    tzname = (get_user(owner) or {}).get("timezone") or cfg.DEFAULT_TIMEZONE
    forget_cache(owner)
    start = req["start"].astimezone(cfg.tz(tzname))
    if start not in free_slots(services, owner, req["minutes"], now=now):
        raise BookingError("Sorry, that time was just taken. Please pick another.")
    s = settings(owner)
    first = first_name(owner)
    payload = {"start": start.isoformat(), "minutes": req["minutes"], "name": req["name"], "email": req["email"],
               "about": req["about"], "tz": tzname}
    when = when_text(start, req["minutes"], tzname)
    if s["auto"]:
        result = book(services, owner, payload)
        _notify(owner, f"New booking: {req['name']}", f"{when}. About: {req['about'][:200]}", "")
        return {"status": "booked", "message": f"You're booked with {first} for {when}. The invite is on its way to {req['email']}.",
                "result": result}
    cid = chat_id(owner)
    now_ts = time.time()
    ttl = max(600, int((start - timedelta(minutes=15)).timestamp() - now_ts))
    zola_agent.add_booking_request(owner, cid, payload, ttl,
                                   summary=f"book {req['name']} for {when}",
                                   details={"Who": f"{req['name']} <{req['email']}>", "When": when, "About": req["about"][:300],
                                            "On Confirm": "Event with a Meet link, invite emailed to them",
                                            "On Cancel": "They get a polite email asking them to pick another time"})
    _notify(owner, f"Booking request from {req['name']}", f"{when}. About: {req['about'][:160]}", f"/?chat={cid}")
    return {"status": "requested",
            "message": f"Request sent. {first} will confirm soon, and you'll get an email either way at {req['email']}."}


def _notify(owner: str, title: str, body: str, link_: str):
    try:
        from zola_engine import notify

        notify(owner, title, body, "reminder", link=link_)
    except Exception as e:
        print(f"[Booking] couldn't notify {owner}: {e}")


def book(services, owner: str, p: dict) -> str:
    """Create the event and email the invite. Checks the time is still free first."""
    start = datetime.fromisoformat(p["start"])
    end = start + timedelta(minutes=int(p["minutes"]))
    forget_cache(owner)
    if any(a < end and start < b for a, b in _busy(services, owner, start - timedelta(minutes=1), end + timedelta(minutes=1))):
        raise BookingError("That time isn't free any more (something else is in the calendar). Cancel this request so they can pick another time.")
    first = first_name(owner)
    event = {
        "summary": f"{p['name']} / {first}",
        "description": f"Booked through {first}'s booking page.\n\nWhat it's about (from {p['name']}):\n{p['about']}",
        "start": {"dateTime": start.isoformat(), "timeZone": p.get("tz") or cfg.DEFAULT_TIMEZONE},
        "end": {"dateTime": end.isoformat(), "timeZone": p.get("tz") or cfg.DEFAULT_TIMEZONE},
        "attendees": [{"email": p["email"], "displayName": p["name"]}],
        "conferenceData": {"createRequest": {"requestId": hashlib.sha1(f"{owner}{p['start']}{p['email']}".encode()).hexdigest()[:20],
                                             "conferenceSolutionKey": {"type": "hangoutsMeet"}}},
        "reminders": {"useDefault": True},
    }
    ev = services.calendar.events().insert(calendarId="primary", body=event, conferenceDataVersion=1, sendUpdates="all").execute()
    forget_cache(owner)
    meet = ev.get("hangoutLink") or ev.get("htmlLink", "")
    return f"Booked {p['name']} for {when_text(start, int(p['minutes']), p.get('tz') or cfg.DEFAULT_TIMEZONE)}; invite emailed to {p['email']}. {meet}".strip()


def _send_email(services, to: str, subject: str, body: str):
    import base64
    from email.mime.text import MIMEText

    msg = MIMEText(body, "plain", "utf-8")
    msg["To"], msg["Subject"] = to, subject
    services.gmail.users().messages().send(userId="me", body={"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}).execute()


def decline(services, owner: str, p: dict, reason: str = "declined") -> str:
    """Tell the visitor the time didn't work, with the link to pick another."""
    first = first_name(owner)
    when = when_text(datetime.fromisoformat(p["start"]), int(p["minutes"]), p.get("tz") or cfg.DEFAULT_TIMEZONE)
    lead = (f"{first} wasn't able to confirm your request for {when} in time" if reason == "expired"
            else f"{first} can't make {when}")
    again = link(owner)
    body = (f"Hi {p['name'].split(' ')[0]},\n\nThanks for asking for time. {lead}, sorry about that."
            + (f"\n\nYou're welcome to pick another time here: {again}" if again and settings(owner)["enabled"] else "")
            + f"\n\nBest,\n{first} (sent by Zola, {first}'s assistant)")
    _send_email(services, p["email"], f"Your meeting request with {first}", body)
    return f"{p['name']} has been emailed that {when} doesn't work" + (" and given the link to pick another time." if again else ".")


def expire_due(owner: str, services_factory) -> int:
    """Engine: requests nobody confirmed in time are closed and the visitor is told."""
    import zola_agent

    expired = zola_agent.expire_actions(owner, kind="booking")
    if not expired:
        return 0
    services = services_factory()
    for a in expired:
        try:
            decline(services, owner, a["payload"], reason="expired")
        except Exception as e:
            print(f"[Booking] couldn't email {a['payload'].get('email')} about an expired request: {e}")
    return len(expired)
