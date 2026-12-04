"""Keep reminding until it's done.

Things on the user's plate, and how often Zola nudges about them until they say it's done:
  - urgent requests from people (they said "urgent" when Zola asked): one reminder each, every
    30 minutes (nag_urgent_minutes);
  - everything else that's due: reminders that went off, requests from people, and Google Tasks due
    today or overdue: one combined nudge, every 60 minutes (nag_minutes).
No nudges during quiet hours (or 22:00-07:00 if none are set). After 3 days of nudging about the same
thing, Zola stops and says so, rather than nagging forever about something that no longer matters.
Turn it off with nag_until_done=false.
"""
import re
import time
from datetime import datetime, timedelta, timezone

import zola_config as cfg
from zola_storage import get_user, store, user_settings

GIVE_UP_AFTER = 3 * 86400
TASKS_FROM_HOUR = 9  # Google Tasks due "today" have no time: start nudging from 9am
MIN_GAP = 10 * 60    # never two combined nudges within 10 minutes


def _tz(email: str):
    return cfg.tz((get_user(email) or {}).get("timezone") or cfg.DEFAULT_TIMEZONE)


def quiet(email: str, now: datetime) -> bool:
    s = user_settings(email)
    if s.get("quiet_start") and s.get("quiet_end") and s["quiet_start"] != s["quiet_end"]:
        import zola_calls

        return zola_calls.in_quiet_hours(email, now)
    return not (7 <= now.astimezone(_tz(email)).hour < 22)


def _state(email: str) -> dict:
    return store.get(f"nag:{email}", {}) or {}


# ---------------------------------------------------------------- what's open
def open_items(email: str, services=None, now: datetime | None = None) -> list[dict]:
    """Everything still to do. Each: {kind, id, title, urgent, since (when it became due), last, due_text}."""
    now = now or datetime.now(timezone.utc)
    tz = _tz(email)
    out = []
    for r in store.get(f"reminders:{email}", []) or []:
        if not r.get("nag") or r.get("done") or r.get("nag_stopped") or r.get("request_id"):
            continue  # a request's own reminders are covered by the request itself
        fired = [t for t in r.get("triggers", []) if t.get("sent")]
        if not fired:
            continue
        try:
            since = datetime.fromisoformat(r.get("event_time")).timestamp()
        except Exception:
            since = time.time()
        out.append({"kind": "reminder", "id": r["task_id"], "title": r["task_name"], "urgent": bool(r.get("urgent")),
                    "since": min(since, now.timestamp()), "last": r.get("last_nag", 0), "snooze": r.get("snooze_until", 0),
                    "due_text": ""})
    try:
        import zola_requests

        for i in zola_requests.items(email):
            if i["status"] != "open" or i.get("nag_stopped"):
                continue
            due = datetime.fromisoformat(i["due"]) if i.get("due") else None
            urgent = i.get("priority") == "urgent"
            # not urgent: part of the to-do list once it's due (or from the morning after it arrived)
            if urgent:
                since = i.get("triaged_at") or i["created"]
            elif due:
                since = due.timestamp()
            else:
                since = datetime.fromtimestamp(i["created"], tz).replace(hour=9, minute=0, second=0).timestamp() + 86400
            out.append({"kind": "request", "id": i["id"], "title": f"{i['title']} (for {i['name']})", "urgent": urgent,
                        "since": since, "last": i.get("last_nag", 0), "snooze": i.get("snooze_until", 0),
                        "due_text": f"due {due.astimezone(tz).strftime('%a %H:%M')}" if due else ""})
    except Exception as e:
        print(f"[Nag] requests not read for {email}: {e}")
    if services is not None:
        try:
            out += _google_tasks(email, services, now)
        except Exception as e:
            print(f"[Nag] Google Tasks not read for {email}: {e}")
    return out


def _google_tasks(email: str, services, now: datetime, everything: bool = False) -> list[dict]:
    tz = _tz(email)
    local = now.astimezone(tz)
    linked = {i.get("task_id") for i in __import__("zola_requests").items(email) if i.get("task_id")}
    st = _state(email).get("tasks", {})
    res = services.tasks.tasks().list(tasklist="@default", showCompleted=False, maxResults=100).execute()
    out = []
    for t in res.get("items", []):
        if t.get("status") == "completed" or t["id"] in linked:
            continue
        if everything and not t.get("due"):
            out.append({"kind": "task", "id": t["id"], "title": t.get("title", "(untitled task)"), "urgent": False,
                        "since": now.timestamp() + 1, "last": 0, "snooze": 0, "due_text": "no date"})
            continue
        if not t.get("due"):
            continue
        due_day = datetime.fromisoformat(t["due"].replace("Z", "+00:00")).date()
        if due_day > local.date() and not everything:
            continue
        since = datetime(due_day.year, due_day.month, due_day.day, TASKS_FROM_HOUR, tzinfo=tz).timestamp()
        info = st.get(t["id"], {})
        if info.get("stopped"):
            continue
        out.append({"kind": "task", "id": t["id"], "title": t.get("title", "(untitled task)"), "urgent": False, "since": since,
                    "last": info.get("last", 0), "snooze": info.get("snooze", 0),
                    "due_text": "overdue" if due_day < local.date() else "due today" if due_day == local.date()
                    else f"due {due_day.strftime('%a %d %b')}"})
    return out


