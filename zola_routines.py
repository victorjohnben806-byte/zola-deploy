"""Routines: things Zola does on its own at set times, e.g. a 7am briefing on weekdays.

Each run is a normal agent run in the routine's own chat, so the user can open it and follow up.
Results always appear in the app (and as push notifications); they can also go out on WhatsApp
or be read to the user in a phone call.
"""
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import zola_config as cfg
from zola_storage import get_user, store, touch_chat

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DELIVERY = ("app", "whatsapp", "call")
MAX_ROUTINES = 20
LATE_WINDOW = timedelta(hours=6)  # if the server was asleep, still run within this window

TEMPLATES = [
    {"title": "Morning briefing", "time": "07:00", "days": DAYS[:5],
     "instruction": "Give me my morning briefing: today's calendar, unread emails that need my attention or a reply, "
                    "and reminders due today. Keep it short and tell me the first thing I should do."},
    {"title": "End-of-day wrap-up", "time": "18:00", "days": DAYS[:5],
     "instruction": "Wrap up my day: emails still waiting on my reply, what's on tomorrow's calendar, and anything I promised to do."},
    {"title": "Weekly review", "time": "16:00", "days": ["fri"],
     "instruction": "Review my week: important email threads still open, meetings next week, and suggest three priorities for Monday."},
]


# ---------------------------------------------------------------- parsing
def parse_days(value) -> list[str]:
    """'every day' -> [], 'weekdays' -> mon..fri, 'mon, wed' / 'Monday and Friday' -> list."""
    if isinstance(value, list):
        out = [d[:3].lower() for d in value if str(d)[:3].lower() in DAYS]
        return [] if len(set(out)) == 7 else sorted(set(out), key=DAYS.index)
    v = str(value or "").lower().strip()
    if v in ("", "daily", "every day", "everyday", "all", "each day"):
        return []
    if "weekday" in v:
        return DAYS[:5]
    if "weekend" in v:
        return ["sat", "sun"]
    found = [d for d in DAYS if re.search(rf"\b{d}", v)]
    if not found:
        raise ValueError("Days should be like 'every day', 'weekdays', 'weekends' or 'mon, wed, fri'.")
    return [] if len(found) == 7 else found


def parse_time(value: str) -> str:
    v = str(value or "").strip().lower().replace(".", "")
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", v)
    if not m:
        raise ValueError("Time should look like 07:00, 7am or 6:30 pm.")
    h, mins, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ampm == "pm" and h < 12:
        h += 12
    if ampm == "am" and h == 12:
        h = 0
    if not (0 <= h < 24 and 0 <= mins < 60):
        raise ValueError("That time doesn't exist.")
    return f"{h:02d}:{mins:02d}"


def parse_delivery(value) -> list[str]:
    items = value if isinstance(value, list) else re.split(r"[,\s+&]+|\band\b", str(value or "app").lower())
    out = ["app"]
    for item in items:
        item = str(item).strip().lower()
        if item in ("whatsapp", "wa"):
            out.append("whatsapp")
        elif item in ("call", "phone", "phone call", "voice"):
            out.append("call")
    return sorted(set(out), key=DELIVERY.index)


def describe(r: dict) -> str:
    days = r.get("days") or []
    when = ("Every day" if not days else "Weekdays" if days == DAYS[:5] else "Weekends" if days == ["sat", "sun"]
            else ", ".join(d.capitalize() for d in days))
    via = " + ".join({"app": "App", "whatsapp": "WhatsApp", "call": "Call"}[d] for d in r.get("deliver", ["app"]))
    return f"{when} at {r['time']} · {via}"


# ---------------------------------------------------------------- storage
def _key(email):
    return f"routines:{email}"


def _local_now(email):
    return datetime.now(cfg.tz(get_user(email).get("timezone")))


def list_routines(email: str) -> list[dict]:
    return store.get(_key(email), []) or []


def create(email: str, title: str, instruction: str, at: str, days="every day", deliver="app") -> dict:
    title = (title or "").strip()[:60]
    instruction = (instruction or "").strip()[:1500]
    if not title or not instruction:
        raise ValueError("A routine needs a name and instructions.")
    r = {
        "id": "r" + uuid.uuid4().hex[:10], "title": title, "instruction": instruction,
        "time": parse_time(at), "days": parse_days(days), "deliver": parse_delivery(deliver),
        "enabled": True, "chat_id": "c" + uuid.uuid4().hex[:16], "created_at": time.time(),
        "last_run_date": "", "last_result": "",
    }
    now = _local_now(email)
    if now.strftime("%H:%M") > r["time"]:
        r["last_run_date"] = now.date().isoformat()  # created after today's time: first run is tomorrow

    def _add(items):
        if len(items) >= MAX_ROUTINES:
            raise ValueError(f"You can have up to {MAX_ROUTINES} routines.")
        items.append(r)

    store.update(_key(email), [], _add)
    return r


