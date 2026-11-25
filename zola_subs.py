"""Subscription renewal reminders (Canva, Claude, Render...).

Zola never pays for anything. It keeps a list of the user's subscriptions (name, price, how
often, next renewal date) and warns them a few days before each renewal, so the card they pay
with has enough money on it. After a renewal date passes, the next one is worked out on its own.

Only a short card label is kept (e.g. "virtual dollar card"), never card numbers.
"""
import calendar
import re
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta

import zola_config as cfg
from zola_storage import store

CYCLES = {"weekly": "a week", "monthly": "a month", "quarterly": "every 3 months", "yearly": "a year"}
MAX_SUBS = 40
SEND_FROM_HOUR, SEND_UNTIL_HOUR = 8, 21  # local time: no renewal reminders at night
_CARD_NUMBER = re.compile(r"\d[\d \-]{7,}\d")


def key(email: str) -> str:
    return f"subs:{email}"


def all_subs(email: str) -> list[dict]:
    return store.get(key(email), []) or []


def _update(email: str, fn):
    store.update(key(email), [], fn)


def cycle_of(text: str) -> str:
    t = (text or "monthly").strip().lower()
    if t.startswith(("week",)):
        return "weekly"
    if t.startswith(("quarter", "3 month", "three month")):
        return "quarterly"
    if t.startswith(("year", "annual", "12 month")):
        return "yearly"
    return "monthly"


def _add_months(d: date, months: int, anchor_day: int) -> date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(anchor_day, calendar.monthrange(y, m)[1]))


def next_after(d: date, cycle: str, anchor_day: int) -> date:
    if cycle == "weekly":
        return d + timedelta(days=7)
    return _add_months(d, {"monthly": 1, "quarterly": 3, "yearly": 12}.get(cycle, 1), anchor_day)


def roll_forward(sub: dict, today: date) -> bool:
    """Move a passed renewal date to the next one. Returns True if it changed."""
    try:
        d = date.fromisoformat(sub["next_date"])
    except Exception:
        return False
    changed = False
    anchor = int(sub.get("day") or d.day)
    while d < today:
        d = next_after(d, sub.get("cycle", "monthly"), anchor)
        changed = True
    if changed:
        sub["next_date"] = d.isoformat()
    return changed


def money(amount, currency: str) -> str:
    cur = (currency or "NGN").upper()
    try:
        a = float(amount)
    except Exception:
        return str(amount)
    if not a:
        return ""
    sym = {"NGN": "₦", "USD": "$", "GBP": "£", "EUR": "€"}.get(cur)
    num = f"{a:,.2f}".rstrip("0").rstrip(".") if a % 1 else f"{a:,.0f}"
    return f"{sym}{num}" if sym else f"{num} {cur}"


def describe(sub: dict) -> str:
    price = money(sub.get("amount"), sub.get("currency"))
    bits = [sub["name"]]
    if price:
        bits.append(f"{price} {CYCLES.get(sub.get('cycle'), 'a month')}")
    bits.append(f"next renewal {date.fromisoformat(sub['next_date']).strftime('%a %d %b %Y')}")
    if sub.get("card"):
        bits.append(f"paid with {sub['card']}")
    if sub.get("paused"):
        bits.append("reminders paused")
    return " - ".join(bits)


def find(email: str, name: str) -> dict | None:
    n = (name or "").strip().lower()
    subs = all_subs(email)
    for s in subs:
        if s["id"] == name or s["name"].lower() == n:
            return s
    matches = [s for s in subs if n and n in s["name"].lower()]
    return matches[0] if len(matches) == 1 else None


def clean_card(card: str) -> str:
    """A label only. Card numbers are never stored."""
    card = (card or "").strip()[:60]
    return "" if _CARD_NUMBER.search(card) else card


def add(email: str, name: str, next_date: date, amount: float = 0, currency: str = "NGN", cycle: str = "monthly",
        remind_days: int = 3, card: str = "", today: date | None = None) -> tuple[dict, bool]:
    """Add or update (same name) a subscription. Returns (subscription, is_new)."""
    name = (name or "").strip()[:60]
    if not name:
        raise ValueError("The subscription needs a name.")
    sub = {
        "name": name, "amount": float(amount or 0), "currency": (currency or "NGN").upper()[:4],
        "cycle": cycle_of(cycle), "next_date": next_date.isoformat(), "day": next_date.day,
        "remind_days": max(0, min(int(remind_days if remind_days is not None else 3), 30)),
        "card": clean_card(card), "paused": False, "reminded_for": "",
    }
    roll_forward(sub, today or date.today())
    result = {}

    def _upd(items):
        for s in items:
            if s["name"].lower() == name.lower():
                keep = {"reminded_for", "name"} | ({"card"} if not sub["card"] else set())
                if s["next_date"] != sub["next_date"]:
                    s["reminded_for"] = ""
                s.update({k: v for k, v in sub.items() if k not in keep})
                result.update(sub=dict(s), new=False)
                return
        if len(items) >= MAX_SUBS:
            raise ValueError(f"Zola can track up to {MAX_SUBS} subscriptions.")
        items.append({"id": uuid.uuid4().hex[:8], **sub})
        result.update(sub=dict(items[-1]), new=True)

    _update(email, _upd)
    return result["sub"], result["new"]


def change(email: str, name: str, **fields) -> dict | None:
    target = find(email, name)
    if not target:
        return None
    out = {}

    def _upd(items):
        for s in items:
            if s["id"] == target["id"]:
                for k, v in fields.items():
                    if v is None:
                        continue
                    if k == "next_date":
                        s["next_date"], s["day"], s["reminded_for"] = v.isoformat(), v.day, ""
                    elif k == "cycle":
                        s["cycle"] = cycle_of(v)
                    elif k == "card":
                        s["card"] = clean_card(v)
                    elif k == "remind_days":
                        s["remind_days"] = max(0, min(int(v), 30))
                    elif k == "amount":
                        s["amount"] = float(v)
                    elif k == "currency":
                        s["currency"] = str(v).upper()[:4]
                    elif k == "paused":
                        s["paused"] = bool(v)
                out.update(s)
    _update(email, _upd)
    return out or None


