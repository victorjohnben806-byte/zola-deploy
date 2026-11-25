"""Expense tracking: bank alert emails, things said in chat and receipt photos go into a
Google Sheet in the user's Drive ("Zola - Money"), which Zola reads to answer spending questions.

The sheet is the record; Zola's database only keeps the sheet's ID, which alert emails it has
already logged, and the user's budgets.
"""
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import zola_config as cfg
import zola_llm
from zola_storage import store

HEADERS = ["Date", "Type", "Amount", "Currency", "Category", "Description", "Bank / account", "Balance after", "Source", "Ref"]
CATEGORIES = [
    "Food & groceries", "Eating out", "Transport & fuel", "Bills & utilities", "Airtime & data", "Rent & housing",
    "Shopping", "Health", "Family & gifts", "Entertainment", "Subscriptions", "Business", "Transfers to people",
    "Savings & investments", "Fees & charges", "Income", "Other",
]
# Nigerian banks and fintechs write alerts in many ways; the search is broad and the AI decides.
ALERT_QUERY = ('("debit" OR "credit" OR "transaction" OR "alert" OR "transfer") '
               '("NGN" OR "₦" OR "N" OR "amount" OR "acct" OR "account") -in:sent -in:chats')
MAX_SEEN = 800


def state(email: str) -> dict:
    return store.get(f"money:{email}", {}) or {}


def _save(email: str, fn):
    """fn changes the saved state in place."""
    store.update(f"money:{email}", {}, fn)


def sheet_url(sid: str) -> str:
    return f"https://docs.google.com/spreadsheets/d/{sid}/edit"


def ensure_sheet(services, email: str) -> str:
    st = state(email)
    if st.get("sheet_id"):
        try:
            services.sheets.spreadsheets().get(spreadsheetId=st["sheet_id"], fields="spreadsheetId").execute()
            return st["sheet_id"]
        except Exception as e:
            if "404" not in str(e) and "not found" not in str(e).lower():
                raise
    ss = services.sheets.spreadsheets().create(body={
        "properties": {"title": "Zola - Money"},
        "sheets": [{"properties": {"title": "Transactions", "gridProperties": {"frozenRowCount": 1}}},
                   {"properties": {"title": "Summary"}}],
    }, fields="spreadsheetId,sheets.properties").execute()
    sid = ss["spreadsheetId"]
    gid = ss["sheets"][0]["properties"]["sheetId"]
    services.sheets.spreadsheets().values().update(spreadsheetId=sid, range="Transactions!A1", valueInputOption="RAW",
                                                   body={"values": [HEADERS]}).execute()
    services.sheets.spreadsheets().values().update(spreadsheetId=sid, range="Summary!A1", valueInputOption="USER_ENTERED", body={"values": [
        ["Spent this month by category"],
        ['=IFERROR(QUERY(Transactions!A:E,"select E, sum(C) where B = \'Debit\' and A >= date \'"&TEXT(EOMONTH(TODAY(),-1)+1,"yyyy-mm-dd")&"\' group by E order by sum(C) desc label E \'Category\', sum(C) \'Spent\'",1),"Nothing yet")'],
    ]}).execute()
    services.sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": [
        {"repeatCell": {"range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1},
                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}}, "fields": "userEnteredFormat.textFormat.bold"}},
        {"repeatCell": {"range": {"sheetId": gid, "startColumnIndex": 2, "endColumnIndex": 3, "startRowIndex": 1},
                        "cell": {"userEnteredFormat": {"numberFormat": {"type": "NUMBER", "pattern": "#,##0.00"}}},
                        "fields": "userEnteredFormat.numberFormat"}},
        {"repeatCell": {"range": {"sheetId": gid, "startColumnIndex": 0, "endColumnIndex": 1, "startRowIndex": 1},
                        "cell": {"userEnteredFormat": {"numberFormat": {"type": "DATE", "pattern": "yyyy-mm-dd"}}},
                        "fields": "userEnteredFormat.numberFormat"}},
    ]}).execute()
    _save(email, lambda d: d.update(sheet_id=sid))
    return sid


