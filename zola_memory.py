"""Long-term memory: what Zola knows about the user across chats.

Facts come from two places: the user asking Zola to remember something, and a light background
pass after each conversation turn that picks out lasting facts (people, work, preferences, plans).
Every fact is shown in Settings > Memory, where it can be deleted. Secrets are never kept.
"""
import json
import re
import threading
import time
import uuid

import zola_llm
from zola_storage import store, user_settings

MAX_FACTS = 150
PROMPT_CHARS = 5000
CATEGORIES = ["about", "people", "work", "preferences", "plans", "other"]
LABELS = {"about": "About them", "people": "People in their life", "work": "Work and projects",
          "preferences": "How they like things done", "plans": "Plans and goals", "other": "Other"}

# never stored, whatever the model or the message says
_SECRET = re.compile(
    r"\b(password|passcode|pin|otp|one[- ]time code|cvv|card number|account number|acct no|bvn|nin|"
    r"seed phrase|private key|api key|secret key|access token)\b|\b\d{10}\b|\b\d{12,19}\b", re.I)
_PHONE = re.compile(r"(\+?234|0)[789][01]\d{8}\b")  # Nigerian mobile numbers are fine to keep


def is_secret(text: str) -> bool:
    return bool(_SECRET.search(_PHONE.sub("PHONE", text or "")))


def _key(email: str) -> str:
    return f"memory:{email}"


def facts(email: str) -> list[dict]:
    return store.get(_key(email), []) or []


def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", t.lower()).strip()


def add(email: str, text: str, category: str = "other", source: str = "you") -> dict | None:
    text = re.sub(r"\s+", " ", (text or "")).strip()[:300]
    if len(text) < 4:
        return None
    if is_secret(text):
        raise ValueError("That looks like a password, code or account number - Zola doesn't keep those.")
    cat = category if category in CATEGORIES else "other"
    fact = {"id": "f" + uuid.uuid4().hex[:10], "text": text, "cat": cat, "source": source, "at": time.time()}
    added = []

    def _upd(d):
        n = _norm(text)
        for f in d:
            if _norm(f["text"]) == n:
                return
        d.append(fact)
        added.append(fact)
        if len(d) > MAX_FACTS:  # drop the oldest learned facts first, keep what the user asked for
            learned = [f for f in d if f.get("source") != "you"]
            victim = (learned or d)[0]
            d.remove(victim)
    store.update(_key(email), [], _upd)
    return added[0] if added else None


def replace(email: str, fact_id: str, text: str) -> bool:
    done = []

    def _upd(d):
        for f in d:
            if f["id"] == fact_id:
                f["text"], f["at"] = text.strip()[:300], time.time()
                done.append(1)
    store.update(_key(email), [], _upd)
    return bool(done)


def forget(email: str, which: str) -> list[str]:
    """Remove facts by id, or by words they contain. Returns what was removed."""
    w = (which or "").strip().lower()
    gone = []

    def _upd(d):
        keep = []
        for f in d:
            if w and (f["id"] == which or w in f["text"].lower()):
                gone.append(f["text"])
            else:
                keep.append(f)
        d[:] = keep
    store.update(_key(email), [], _upd)
    return gone


def forget_all(email: str):
    store.set(_key(email), [])


_ABOUT_ASSISTANT = re.compile(r"\b(zola|the assistant|assistant)\b", re.I)
_NOT_ABOUT_THEM = re.compile(r"\b(mistake|error|wrong|correct(ed|ion|s)?|apolog|friend|someone else|another person|other person|"
                             r"not sure who|who (is|was) (speaking|talking|using)|confus)", re.I)


def about_assistant(f: dict) -> bool:
    """A learned 'fact' about Zola's own slips or about who else used the app - not about the user.
    (Those made Zola repeat old corrections and doubt it was talking to its owner.)"""
    t = f.get("text", "")
    return f.get("source") != "you" and bool(_ABOUT_ASSISTANT.search(t)) and bool(_NOT_ABOUT_THEM.search(t))