def remove(email: str, name: str) -> dict | None:
    target = find(email, name)
    if target:
        _update(email, lambda items: items.__setitem__(slice(None), [s for s in items if s["id"] != target["id"]]))
    return target


def overview(email: str, today: date) -> str:
    subs = sorted(all_subs(email), key=lambda s: s["next_date"])
    if not subs:
        return "No subscriptions saved yet."
    for s in subs:
        roll_forward(s, today)
    subs.sort(key=lambda s: s["next_date"])
    lines = [f"- {describe(s)}" for s in subs]
    totals = defaultdict(float)
    per_month = {"weekly": 52 / 12, "monthly": 1, "quarterly": 1 / 3, "yearly": 1 / 12}
    for s in subs:
        if s.get("amount") and not s.get("paused"):
            totals[s.get("currency", "NGN")] += s["amount"] * per_month.get(s.get("cycle"), 1)
    if totals:
        lines.append("About " + " + ".join(money(v, c) for c, v in totals.items()) + " a month in total.")
    return "\n".join(lines)


def reminder_text(sub: dict, days: int) -> tuple[str, str]:
    when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
    d = date.fromisoformat(sub["next_date"]).strftime("%a %d %b")
    price = money(sub.get("amount"), sub.get("currency"))
    card = sub.get("card") or "your card"
    body = f"{sub['name']} renews {when} ({d})"
    body += f" - {price}. Make sure {card} has at least that on it." if price else f". Make sure {card} has enough on it."
    return f"{sub['name']} renews {when}", body


def run_due(email: str, notify, now: datetime | None = None) -> int:
    """Called by the engine. Sends each renewal reminder once. Returns how many it sent."""
    subs = all_subs(email)
    if not subs:
        return 0
    from zola_storage import get_user

    tz_name = (get_user(email) or {}).get("timezone") or cfg.DEFAULT_TIMEZONE
    now = (now or datetime.now(cfg.tz(tz_name))).astimezone(cfg.tz(tz_name))
    today = now.date()
    in_hours = SEND_FROM_HOUR <= now.hour < SEND_UNTIL_HOUR
    due = []

    def _upd(items):
        for s in items:
            roll_forward(s, today)
            if s.get("paused") or not in_hours:
                continue
            days = (date.fromisoformat(s["next_date"]) - today).days
            if 0 <= days <= int(s.get("remind_days", 3)) and s.get("reminded_for") != s["next_date"]:
                s["reminded_for"] = s["next_date"]
                due.append((dict(s), days))

    _update(email, _upd)
    for s, days in due:
        title, body = reminder_text(s, days)
        notify(email, title, body, "reminder")
    return len(due)


# ---------------------------------------------------------------- spotting subscriptions in the expense sheet
_NOISE = re.compile(r"\b(pos|web|trf|transfer|payment|purchase|debit|card|txn|ref|nip|ussd|to|from|for|via|at|ng|ngn|lagos|ltd|limited|inc|com|www)\b")


def _merchant(desc: str) -> str:
    t = re.sub(r"[^a-z ]+", " ", (desc or "").lower())
    t = _NOISE.sub(" ", t)
    words = [w for w in t.split() if len(w) > 2]
    return " ".join(words[:2])


def _guess_cycle(dates: list[date]) -> str:
    if len(dates) < 2:
        return ""
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    avg = sum(gaps) / len(gaps)
    if all(5 <= g <= 9 for g in gaps):
        return "weekly"
    if all(25 <= g <= 35 for g in gaps):
        return "monthly"
    if all(85 <= g <= 95 for g in gaps):
        return "quarterly"
    if all(350 <= g <= 380 for g in gaps):
        return "yearly"
    return "monthly" if 25 <= avg <= 35 else ""


def repeating_payments(all_rows: list[dict], saved_names: set[str], limit: int = 12) -> str:
    groups = defaultdict(list)
    for r in all_rows:
        if r.get("type") != "Debit" or not r.get("amount"):
            continue
        m = _merchant(r.get("description", ""))
        if m:
            groups[m].append(r)
    found = []
    for m, items in groups.items():
        if any(m.split()[0] in s or s in m for s in saved_names):
            continue
        items.sort(key=lambda r: r["date"])
        dates = sorted({r["date"] for r in items})
        amounts = [r["amount"] for r in items]
        steady = max(amounts) <= min(amounts) * 1.25
        cycle = _guess_cycle(dates) if steady else ""
        tagged = any(r.get("category") == "Subscriptions" for r in items)
        if not (cycle or tagged):
            continue
        last = items[-1]
        nxt = next_after(last["date"], cycle or "monthly", last["date"].day) if cycle or tagged else None
        found.append((last["date"], f"- {last.get('description') or m}: {money(last['amount'], last.get('currency', 'NGN'))}, "
                                    f"paid {', '.join(d.strftime('%d %b') for d in dates[-3:])}"
                                    + (f" (looks {cycle}; next probably {nxt.isoformat()})" if cycle else " (marked as a subscription; only seen once)")))
    if not found:
        return "No repeating payments found in the expense sheet. Search Gmail for receipts, or ask the user which subscriptions they have."
    found.sort(reverse=True)
    return ("Possible subscriptions not saved yet (confirm with the user before adding):\n"
            + "\n".join(line for _, line in found[:limit]))
