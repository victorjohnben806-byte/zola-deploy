"""Meeting notetaker (Fireflies): send the bot into a meeting now, or schedule it to
join a calendar meeting when it starts.

Fireflies only joins meetings that are already running, and allows 3 join requests
per 20 minutes per user, so later meetings are queued here and the background
engine sends the bot in at start time.
"""
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlparse

import requests

from zola_storage import store

API = "https://api.fireflies.ai/graphql"
JOIN_EARLY = timedelta(seconds=60)  # send the bot in a minute before the start
LATE_WINDOW = timedelta(minutes=30)  # still join if the engine was briefly down

# Fireflies checks the platform itself; this list is only for picking the meeting
# link out of pasted text, calendar locations and descriptions.
_HOSTS = (
    "meet.google.com", "zoom.us", "zoom.com", "zoomgov.com", "teams.microsoft.com", "teams.live.com",
    "webex.com", "gotomeeting.com", "meet.goto.com", "whereby.com", "skype.com", "bluejeans.com",
)
_URL = re.compile(r"https?://[^\s<>\"'\]\[)(]+", re.I)

_ADD = ("mutation AddToLiveMeeting($meetingLink: String!, $title: String) "
        "{ addToLiveMeeting(meeting_link: $meetingLink, title: $title) { success } }")
_STOP = ("mutation StopLiveMeeting($meetingLink: String!) "
         "{ stopLiveMeeting(meeting_link: $meetingLink) { success } }")
_RECENT = "query Transcripts($limit: Int) { transcripts(limit: $limit) { id title date summary { overview action_items } } }"
_WHOAMI = "query { user { email name } }"


def configured() -> bool:
    return bool(os.getenv("FIREFLIES_API_KEY"))


# ---------------------------------------------------------------- links
def find_link(text: str) -> str:
    """The first meeting link in some text, with Google redirect wrappers removed."""
    for raw in _URL.findall(text or ""):
        url = raw.rstrip(".,;:!?")
        p = urlparse(url)
        if p.netloc.lower().endswith("google.com") and p.path == "/url":
            q = parse_qs(p.query)
            inner = (q.get("q") or q.get("url") or [""])[0]
            if inner:
                url = unquote(inner)
                p = urlparse(url)
        host = p.netloc.lower().split(":")[0]
        if any(host == h or host.endswith("." + h) for h in _HOSTS):
            return url
    return ""


def event_link(event: dict) -> str:
    """The video link of a calendar event: Meet, or a Zoom/Teams link in the details."""
    if event.get("hangoutLink"):
        return event["hangoutLink"]
    for ep in (event.get("conferenceData") or {}).get("entryPoints", []):
        if ep.get("entryPointType") == "video":
            link = find_link(ep.get("uri", ""))
            if link:
                return link
    return find_link(event.get("location", "")) or find_link(event.get("description", ""))


# ---------------------------------------------------------------- Fireflies API
def _call(query: str, variables: dict | None = None):
    """Returns (True, data) or (False, a plain-language reason)."""
    key = os.getenv("FIREFLIES_API_KEY")
    if not key:
        return False, "Fireflies isn't set up yet: FIREFLIES_API_KEY is missing on Render."
    try:
        r = requests.post(
            API, json={"query": query, "variables": variables or {}},
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"}, timeout=30,
        )
    except requests.RequestException as e:
        return False, f"Couldn't reach Fireflies ({type(e).__name__}). Try again in a minute."
    if r.status_code == 429:
        return False, _rate_limited(r.headers.get("Retry-After"))
    if r.status_code in (401, 403):
        return False, _bad_key()
    try:
        data = r.json()
    except ValueError:
        return False, f"Fireflies sent an unexpected reply (HTTP {r.status_code})."
    errors = data.get("errors") or []
    if errors:
        err = errors[0] or {}
        msg = str(err.get("message", ""))
        code = str((err.get("extensions") or {}).get("code", "")).lower()
        low = msg.lower()
        if "too_many_requests" in code or "rate limit" in low:
            return False, _rate_limited((err.get("extensions") or {}).get("retryAfter"))
        if code in ("forbidden", "unauthorized", "unauthenticated") or "api key" in low or "invalid token" in low:
            return False, _bad_key()
        return False, f"Fireflies said: {msg[:220] or code or 'unknown error'}"
    return True, data.get("data") or {}