def append(services, email: str, rows: list[dict]) -> int:
    if not rows:
        return 0
    sid = ensure_sheet(services, email)
    values = [[r.get("date", ""), r.get("type", "Debit"), r.get("amount", 0), r.get("currency", "NGN"), r.get("category", "Other"),
               r.get("description", ""), r.get("bank", ""), r.get("balance", ""), r.get("source", "Chat"), r.get("ref", "")] for r in rows]
    services.sheets.spreadsheets().values().append(spreadsheetId=sid, range="Transactions!A1", valueInputOption="USER_ENTERED",
                                                   insertDataOption="INSERT_ROWS", body={"values": values}).execute()
    return len(values)


def _num(v) -> float:
    try:
        return float(str(v).replace(",", "").replace("₦", "").replace("NGN", "").strip() or 0)
    except ValueError:
        return 0.0


def rows(services, email: str) -> list[dict]:
    sid = ensure_sheet(services, email)
    vals = services.sheets.spreadsheets().values().get(spreadsheetId=sid, range="Transactions!A2:J",
                                                       valueRenderOption="FORMATTED_VALUE").execute().get("values", [])
    out = []
    for v in vals:
        v = v + [""] * (10 - len(v))
        try:
            d = date.fromisoformat(str(v[0])[:10])
        except ValueError:
            continue
        out.append({"date": d, "type": (v[1] or "Debit").title(), "amount": _num(v[2]), "currency": v[3] or "NGN",
                    "category": v[4] or "Other", "description": v[5], "bank": v[6]})
    return out


# ---------------------------------------------------------------- reading bank alerts
def _llm_json(system: str, payload) -> dict:
    from langchain_core.messages import HumanMessage, SystemMessage

    from zola_agent import _extract_json, message_text

    msgs = [SystemMessage(content=system), HumanMessage(content=json.dumps(payload, ensure_ascii=False))]
    last = None
    for model in zola_llm.models_for("triage"):
        try:
            reply = zola_llm.chat_model(model, max_tokens=2500, temperature=0).invoke(msgs)
            return _extract_json(message_text(reply.content))
        except Exception as e:
            last = e
            if not (zola_llm.is_rate_limit(e) or zola_llm.is_model_unavailable(e) or isinstance(e, ValueError)):
                raise
    raise last


EXTRACT_PROMPT = (
    "You read bank and payment alert emails (Nigerian banks and fintechs like GTBank, Access, Zenith, UBA, First Bank, "
    "Kuda, Opay, Moniepoint, PalmPay, as well as card and international ones) and pull out the transaction.\n"
    "Return JSON: {\"items\": [{\"id\": ..., \"is_transaction\": true/false, \"type\": \"Debit\" or \"Credit\", "
    "\"amount\": number, \"currency\": \"NGN\", \"date\": \"YYYY-MM-DD\", \"description\": short narration in plain words "
    "(who or what it was for), \"bank\": bank name and last 4 digits if shown, \"balance\": number or null, "
    "\"category\": one of " + json.dumps(CATEGORIES) + "}]}\n"
    "is_transaction is false for marketing, OTPs, statements, login alerts and failed or reversed transactions. "
    "Money received is Credit with category Income unless it's clearly a refund or a transfer from the user's own account. "
    "Amounts are plain numbers without commas or currency signs."
)


def _body_text(services, msg_id: str) -> tuple[dict, str]:
    from zola_agent import _gmail_body, _headers

    m = services.gmail.users().messages().get(userId="me", id=msg_id, format="full").execute()
    h = _headers(m)
    body = (_gmail_body(m.get("payload", {})) or m.get("snippet", ""))[:2500]
    return m, f"From: {h.get('from', '')}\nSubject: {h.get('subject', '')}\nDate: {h.get('date', '')}\n\n{body}"