# ---------------------------------------------------------------- updating
def _touch(email: str, item: dict, **fields):
    kind, iid = item["kind"], item["id"]
    if kind == "reminder":
        store.update(f"reminders:{email}", [], lambda rs: [r.update(fields) for r in rs if r.get("task_id") == iid])
    elif kind == "request":
        store.update(f"asks:{email}", [], lambda xs: [x.update(fields) for x in xs if x["id"] == iid])
    else:
        mapping = {"last_nag": "last", "snooze_until": "snooze", "nag_stopped": "stopped"}
        store.update(f"nag:{email}", {}, lambda s: s.setdefault("tasks", {}).setdefault(iid, {}).update(
            {mapping.get(k, k): v for k, v in fields.items()}))


def find(email: str, ref: str, services=None) -> list[dict]:
    ref = (ref or "").strip().lower()
    items = open_items(email) + _upcoming_reminders(email)
    if services is not None:
        try:
            items += _google_tasks(email, services, datetime.now(timezone.utc), everything=True)
        except Exception as e:
            print(f"[Nag] Google Tasks not searched for {email}: {e}")
    exact = [i for i in items if i["id"].lower() == ref]
    return exact or [i for i in items if ref and ref in i["title"].lower()]


def _upcoming_reminders(email: str) -> list[dict]:
    out = []
    for r in store.get(f"reminders:{email}", []) or []:
        if not r.get("done") and not r.get("request_id") and not any(t.get("sent") for t in r.get("triggers", [])) and not r.get("completed"):
            out.append({"kind": "reminder", "id": r["task_id"], "title": r["task_name"], "urgent": bool(r.get("urgent")),
                        "since": 0, "last": 0, "snooze": 0, "due_text": "upcoming"})
    return out


def _same(a: str, b: str) -> bool:
    n = lambda t: re.sub(r"[^a-z0-9]+", " ", re.sub(r"\(for [^)]*\)$", "", (t or "").lower())).strip()  # noqa: E731
    return bool(n(a)) and n(a) == n(b)


def _close_twins(email: str, title: str, services, skip: tuple = ()) -> int:
    """One to-do can live in several places (a Zola reminder, a request, a Google Task with the same name).
    Marking it done in one must close the others, or the leftover keeps coming back as 'overdue'."""
    closed = 0
    hit = []
    store.update(f"reminders:{email}", [], lambda rs: [(r.update(done=True, completed=True), hit.append(1)) for r in rs
                                                       if not r.get("done") and ("reminder", r.get("task_id")) != skip
                                                       and _same(r.get("task_name", ""), title)])
    closed += len(hit)
    if services is not None:
        try:
            res = services.tasks.tasks().list(tasklist="@default", showCompleted=False, maxResults=100).execute()
            for t in res.get("items", []):
                if ("task", t["id"]) != skip and t.get("status") != "completed" and _same(t.get("title", ""), title):
                    services.tasks.tasks().patch(tasklist="@default", task=t["id"], body={"status": "completed"}).execute()
                    closed += 1
        except Exception as e:
            print(f"[Nag] couldn't tick off matching Google Tasks for {email}: {e}")
    _TASKS.pop(email, None)  # the cached task list is out of date now
    return closed


def mark_done(email: str, item: dict, services=None) -> str:
    if item["kind"] == "reminder":
        store.update(f"reminders:{email}", [], lambda rs: [r.update(done=True, completed=True) for r in rs if r.get("task_id") == item["id"]])
        _close_twins(email, item["title"], services, ("reminder", item["id"]))
        return f"Done: {item['title']}."
    if item["kind"] == "request":
        import zola_requests

        got = zola_requests.complete(services, email, item["id"])
        _close_twins(email, item["title"], services, ("request", item["id"]))
        return f"Done: {item['title']}." if got else "That request was already done."
    if services is None:
        raise RuntimeError("Google isn't connected, so the task can't be ticked off.")
    services.tasks.tasks().patch(tasklist="@default", task=item["id"], body={"status": "completed"}).execute()
    _touch(email, item, done=True)
    _close_twins(email, item["title"], services, ("task", item["id"]))
    try:  # a request whose Google Task this was
        import zola_requests

        for r in zola_requests.items(email):
            if r.get("task_id") == item["id"] and r["status"] == "open":
                zola_requests.complete(None, email, r["id"])
    except Exception as e:
        print(f"[Nag] couldn't close the request for task {item['id']}: {e}")
    return f"Done: {item['title']} (ticked off in Google Tasks)."


def snooze(email: str, item: dict, minutes: int = 30) -> str:
    _touch(email, item, snooze_until=time.time() + max(5, min(int(minutes), 24 * 60)) * 60)
    return f"Okay, I'll remind you about '{item['title']}' again in {minutes} minutes."