def update(email: str, routine_id: str, changes: dict) -> dict:
    clean = {}
    if "title" in changes and str(changes["title"]).strip():
        clean["title"] = str(changes["title"]).strip()[:60]
    if "instruction" in changes and str(changes["instruction"]).strip():
        clean["instruction"] = str(changes["instruction"]).strip()[:1500]
    if changes.get("time"):
        clean["time"] = parse_time(changes["time"])
    if "days" in changes and changes["days"] is not None:
        clean["days"] = parse_days(changes["days"])
    if changes.get("deliver"):
        clean["deliver"] = parse_delivery(changes["deliver"])
    if "enabled" in changes and changes["enabled"] is not None:
        clean["enabled"] = bool(changes["enabled"])

    def _upd(items):
        for r in items:
            if r["id"] == routine_id:
                r.update(clean)
                return dict(r)
        return None

    out = store.update(_key(email), [], _upd)
    if not out:
        raise KeyError("Routine not found.")
    return out


def delete(email: str, routine_id: str) -> bool:
    def _rm(items):
        before = len(items)
        items[:] = [r for r in items if r["id"] != routine_id]
        return before != len(items)

    return store.update(_key(email), [], _rm)


# ---------------------------------------------------------------- running
def _is_due(r: dict, now: datetime) -> bool:
    if not r.get("enabled", True):
        return False
    if r.get("days") and DAYS[now.weekday()] not in r["days"]:
        return False
    h, m = map(int, r["time"].split(":"))
    scheduled = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return r.get("last_run_date") != now.date().isoformat() and scheduled <= now <= scheduled + LATE_WINDOW


def claim_due(email: str, now: datetime | None = None) -> list[dict]:
    """Mark due routines as run for today (so they never run twice) and return them."""
    now = now or _local_now(email)
    items = list_routines(email)
    if not any(_is_due(r, now) for r in items):
        return []

    def _claim(rs):
        out = []
        for r in rs:
            if _is_due(r, now):
                r["last_run_date"] = now.date().isoformat()
                out.append(dict(r))
        return out

    return store.update(_key(email), [], _claim)


def run(email: str, r: dict) -> str:
    """Run one routine now. Returns the result text."""
    import zola_agent as za
    from zola_engine import notify

    spoken = "call" in r.get("deliver", [])
    # The routine does its work in its own background thread (so it never holds up the main chat), and
    # the result is posted in the main chat, where the user can answer it like any other message.
    try:
        result = za.run_chat(email, r["chat_id"], f"[Routine: {r['title']}] {r['instruction']}", None,
                             channel="routine_spoken" if spoken else "routine")["response"]
    except Exception as e:
        print(f"[Routines] {r['title']} failed for {email}: {e!r}")
        result = f"Your routine “{r['title']}” couldn't run this time ({type(e).__name__}). It will try again next time."

    def _save(items):
        for x in items:
            if x["id"] == r["id"]:
                x["last_result"] = result[:2000]
                x["last_run_at"] = time.time()

    store.update(_key(email), [], _save)
    preview = re.sub(r"[*_#`>\[\]]", "", result).replace("\n", " ")[:220]
    from zola_storage import main_chat_id

    main = main_chat_id(email)
    try:
        touch_chat(email, main, "Zola")
        za._note_in_thread(email, main, f"⏰ {r['title']}\n\n{result}")
    except Exception as e:
        print(f"[Routines] couldn't post {r['title']} in the chat for {email}: {e}")
    notify(email, f"Routine · {r['title']}", preview, "routine", f"/?chat={main}", whatsapp=False)
    if "whatsapp" in r.get("deliver", []):
        import zola_whatsapp

        zola_whatsapp.send(email, r["title"], re.sub(r"[#`>]", "", result)[:900])
    if spoken:
        import zola_calls

        zola_calls.place_call(email, result, reason=r["title"], respect_quiet=False)
    return result


def run_in_background(email: str, r: dict):
    threading.Thread(target=run, args=(email, r), daemon=True, name=f"routine-{r['id']}").start()