def scan(services, email: str, days: int = 3, max_messages: int = 60) -> dict:
    """Log new bank alerts from Gmail. Returns {"added": n, "checked": n, "rows": [...]}."""
    st = state(email)
    seen = set(st.get("seen", []))
    res = services.gmail.users().messages().list(userId="me", q=f"newer_than:{max(1, int(days))}d {ALERT_QUERY}",
                                                 maxResults=max_messages).execute()
    new_ids = [m["id"] for m in res.get("messages", []) if m["id"] not in seen]
    added_rows = []
    for i in range(0, len(new_ids), 8):
        batch = new_ids[i:i + 8]
        items = []
        for mid in batch:
            try:
                _, text = _body_text(services, mid)
                items.append({"id": mid, "email": text})
            except Exception as e:
                print(f"[Money] couldn't read {mid}: {e}")
        if not items:
            continue
        data = _llm_json(EXTRACT_PROMPT, items)
        valid = {it["id"] for it in items}
        for it in data.get("items", []):
            if not isinstance(it, dict) or it.get("id") not in valid or not it.get("is_transaction"):
                continue
            amount = _num(it.get("amount"))
            if amount <= 0:
                continue
            kind = "Credit" if str(it.get("type", "")).lower().startswith("c") else "Debit"
            cat = it.get("category") if it.get("category") in CATEGORIES else ("Income" if kind == "Credit" else "Other")
            added_rows.append({"date": str(it.get("date") or date.today().isoformat())[:10], "type": kind, "amount": amount,
                               "currency": (it.get("currency") or "NGN")[:3].upper(), "category": cat,
                               "description": str(it.get("description") or "")[:120], "bank": str(it.get("bank") or "")[:60],
                               "balance": it.get("balance") if isinstance(it.get("balance"), (int, float)) else "",
                               "source": "Bank alert", "ref": it["id"]})
        seen.update(batch)
    append(services, email, sorted(added_rows, key=lambda r: r["date"]))

    def _upd(d):
        d["seen"] = (list(d.get("seen", [])) + [m for m in new_ids if m not in d.get("seen", [])])[-MAX_SEEN:]
        d["last_scan"] = datetime.now(timezone.utc).isoformat()
    _save(email, _upd)
    return {"added": len(added_rows), "checked": len(new_ids), "rows": added_rows}


# ---------------------------------------------------------------- summaries and budgets
def period_bounds(period: str, today: date) -> tuple[date, date, str]:
    p = (period or "this month").strip().lower()
    if p in ("today",):
        return today, today, "today"
    if p in ("yesterday",):
        y = today - timedelta(days=1)
        return y, y, "yesterday"
    if p in ("this week", "week"):
        start = today - timedelta(days=today.weekday())
        return start, today, "this week"
    if p in ("last week",):
        end = today - timedelta(days=today.weekday() + 1)
        return end - timedelta(days=6), end, "last week"
    if p in ("last month",):
        first = today.replace(day=1)
        end = first - timedelta(days=1)
        return end.replace(day=1), end, end.strftime("%B %Y")
    if p in ("this year", "year"):
        return today.replace(month=1, day=1), today, str(today.year)
    if p.startswith("last ") and p.endswith(" days"):
        n = int(p.split()[1])
        return today - timedelta(days=n - 1), today, f"the last {n} days"
    try:  # YYYY-MM
        y, m = int(p[:4]), int(p[5:7])
        start = date(y, m, 1)
        end = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
        return start, end, start.strftime("%B %Y")
    except (ValueError, IndexError):
        pass
    return today.replace(day=1), today, today.strftime("%B %Y")