def _rate_limited(retry_after) -> str:
    wait = ""
    try:
        secs = float(retry_after)
        if secs > 10_000_000_000:  # a timestamp in milliseconds
            secs = secs / 1000 - datetime.now(timezone.utc).timestamp()
        elif secs > 1_000_000_000:  # a timestamp in seconds
            secs -= datetime.now(timezone.utc).timestamp()
        mins = max(1, round(secs / 60))
        wait = f" Try again in about {mins} minute{'s' if mins != 1 else ''}."
    except (TypeError, ValueError):
        pass
    return "Fireflies only allows 3 join requests every 20 minutes, and that limit has been reached." + wait


def _bad_key() -> str:
    return ("Fireflies rejected the API key. In Fireflies go to Integrations > Fireflies API, copy a fresh key, "
            "and update FIREFLIES_API_KEY on Render.")


def join_now(link: str, title: str = "Meeting notes") -> tuple[bool, str]:
    ok, res = _call(_ADD, {"meetingLink": link, "title": (title or "Meeting notes")[:120]})
    if not ok:
        return False, res
    if not (res.get("addToLiveMeeting") or {}).get("success"):
        return False, "Fireflies didn't confirm the join. Make sure the meeting has started and the link is right."
    return True, (f"The Fireflies notetaker is joining '{title}'. If the meeting has a waiting room, "
                  "admit 'Fireflies.ai Notetaker' when it asks to join.")


def leave(link: str) -> str:
    ok, res = _call(_STOP, {"meetingLink": link})
    if not ok:
        return f"NOT DONE: {res}"
    return "The notetaker is leaving the meeting." if (res.get("stopLiveMeeting") or {}).get("success") \
        else "Fireflies didn't confirm. The notetaker may already have left."


def recent(limit: int = 5) -> str:
    ok, res = _call(_RECENT, {"limit": max(1, min(int(limit), 20))})
    if not ok:
        return f"Couldn't get meeting notes: {res}"
    rows = []
    for t in res.get("transcripts") or []:
        when = ""
        try:
            when = datetime.fromtimestamp(float(t.get("date")) / 1000, timezone.utc).strftime("%d %b %Y")
        except (TypeError, ValueError):
            pass
        s = t.get("summary") or {}
        rows.append(f"- {t.get('title') or 'Untitled'} ({when})\n  Overview: {s.get('overview') or 'n/a'}\n"
                    f"  Action items: {s.get('action_items') or 'none'}")
    return "\n".join(rows) or "No recorded meetings yet."


def check_key() -> tuple[bool, str]:
    ok, res = _call(_WHOAMI)
    if not ok:
        return False, res
    return True, "the key works"


# ---------------------------------------------------------------- scheduled joins
def _key(email: str) -> str:
    return f"meetjoins:{email}"


def schedule(email: str, link: str, title: str, start: datetime) -> dict:
    item = {
        "id": uuid.uuid4().hex[:8], "link": link, "title": title or "Meeting",
        "start": start.astimezone(timezone.utc).isoformat(),
        "at": (start - JOIN_EARLY).astimezone(timezone.utc).isoformat(), "done": False,
    }

    def _add(items):
        for it in items:
            if it["link"] == link and it["start"] == item["start"] and not it.get("done"):
                item.update(it)  # already scheduled
                return
        items.append(item)

    store.update(_key(email), [], _add)
    return item


def scheduled(email: str) -> list[dict]:
    return [i for i in store.get(_key(email), []) or [] if not i.get("done")]


def cancel(email: str, which: str = "") -> list[dict]:
    removed = []
    w = (which or "").strip().lower()

    def _rm(items):
        keep = []
        for it in items:
            hit = not it.get("done") and (w in ("", "all") or w in it["title"].lower() or w == it["id"])
            (removed if hit else keep).append(it)
        items[:] = keep

    store.update(_key(email), [], _rm)
    return removed


def claim_due(email: str, now: datetime | None = None) -> list[dict]:
    """Marks due joins as done and returns them (once), so only one engine sends each."""
    now = now or datetime.now(timezone.utc)
    due = []

    def _claim(items):
        keep = []
        for it in items:
            at = datetime.fromisoformat(it["at"])
            if it.get("done"):
                if now - at < timedelta(days=1):
                    keep.append(it)  # keep a day of history, then tidy up
                continue
            if at <= now:
                it["done"] = True
                if now - at <= LATE_WINDOW:
                    due.append(dict(it))
                else:
                    it["missed"] = True
            keep.append(it)
        items[:] = keep

    store.update(_key(email), [], _claim)
    return due