def set_urgent(email: str, item: dict, urgent: bool) -> str:
    if item["kind"] == "task":
        return "Google Tasks can't be marked urgent; I'll keep nudging about it with the rest."
    fields = {"urgent": urgent} if item["kind"] == "reminder" else {"priority": "urgent" if urgent else "normal", "triaged_at": time.time()}
    _touch(email, item, last_nag=time.time(), **fields)
    mins = int(user_settings(email).get("nag_urgent_minutes") or 30)
    return (f"Marked urgent: I'll remind you about '{item['title']}' every {mins} minutes until you tell me it's done."
            if urgent else f"Okay, '{item['title']}' isn't urgent: it's on your to-do list with the usual reminders.")


def overview(email: str, services=None) -> str:
    now = datetime.now(timezone.utc)
    items = open_items(email, services, now)
    awaiting = [i for i in items if i["since"] <= now.timestamp()]
    later = [i for i in items if i["since"] > now.timestamp()] + _upcoming_reminders(email)
    if not awaiting and not later:
        return "Nothing on the to-do list."
    lines = []
    for i in sorted(awaiting, key=lambda x: (not x["urgent"], x["since"])):
        lines.append(f"- [{i['id']}] {'URGENT: ' if i['urgent'] else ''}{i['title']}" + (f" ({i['due_text']})" if i["due_text"] else ""))
    if later:
        lines.append("Coming up:")
        lines += [f"- [{i['id']}] {i['title']}" + (f" ({i['due_text']})" if i["due_text"] else "") for i in later[:15]]
    return "\n".join(lines)


# ---------------------------------------------------------------- the nudges
_TASKS: dict = {}
TASKS_EVERY = 15 * 60  # read Google Tasks at most every 15 minutes


def _cached_tasks(email: str, services_factory, now: datetime) -> list[dict]:
    hit = _TASKS.get(email)
    if hit and now.timestamp() - hit[0] < TASKS_EVERY:
        st = _state(email).get("tasks", {})  # their nudge times may have changed since: re-read
        return [dict(t, last=st.get(t["id"], {}).get("last", 0), snooze=st.get(t["id"], {}).get("snooze", 0))
                for t in hit[1] if not st.get(t["id"], {}).get("stopped") and not st.get(t["id"], {}).get("done")]
    try:
        tasks = _google_tasks(email, services_factory(), now)
    except Exception as e:
        print(f"[Nag] Google Tasks not read for {email}: {e}")
        tasks = []
    _TASKS[email] = (now.timestamp(), tasks)
    return tasks

def run_due(email: str, notify, services_factory=None, now: datetime | None = None) -> int:
    """Engine: send whatever nudges are due. Returns how many notifications went out."""
    s = user_settings(email)
    if s.get("nag_until_done") is False:
        return 0
    now = now or datetime.now(timezone.utc)
    if quiet(email, now):
        return 0
    ts = now.timestamp()
    urgent_every = max(5, int(s.get("nag_urgent_minutes") or 30)) * 60
    every = max(15, int(s.get("nag_minutes") or 60)) * 60
    state = _state(email)
    combined_due = ts - state.get("combined_last", 0) >= min(every, max(MIN_GAP, every - 60))
    items = open_items(email, None, now)
    if combined_due and services_factory is not None:
        items += _cached_tasks(email, services_factory, now)
    sent = 0
    first_due = lambda i: i["since"] - (every if i["kind"] == "task" else 0)  # noqa: E731 - tasks: the 9am list itself
    stale = [i for i in items if ts - i["since"] > GIVE_UP_AFTER]
    for item in stale:
        _touch(email, item, nag_stopped=True)
    told = [i for i in stale if i["kind"] != "task"]  # very old Google Tasks are just left alone
    if told:
        notify(email, "I've stopped some reminders", "Open for over 3 days: " + "; ".join(i["title"] for i in told[:5])
               + ". Tell me if they still need doing.", "reminder")
        sent += 1
    items = [i for i in items if i not in stale and i["since"] <= ts and i["snooze"] <= ts]
    for item in items:
        if item["urgent"] and ts - (item["last"] or item["since"]) >= urgent_every:
            _touch(email, item, last_nag=ts)
            notify(email, "Urgent - still not done", item["title"] + (f" ({item['due_text']})" if item["due_text"] else ""),
                   "reminder", actions=[{"action": "done", "title": "Done"}, {"action": "snooze", "title": "Snooze 30 min"}],
                   act={"type": "todo", "kind": item["kind"], "id": item["id"]})
            sent += 1
    if not combined_due:
        return sent
    due = [i for i in items if not i["urgent"] and ts - (i["last"] or first_due(i)) >= every]
    if not due:
        return sent
    for item in due:
        _touch(email, item, last_nag=ts)
    store.update(f"nag:{email}", {}, lambda st: st.update(combined_last=ts))
    names = [i["title"] + (f" ({i['due_text']})" if i["due_text"] else "") for i in due]
    body = "; ".join(names[:5]) + (f"; and {len(names) - 5} more" if len(names) > 5 else "") + ". Tell me when they're done."
    notify(email, f"Still to do ({len(names)})", body, "reminder")
    return sent + 1