def summary(all_rows: list[dict], period: str, today: date, category: str = "", budgets: dict | None = None) -> str:
    start, end, label = period_bounds(period, today)
    sel = [r for r in all_rows if start <= r["date"] <= end]
    if category:
        sel = [r for r in sel if category.lower() in r["category"].lower() or category.lower() in r["description"].lower()]
    spent = [r for r in sel if r["type"] == "Debit"]
    income = [r for r in sel if r["type"] == "Credit"]
    total_out, total_in = sum(r["amount"] for r in spent), sum(r["amount"] for r in income)
    by_cat = defaultdict(float)
    for r in spent:
        by_cat[r["category"]] += r["amount"]
    lines = [f"{label.capitalize()} ({start:%d %b} - {end:%d %b}){' - ' + category if category else ''}:",
             f"Spent ₦{total_out:,.0f} across {len(spent)} payments; received ₦{total_in:,.0f}."]
    if by_cat:
        lines.append("By category: " + "; ".join(f"{c} ₦{v:,.0f}" for c, v in sorted(by_cat.items(), key=lambda x: -x[1])))
    big = sorted(spent, key=lambda r: -r["amount"])[:5]
    if big:
        lines.append("Biggest: " + "; ".join(f"₦{r['amount']:,.0f} {r['description'] or r['category']} ({r['date']:%d %b})" for r in big))
    # the same length of time just before, for comparison
    span = (end - start).days + 1
    prev = [r for r in all_rows if start - timedelta(days=span) <= r["date"] < start and r["type"] == "Debit"
            and (not category or category.lower() in r["category"].lower())]
    if prev:
        p = sum(r["amount"] for r in prev)
        change = (total_out - p) / p * 100 if p else 0
        lines.append(f"The {span} days before: ₦{p:,.0f} ({'+' if change >= 0 else ''}{change:.0f}%).")
    if budgets and not category:
        month_start = today.replace(day=1)
        month = defaultdict(float)
        for r in all_rows:
            if r["type"] == "Debit" and r["date"] >= month_start:
                month[r["category"]] += r["amount"]
        b = [f"{c}: ₦{month.get(c, 0):,.0f} of ₦{v:,.0f}" for c, v in budgets.items()]
        if b:
            lines.append("Budgets this month: " + "; ".join(b))
    return "\n".join(lines)


def budget_alerts(email: str, all_rows: list[dict], today: date) -> list[str]:
    """Messages for budgets that just crossed 80% or 100% this month (each sent once)."""
    st = state(email)
    budgets = st.get("budgets") or {}
    if not budgets:
        return []
    month_start, key = today.replace(day=1), today.strftime("%Y-%m")
    spent = defaultdict(float)
    for r in all_rows:
        if r["type"] == "Debit" and r["date"] >= month_start:
            spent[r["category"]] += r["amount"]
    sent = set((st.get("budget_sent") or {}).get(key, []))
    out, marks = [], []
    for cat, limit in budgets.items():
        if limit <= 0:
            continue
        used = spent.get(cat, 0) / limit
        for level in (1.0, 0.8):
            mark = f"{cat}:{level}"
            if used >= level and mark not in sent:
                out.append(f"{cat}: ₦{spent[cat]:,.0f} spent of your ₦{limit:,.0f} budget this month"
                           + (" - you're over." if level == 1.0 else " (80%)."))
                marks += [f"{cat}:1.0", f"{cat}:0.8"] if level == 1.0 else [mark]
                break
    if marks:
        _save(email, lambda d: d.setdefault("budget_sent", {}).update({key: sorted(sent | set(marks))}))
    return out


def run_due(email: str, services, notify) -> None:
    """Called by the engine: log new alerts every half hour and warn about budgets."""
    st = state(email)
    if not st.get("enabled"):
        return
    last = st.get("last_scan")
    if last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(minutes=getattr(cfg, "MONEY_SCAN_MINUTES", 30)):
        return
    result = scan(services, email, days=2)
    if result["added"]:
        try:
            msgs = budget_alerts(email, rows(services, email), date.today())
            for m in msgs:
                notify(email, "Budget", m, "money")
        except Exception as e:
            print(f"[Money] budget check failed for {email}: {e}")