def prompt_block(email: str, first: str) -> str:
    fs = [f for f in facts(email) if not about_assistant(f)]
    if not fs:
        return (f"\n\nMEMORY: you don't know much about {first} yet. Lasting things they tell you (people, work, "
                "preferences, plans) are remembered automatically; use remember for anything they ask you to keep.")
    groups: dict[str, list[str]] = {}
    for f in sorted(fs, key=lambda f: f.get("at", 0), reverse=True):
        groups.setdefault(f.get("cat", "other"), []).append(f["text"])
    lines, size = [], 0
    for cat in CATEGORIES:
        for t in groups.get(cat, []):
            if size + len(t) > PROMPT_CHARS:
                break
            lines.append(f"- ({LABELS[cat]}) {t}")
            size += len(t) + 4
    return (f"\n\nWHAT YOU KNOW ABOUT {first.upper()} (from earlier chats; use it naturally, without announcing it, "
            f"only where it helps; if something here is out of date, correct it with remember/forget):\n" + "\n".join(lines))


# ---------------------------------------------------------------- learning in the background
LEARN_PROMPT = """You maintain a personal assistant's long-term memory about its user, {first}.
From the exchange below, list facts worth remembering for future, unrelated conversations:
who {first} is, people in their life (and how they relate), their work, companies and projects, how they like
things done, standing plans and goals. Only things {first} said or clearly confirmed - not guesses, not the
assistant's suggestions, not one-off requests or today's errands, not anything already in KNOWN.
Never include passwords, codes, account or card numbers, ID numbers, health details or anything they asked to keep private.
Never store anything about the assistant itself (its mistakes, corrections, apologies, how it works), about who else
used or spoke to the app, or about tasks being done or not done - those are not facts about {first}.
Write each fact as a short third-person sentence ("Favour's co-founder is Victor"). Usually there is nothing new: return none.
Return JSON: {{"facts": [{{"text": "...", "category": one of {cats}}}], "outdated": ["exact text of KNOWN facts this exchange shows are no longer true"]}}"""


def _llm_json(system: str, payload: dict) -> dict:
    from langchain_core.messages import HumanMessage, SystemMessage

    from zola_agent import _extract_json, message_text

    msgs = [SystemMessage(content=system), HumanMessage(content=json.dumps(payload, ensure_ascii=False))]
    last = None
    for model in zola_llm.models_for("triage"):
        try:
            reply = zola_llm.chat_model(model, max_tokens=800, temperature=0).invoke(msgs)
            return _extract_json(message_text(reply.content))
        except Exception as e:
            last = e
            if not (zola_llm.is_rate_limit(e) or zola_llm.is_model_unavailable(e) or isinstance(e, ValueError)):
                raise
    raise last


def learn(email: str, user_text: str, reply: str, first: str = "the user") -> list[str]:
    """Pick out lasting facts from one exchange and save them. Returns the new facts."""
    known = [f["text"] for f in facts(email)][-80:]
    data = _llm_json(LEARN_PROMPT.format(first=first, cats=json.dumps(CATEGORIES)),
                     {"KNOWN": known, "user_said": user_text[:3000], "assistant_replied": reply[:2000]})
    added = []
    for old in data.get("outdated") or []:
        if isinstance(old, str) and old in known:
            forget(email, old)
    for f in (data.get("facts") or [])[:4]:
        if not isinstance(f, dict) or not isinstance(f.get("text"), str):
            continue
        if about_assistant({"text": f["text"], "source": "learned"}):
            continue
        try:
            new = add(email, f["text"], f.get("category", "other"), source="learned")
        except ValueError:
            continue
        if new:
            added.append(new["text"])
    return added


def _worth_learning(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < 25:
        return False  # "yes", "thanks", "what's the time"
    return bool(re.search(r"\b(i|i'm|im|my|me|we|our|mine)\b", t, re.I))


def learn_later(email: str, user_text: str, reply: str):
    """Called after each reply: learn in the background so the user never waits for it."""
    try:
        if user_settings(email).get("learn_memory", True) is False or not _worth_learning(user_text):
            return
    except Exception:
        return

    def run():
        try:
            from zola_storage import get_user

            first = ((get_user(email) or {}).get("name") or email.split("@")[0]).split(" ")[0]
            new = learn(email, user_text, reply, first)
            if new:
                print(f"[Memory] learned {len(new)} fact(s) for {email}")
        except Exception as e:
            print(f"[Memory] learning failed for {email}: {e}")
    threading.Thread(target=run, daemon=True, name="zola-memory").start()
