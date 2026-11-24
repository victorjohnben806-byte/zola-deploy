"""Apps outside Google: Notion, Figma, Trello (one key each, set on Render) and Canva
(each person connects their own account from Settings > Apps).

Tools return plain sentences. Failures start with "NOT DONE:" and say how to fix them.
"""
import base64
import hashlib
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlencode, urlparse

import requests

import zola_config as cfg
from zola_storage import store

TIMEOUT = 30


class AppError(Exception):
    """A failure that's safe and useful to show the user."""


def _request(app: str, method: str, url: str, fix_key: str, **kw):
    try:
        r = requests.request(method, url, timeout=TIMEOUT, **kw)
    except requests.RequestException as e:
        raise AppError(f"Couldn't reach {app} ({type(e).__name__}). Try again in a minute.")
    if r.status_code in (401, 403):
        raise AppError(f"{app} refused access. {fix_key}")
    if r.status_code == 404:
        raise AppError(f"{app} couldn't find that. If it exists, make sure Zola has access to it.")
    if r.status_code == 429:
        raise AppError(f"{app} says too many requests right now. Try again in a minute.")
    if r.status_code >= 400:
        try:
            detail = r.json().get("message") or r.text
        except ValueError:
            detail = r.text
        raise AppError(f"{app} said: {str(detail)[:250]}")
    if not r.content:
        return {}
    try:
        return r.json()
    except ValueError:
        return {"text": r.text}


def safe(fn):
    """Turn AppError into a clear NOT DONE message (other errors are handled by zola_agent)."""
    import functools

    @functools.wraps(fn)
    def wrapper(*a, **k):
        try:
            return fn(*a, **k)
        except AppError as e:
            return f"NOT DONE: {e}"
    return wrapper


# ====================================================================== Notion
NOTION = "https://api.notion.com/v1"
NOTION_VERSION = "2025-09-03"


def notion_configured() -> bool:
    return bool(os.getenv("NOTION_API_KEY") or cfg.NOTION_API_KEY)


def _notion(method: str, path: str, body: dict | None = None, params: dict | None = None):
    key = os.getenv("NOTION_API_KEY") or cfg.NOTION_API_KEY
    if not key:
        raise AppError("Notion isn't set up: NOTION_API_KEY is missing on Render.")
    return _request(
        "Notion", method, NOTION + path,
        "Check NOTION_API_KEY on Render, and in Notion open the page, click ... > Connections and add Zola.",
        headers={"Authorization": f"Bearer {key}", "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"},
        json=body, params=params,
    )


def _plain(rich) -> str:
    return "".join(t.get("plain_text") or (t.get("text") or {}).get("content", "") for t in (rich or []))


def _title_of(obj: dict) -> str:
    if obj.get("object") == "data_source" or obj.get("object") == "database":
        return _plain(obj.get("title")) or "Untitled database"
    for p in (obj.get("properties") or {}).values():
        if p.get("type") == "title":
            return _plain(p.get("title")) or "Untitled"
    return "Untitled"


def _notion_id(ref: str) -> str:
    """The page/database ID from a Notion link or a bare ID ("" if there isn't one)."""
    s = (ref or "").strip()
    if s.startswith("http"):
        s = urlparse(s).path.rstrip("/").split("/")[-1]  # .../Budget-Plan-<32 hex>; ignore ?v= view IDs
        m = re.search(r"([0-9a-f]{32})$", s, re.I) or re.search(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})$", s, re.I)
    else:
        m = re.fullmatch(r"([0-9a-f]{32})", s, re.I) or re.fullmatch(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})", s, re.I)
    if not m:
        return ""
    raw = m.group(1).replace("-", "").lower()
    return f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"


def _notion_find(ref: str, kind: str) -> dict:
    """kind: page or data_source. Accepts a link, an ID or words from the title."""
    nid = _notion_id(ref)
    if nid:
        if kind == "page":
            return _notion("GET", f"/pages/{nid}")
        try:
            return _notion("GET", f"/data_sources/{nid}")
        except AppError:
            db = _notion("GET", f"/databases/{nid}")  # a database link: use its first data source
            sources = db.get("data_sources") or []
            if not sources:
                raise AppError("That Notion database has no tables Zola can use.")
            return _notion("GET", f"/data_sources/{sources[0]['id']}")
    res = _notion("POST", "/search", {"query": ref, "page_size": 5, "filter": {"property": "object", "value": kind}})
    items = res.get("results") or []
    if not items:
        what = "page" if kind == "page" else "database"
        raise AppError(f"No Notion {what} called '{ref}' that Zola can see. In Notion, open it, click ... > "
                       "Connections and add Zola (sub-pages are included).")
    if kind == "data_source":
        return _notion("GET", f"/data_sources/{items[0]['id']}")
    return items[0]


def _blocks(text: str) -> list:
    out = []
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        if not raw.strip():
            continue
        kind, line, extra = "paragraph", raw, {}
        for prefix, k in (("### ", "heading_3"), ("## ", "heading_2"), ("# ", "heading_1")):
            if raw.startswith(prefix):
                kind, line = k, raw[len(prefix):]
                break
        else:
            m = re.match(r"^\s*(?:[-*•]\s+)?\[( |x|X)\]\s+(.*)", raw)
            if m:
                kind, line, extra = "to_do", m.group(2), {"checked": m.group(1).lower() == "x"}
            elif re.match(r"^\s*[-*•] ", raw):
                kind, line = "bulleted_list_item", re.sub(r"^\s*[-*•] ", "", raw)
            elif re.match(r"^\s*\d+[.)] ", raw):
                kind, line = "numbered_list_item", re.sub(r"^\s*\d+[.)] ", "", raw)
        line = line.replace("**", "")
        chunks = [line[i:i + 1900] for i in range(0, len(line), 1900)] or [""]
        out.append({"object": "block", "type": kind, kind: {"rich_text": [{"type": "text", "text": {"content": c}} for c in chunks], **extra}})
    return out


def _block_text(b: dict) -> str:
    t = b.get("type", "")
    data = b.get(t) or {}
    if t == "child_page":
        return f"[sub-page] {data.get('title', '')}"
    if t == "child_database":
        return f"[database] {data.get('title', '')}"
    text = _plain(data.get("rich_text"))
    return {"heading_1": "# ", "heading_2": "## ", "heading_3": "### ", "bulleted_list_item": "- ",
            "numbered_list_item": "1. ", "to_do": "[x] " if data.get("checked") else "[ ] ", "quote": "> "}.get(t, "") + text


def _prop_text(p: dict) -> str:
    t = p.get("type")
    v = p.get(t)
    if t in ("title", "rich_text"):
        return _plain(v)
    if t in ("select", "status"):
        return (v or {}).get("name", "")
    if t == "multi_select":
        return ", ".join(o.get("name", "") for o in v or [])
    if t == "date":
        return (v or {}).get("start", "") or ""
    if t == "checkbox":
        return "yes" if v else "no"
    if t == "people":
        return ", ".join(x.get("name", "") for x in v or [])
    if t in ("number", "url", "email", "phone_number"):
        return "" if v is None else str(v)
    if t == "formula":
        f = v or {}
        return str(f.get(f.get("type"), "") or "")
    return ""


def _prop_value(schema: dict, value):
    t = schema.get("type")
    s = "" if value is None else str(value)
    if t == "title":
        return {"title": [{"text": {"content": s}}]}
    if t == "rich_text":
        return {"rich_text": [{"text": {"content": s}}]}
    if t == "number":
        return {"number": float(str(value).replace(",", ""))}
    if t == "select":
        return {"select": {"name": s}}
    if t == "status":
        return {"status": {"name": s}}
    if t == "multi_select":
        items = value if isinstance(value, list) else [x.strip() for x in s.split(",") if x.strip()]
        return {"multi_select": [{"name": str(x)} for x in items]}
    if t == "date":
        return {"date": {"start": s}}
    if t == "checkbox":
        return {"checkbox": s.lower() in ("true", "yes", "1", "done", "checked")}
    if t in ("url", "email", "phone_number"):
        return {t: s}
    return None


def _match_props(schema: dict, values: dict) -> tuple[dict, list]:
    props, skipped = {}, []
    lower = {k.lower(): k for k in schema}
    for name, val in (values or {}).items():
        real = name if name in schema else lower.get(str(name).lower())
        if not real:
            skipped.append(name)
            continue
        v = _prop_value(schema[real], val)
        if v is None:
            skipped.append(name)
        else:
            props[real] = v
    return props, skipped


def notion_tools() -> list:
    @safe
    def notion_search(query: str = "") -> str:
        """Search the user's Notion pages and databases that are shared with Zola."""
        res = _notion("POST", "/search", {"query": query, "page_size": 15,
                                          "sort": {"direction": "descending", "timestamp": "last_edited_time"}})
        rows = [f"- {'[database] ' if r.get('object') == 'data_source' else ''}{_title_of(r)}: {r.get('url', '')} (id {r['id']})"
                for r in res.get("results", [])]
        return "\n".join(rows) or ("Nothing found. Zola only sees pages shared with it: in Notion open a page, "
                                   "click ... > Connections and add Zola.")

    @safe
    def notion_read(page_or_database: str, filter_text: str = "") -> str:
        """Read a Notion page (its text), or a database (its rows). Accepts a link or title words.
        filter_text keeps only database rows that contain those words."""
        nid = _notion_id(page_or_database)
        target = None
        if not nid:
            hits = _notion("POST", "/search", {"query": page_or_database, "page_size": 3}).get("results") or []
            if not hits:
                raise AppError(f"No Notion page or database called '{page_or_database}' that Zola can see.")
            target = hits[0]
            nid = target["id"]
        if (target or {}).get("object") != "page":
            try:
                ds = _notion_find(nid, "data_source")
                q = _notion("POST", f"/data_sources/{ds['id']}/query", {"page_size": 100})
                rows = []
                for r in q.get("results", []):
                    vals = {k: _prop_text(v) for k, v in (r.get("properties") or {}).items()}
                    line = "; ".join(f"{k}: {v}" for k, v in vals.items() if v)
                    if filter_text and filter_text.lower() not in line.lower():
                        continue
                    rows.append(f"- {line} (id {r['id']})")
                cols = ", ".join(f"{k} ({v.get('type')})" for k, v in (ds.get("properties") or {}).items())
                return (f"Database '{_title_of(ds)}' - columns: {cols}\n" + ("\n".join(rows[:60]) or "No matching rows.")
                        + ("\n...more rows not shown" if len(rows) > 60 else ""))
            except AppError:
                if target is not None:
                    raise
        page = target or _notion("GET", f"/pages/{nid}")
        kids = _notion("GET", f"/blocks/{nid}/children", params={"page_size": 100}).get("results", [])
        props = "; ".join(f"{k}: {_prop_text(v)}" for k, v in (page.get("properties") or {}).items()
                          if v.get("type") != "title" and _prop_text(v))
        body = "\n".join(t for t in (_block_text(b) for b in kids) if t.strip())
        return f"{_title_of(page)} {page.get('url', '')}\n{props + chr(10) if props else ''}{body or '(empty page)'}"

    @safe
    def notion_create_page(title: str, content: str = "", parent_page: str = "") -> str:
        """Create a Notion page. content uses simple markdown (# headings, - bullets, [ ] to-dos).
        parent_page: the page to put it under (title words or link); defaults to the user's chosen home page."""
        ref = parent_page or os.getenv("NOTION_PARENT_PAGE") or cfg.NOTION_PARENT_PAGE
        if not ref:
            raise AppError("Say which Notion page to put it under (Notion pages always live inside another page).")
        parent = _notion_find(ref, "page")
        blocks = _blocks(content)
        page = _notion("POST", "/pages", {"parent": {"page_id": parent["id"]},
                                          "properties": {"title": {"title": [{"text": {"content": title}}]}},
                                          "children": blocks[:100]})
        for i in range(100, len(blocks), 100):
            _notion("PATCH", f"/blocks/{page['id']}/children", {"children": blocks[i:i + 100]})
        return f"Created the Notion page '{title}' under '{_title_of(parent)}': {page.get('url')}"

    @safe
    def notion_append(page: str, content: str) -> str:
        """Add text to the end of a Notion page (simple markdown: # headings, - bullets, [ ] to-dos)."""
        p = _notion_find(page, "page")
        blocks = _blocks(content)
        for i in range(0, len(blocks), 100):
            _notion("PATCH", f"/blocks/{p['id']}/children", {"children": blocks[i:i + 100]})
        return f"Added {len(blocks)} block(s) to '{_title_of(p)}': {p.get('url')}"

    @safe
    def notion_add_row(database: str, values: dict) -> str:
        """Add a row to a Notion database. values maps column names to values, e.g.
        {"Name": "Call bank", "Status": "To do", "Due": "2026-11-28"}. Read the database first if unsure of columns."""
        ds = _notion_find(database, "data_source")
        props, skipped = _match_props(ds.get("properties") or {}, values)
        if not any(v.get("title") for v in props.values() if isinstance(v, dict)):
            raise AppError("Give the row a name (the database's title column).")
        page = _notion("POST", "/pages", {"parent": {"type": "data_source_id", "data_source_id": ds["id"]}, "properties": props})
        note = f" Skipped unknown columns: {', '.join(map(str, skipped))}." if skipped else ""
        return f"Added a row to '{_title_of(ds)}': {page.get('url')}.{note}"

    @safe
    def notion_update_row(row: str, values: dict) -> str:
        """Change columns of a Notion database row or page properties (e.g. {"Status": "Done"}).
        row: its link, ID, or title words."""
        p = _notion_find(row, "page")
        parent = p.get("parent") or {}
        ds_id = parent.get("data_source_id")
        schema = _notion("GET", f"/data_sources/{ds_id}").get("properties") if ds_id else \
            {k: {"type": v.get("type")} for k, v in (p.get("properties") or {}).items()}
        props, skipped = _match_props(schema or {}, values)
        if not props:
            raise AppError("None of those columns exist on that row.")
        _notion("PATCH", f"/pages/{p['id']}", {"properties": props})
        note = f" Skipped unknown columns: {', '.join(map(str, skipped))}." if skipped else ""
        return f"Updated '{_title_of(p)}'.{note}"

    return [notion_search, notion_read, notion_create_page, notion_append, notion_add_row, notion_update_row]


# ====================================================================== Figma
FIGMA = "https://api.figma.com/v1"
_FIGMA_KEY = re.compile(r"figma\.com/(?:file|design|proto|board|slides|make)/([A-Za-z0-9]{10,})")


def figma_configured() -> bool:
    return bool(os.getenv("FIGMA_TOKEN") or cfg.FIGMA_TOKEN)


def _figma(method: str, path: str, **kw):
    token = os.getenv("FIGMA_TOKEN") or cfg.FIGMA_TOKEN
    if not token:
        raise AppError("Figma isn't set up: FIGMA_TOKEN is missing on Render.")
    return _request("Figma", method, FIGMA + path,
                    "Figma tokens expire after at most 90 days: make a new one in Figma > Settings > Security and update FIGMA_TOKEN on Render.",
                    headers={"X-Figma-Token": token}, **kw)


def _figma_key(ref: str) -> str:
    m = _FIGMA_KEY.search(ref or "")
    if m:
        return m.group(1)
    if re.match(r"^[A-Za-z0-9]{10,}$", (ref or "").strip()):
        return ref.strip()
    raise AppError("Paste the Figma file link (Share > Copy link). Figma doesn't let apps search files by name.")


def figma_tools() -> list:
    @safe
    def figma_files(project: str = "") -> str:
        """List Figma projects, or the files in one project (name words). Needs FIGMA_TEAM_ID on Render."""
        team = os.getenv("FIGMA_TEAM_ID") or cfg.FIGMA_TEAM_ID
        if not team:
            raise AppError("Zola needs FIGMA_TEAM_ID on Render to list files (it's the number after /team/ in "
                           "your Figma team's link). You can always paste a file link instead.")
        projects = _figma("GET", f"/teams/{team}/projects").get("projects", [])
        if not project:
            return "\n".join(f"- {p['name']} (id {p['id']})" for p in projects) or "No projects in this team."
        match = [p for p in projects if project.lower() in p["name"].lower()]
        if not match:
            raise AppError(f"No Figma project called '{project}'.")
        files = _figma("GET", f"/projects/{match[0]['id']}/files").get("files", [])
        return f"{match[0]['name']}:\n" + ("\n".join(
            f"- {f['name']} (edited {f.get('last_modified', '')[:10]}): https://www.figma.com/design/{f['key']}" for f in files) or "No files.")

    @safe
    def figma_file(file: str) -> str:
        """Overview of a Figma file (link): its pages and frames, and the latest comments."""
        key = _figma_key(file)
        data = _figma("GET", f"/files/{key}", params={"depth": 2})
        lines = [f"{data.get('name')} (edited {str(data.get('lastModified', ''))[:10]}) https://www.figma.com/design/{key}"]
        for page in (data.get("document") or {}).get("children", []):
            frames = [c.get("name") for c in page.get("children", []) if c.get("type") in ("FRAME", "SECTION", "COMPONENT", "COMPONENT_SET")]
            lines.append(f"Page '{page.get('name')}': {', '.join(frames[:40]) or 'no frames'}{' ...' if len(frames) > 40 else ''}")
        comments = _figma("GET", f"/files/{key}/comments").get("comments", [])
        open_c = [c for c in comments if not c.get("resolved_at")]
        if open_c:
            lines.append(f"{len(open_c)} open comment(s), latest:")
            for c in sorted(open_c, key=lambda c: c.get("created_at", ""), reverse=True)[:10]:
                lines.append(f"- {c.get('user', {}).get('handle', 'someone')} ({c.get('created_at', '')[:10]}): {c.get('message', '')[:300]}")
        return "\n".join(lines)

    @safe
    def figma_comment(file: str, message: str) -> str:
        """Post a comment on a Figma file (link). Collaborators on the file will see it."""
        key = _figma_key(file)
        _figma("POST", f"/files/{key}/comments", json={"message": message})
        return "Comment posted on the Figma file."

    @safe
    def figma_export(file: str, frame: str, image_format: str = "png") -> str:
        """Get a download link for a frame in a Figma file as png, jpg, svg or pdf. frame: its name."""
        key = _figma_key(file)
        data = _figma("GET", f"/files/{key}", params={"depth": 2})
        target = None
        for page in (data.get("document") or {}).get("children", []):
            for c in page.get("children", []):
                if frame.lower() == (c.get("name") or "").lower():
                    target = c
                    break
                if not target and frame.lower() in (c.get("name") or "").lower():
                    target = c
            if target and frame.lower() == (target.get("name") or "").lower():
                break
        if not target:
            raise AppError(f"No frame called '{frame}' in that file. figma_file lists the frames.")
        fmt = image_format.lower() if image_format.lower() in ("png", "jpg", "svg", "pdf") else "png"
        params = {"ids": target["id"], "format": fmt}
        if fmt in ("png", "jpg"):
            params["scale"] = 2
        url = (_figma("GET", f"/images/{key}", params=params).get("images") or {}).get(target["id"])
        if not url:
            raise AppError("Figma couldn't render that frame.")
        return f"'{target['name']}' as {fmt.upper()} (link works for 30 days): {url}"

    return [figma_files, figma_file, figma_comment, figma_export]


# ====================================================================== Trello
TRELLO = "https://api.trello.com/1"


def trello_configured() -> bool:
    return bool((os.getenv("TRELLO_API_KEY") or cfg.TRELLO_API_KEY) and (os.getenv("TRELLO_TOKEN") or cfg.TRELLO_TOKEN))


def _trello(method: str, path: str, params: dict | None = None):
    key, token = os.getenv("TRELLO_API_KEY") or cfg.TRELLO_API_KEY, os.getenv("TRELLO_TOKEN") or cfg.TRELLO_TOKEN
    if not (key and token):
        raise AppError("Trello isn't set up: TRELLO_API_KEY and TRELLO_TOKEN are needed on Render.")
    return _request("Trello", method, TRELLO + path,
                    "Check TRELLO_API_KEY and TRELLO_TOKEN on Render (make a new token if you revoked it).",
                    headers={"Authorization": f'OAuth oauth_consumer_key="{key}", oauth_token="{token}"', "Accept": "application/json"},
                    params=params)


def _pick(items: list, ref: str, what: str, field: str = "name") -> dict:
    ref_l = (ref or "").strip().lower()
    exact = [i for i in items if (i.get(field) or "").lower() == ref_l or i.get("id") == ref]
    part = [i for i in items if ref_l and ref_l in (i.get(field) or "").lower()]
    if exact or part:
        return (exact or part)[0]
    names = ", ".join(i.get(field, "") for i in items[:15])
    raise AppError(f"No {what} called '{ref}'. Options: {names or 'none'}.")


def _board(ref: str) -> dict:
    m = re.search(r"trello\.com/b/([A-Za-z0-9]+)", ref or "")
    if m:
        return _trello("GET", f"/boards/{m.group(1)}", {"fields": "name,url"})
    return _pick(_trello("GET", "/members/me/boards", {"filter": "open", "fields": "name,url"}), ref, "Trello board")


def _when(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).strftime("%a %d %b")
    except (ValueError, AttributeError):
        return ""


def trello_tools() -> list:
    @safe
    def trello_boards() -> str:
        """List the user's open Trello boards."""
        boards = _trello("GET", "/members/me/boards", {"filter": "open", "fields": "name,url"})
        return "\n".join(f"- {b['name']}: {b['url']}" for b in boards) or "No open boards."

    @safe
    def trello_cards(board: str, list_name: str = "") -> str:
        """Show the cards on a Trello board (name or link), grouped by list. list_name shows one list only."""
        b = _board(board)
        lists = _trello("GET", f"/boards/{b['id']}/lists", {"filter": "open", "fields": "name"})
        cards = _trello("GET", f"/boards/{b['id']}/cards", {"filter": "open", "fields": "name,due,dueComplete,idList,url,labels"})
        if list_name:
            lists = [_pick(lists, list_name, "list")]
        out = [f"{b['name']} {b.get('url', '')}"]
        for l in lists:
            rows = []
            for c in cards:
                if c["idList"] == l["id"]:
                    due = f" (due {_when(c['due'])}{', done' if c.get('dueComplete') else ''})" if c.get("due") else ""
                    labels = ", ".join(x.get("name") or x.get("color", "") for x in c.get("labels") or [])
                    rows.append(f"  - {c['name']}{due}{' [' + labels + ']' if labels else ''}")
            out.append(f"{l['name']}:" + ("\n" + "\n".join(rows) if rows else " (empty)"))
        return "\n".join(out)

    @safe
    def trello_add_card(board: str, list_name: str, title: str, due: str = "", description: str = "") -> str:
        """Add a card to a Trello list. due is ISO 8601 with offset (e.g. 2026-11-28T17:00:00+01:00)."""
        b = _board(board)
        l = _pick(_trello("GET", f"/boards/{b['id']}/lists", {"filter": "open", "fields": "name"}), list_name, "list")
        params = {"idList": l["id"], "name": title, "pos": "bottom"}
        if due:
            params["due"] = due
        if description:
            params["desc"] = description
        c = _trello("POST", "/cards", params)
        return f"Added '{title}' to {l['name']} on {b['name']}: {c.get('shortUrl') or c.get('url')}"

    @safe
    def trello_update_card(board: str, card: str, move_to_list: str = "", due: str = "", mark_done: bool = False,
                           comment: str = "", archive: bool = False) -> str:
        """Change a Trello card (name words): move it to another list, set a due date, mark the due date
        done, add a comment, or archive it."""
        b = _board(board)
        c = _pick(_trello("GET", f"/boards/{b['id']}/cards", {"filter": "open", "fields": "name,idList"}), card, "card")
        params, done = {}, []
        if move_to_list:
            l = _pick(_trello("GET", f"/boards/{b['id']}/lists", {"filter": "open", "fields": "name"}), move_to_list, "list")
            params["idList"] = l["id"]
            done.append(f"moved to {l['name']}")
        if due:
            params["due"] = due
            done.append(f"due {_when(due) or due}")
        if mark_done:
            params["dueComplete"] = "true"
            done.append("marked done")
        if archive:
            params["closed"] = "true"
            done.append("archived")
        if params:
            _trello("PUT", f"/cards/{c['id']}", params)
        if comment:
            _trello("POST", f"/cards/{c['id']}/actions/comments", {"text": comment})
            done.append("comment added")
        if not done:
            return "Nothing to change: say what to do with the card."
        return f"'{c['name']}': {', '.join(done)}."

    return [trello_boards, trello_cards, trello_add_card, trello_update_card]


# ====================================================================== Canva (per-user OAuth)
CANVA_API = "https://api.canva.com/rest/v1"
CANVA_AUTHORIZE = "https://www.canva.com/api/oauth/authorize"
_canva_lock = threading.Lock()  # Canva refresh tokens work once: never refresh twice at the same time


def canva_configured() -> bool:
    return bool((os.getenv("CANVA_CLIENT_ID") or cfg.CANVA_CLIENT_ID) and (os.getenv("CANVA_CLIENT_SECRET") or cfg.CANVA_CLIENT_SECRET))


def canva_connected(email: str) -> bool:
    return bool((store.get(f"canva:{email}") or {}).get("refresh_token"))


def canva_start(redirect_uri: str) -> tuple[str, str, str]:
    """Returns (url to send the user to, state, code_verifier)."""
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    q = {"code_challenge": challenge, "code_challenge_method": "S256", "scope": cfg.CANVA_SCOPES,
         "response_type": "code", "client_id": os.getenv("CANVA_CLIENT_ID") or cfg.CANVA_CLIENT_ID,
         "state": state, "redirect_uri": redirect_uri}
    return f"{CANVA_AUTHORIZE}?{urlencode(q)}", state, verifier


def _canva_token_call(data: dict) -> dict:
    cid = os.getenv("CANVA_CLIENT_ID") or cfg.CANVA_CLIENT_ID
    secret = os.getenv("CANVA_CLIENT_SECRET") or cfg.CANVA_CLIENT_SECRET
    basic = base64.b64encode(f"{cid}:{secret}".encode()).decode()
    return _request("Canva", "POST", f"{CANVA_API}/oauth/token",
                    "Check CANVA_CLIENT_ID and CANVA_CLIENT_SECRET on Render, then connect Canva again in Settings > Apps.",
                    headers={"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"}, data=data)


def _save_canva(email: str, tok: dict):
    store.set(f"canva:{email}", {"access_token": tok["access_token"], "refresh_token": tok.get("refresh_token", ""),
                                 "expires_at": time.time() + int(tok.get("expires_in", 3600)) - 60})


def canva_finish(email: str, code: str, verifier: str, redirect_uri: str):
    tok = _canva_token_call({"grant_type": "authorization_code", "code": code, "code_verifier": verifier, "redirect_uri": redirect_uri})
    _save_canva(email, tok)


def canva_disconnect(email: str):
    store.delete(f"canva:{email}")


def _canva_token(email: str) -> str:
    with _canva_lock:
        saved = store.get(f"canva:{email}") or {}
        if not saved.get("refresh_token"):
            raise AppError("Canva isn't connected yet. Tell the user to open Settings > Apps and tap Connect Canva.")
        if saved.get("access_token") and saved.get("expires_at", 0) > time.time():
            return saved["access_token"]
        try:
            tok = _canva_token_call({"grant_type": "refresh_token", "refresh_token": saved["refresh_token"]})
        except AppError:
            store.set(f"canva:{email}", {})
            raise AppError("Canva sign-in expired. Tell the user to open Settings > Apps and tap Connect Canva again.")
        _save_canva(email, tok)
        return tok["access_token"]


def _canva(email: str, method: str, path: str, **kw):
    token = _canva_token(email)
    return _request("Canva", method, CANVA_API + path, "Connect Canva again in Settings > Apps.",
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"}, **kw)


def _poll(email: str, path: str, tries: int = 20, wait: float = 2.0) -> dict:
    for _ in range(tries):
        job = _canva(email, "GET", path).get("job") or {}
        if job.get("status") != "in_progress":
            return job
        time.sleep(wait)
    return {"status": "in_progress"}


def _canva_design(email: str, ref: str) -> dict:
    m = re.search(r"canva\.com/design/([A-Za-z0-9_-]+)", ref or "")
    if m:
        return _canva(email, "GET", f"/designs/{m.group(1)}").get("design") or {}
    items = _canva(email, "GET", "/designs", params={"query": ref, "limit": 5}).get("items", [])
    if not items:
        raise AppError(f"No Canva design called '{ref}'.")
    return items[0]


def canva_tools(email: str) -> list:
    @safe
    def canva_designs(query: str = "") -> str:
        """Find the user's Canva designs by name (empty lists the most recent)."""
        params = {"limit": 15}
        if query:
            params["query"] = query
        else:
            params["sort_by"] = "modified_descending"
        items = _canva(email, "GET", "/designs", params=params).get("items", [])
        return "\n".join(f"- {d.get('title') or 'Untitled'} (edited {datetime.fromtimestamp(d.get('updated_at', 0), timezone.utc):%d %b}): "
                         f"{(d.get('urls') or {}).get('edit_url', '')}" for d in items) or "No Canva designs found."

    @safe
    def canva_create_design(title: str, kind: str = "presentation", width: int = 0, height: int = 0) -> str:
        """Create a blank Canva design to work on. kind: presentation, doc, whiteboard or email; or give
        width and height in pixels (e.g. 1080x1080 for an Instagram post, 1080x1920 for a story)."""
        if width and height:
            dtype = {"type": "custom", "width": int(width), "height": int(height)}
        else:
            dtype = {"type": "preset", "name": kind if kind in ("presentation", "doc", "whiteboard", "email") else "presentation"}
        d = _canva(email, "POST", "/designs", json={"type": "type_and_asset", "design_type": dtype, "title": title[:255]}).get("design") or {}
        return f"Created the Canva design '{title}'. Open it here (only you can use this link): {(d.get('urls') or {}).get('edit_url')}"

    @safe
    def canva_generate_design(brief: str, kind: str = "presentation", slide_titles: list[str] | None = None) -> str:
        """Have Canva's AI draft a presentation or doc from a brief (uses the user's Canva AI credits).
        slide_titles optionally sets the slide outline for presentations."""
        body = {"brief": brief[:5000], "design_type": {"type": "preset", "name": "doc" if kind == "doc" else "presentation"}}
        if slide_titles and kind != "doc":
            body["outline"] = {"sections": [{"title": str(t)[:255]} for t in slide_titles[:100]]}
        job = (_canva(email, "POST", "/generations", json=body).get("job") or {})
        if job.get("status") == "in_progress":
            job = _poll(email, f"/generations/{job['id']}", tries=45, wait=3)
        if job.get("status") == "success":
            d = (job.get("result") or {}).get("design") or {}
            return f"Canva drafted '{d.get('title') or 'your design'}': {(d.get('urls') or {}).get('edit_url')}"
        if job.get("status") == "in_progress":
            return "Canva is still working on it. It will appear in the user's Canva designs in a few minutes."
        raise AppError((job.get("error") or {}).get("message") or "Canva couldn't generate that design.")

    @safe
    def canva_export(design: str, file_format: str = "pdf") -> str:
        """Download a Canva design (name or link) as pdf, png, jpg, pptx, gif or mp4. Links last 24 hours."""
        d = _canva_design(email, design)
        fmt = file_format.lower() if file_format.lower() in ("pdf", "png", "jpg", "pptx", "gif", "mp4") else "pdf"
        job = _canva(email, "POST", "/exports", json={"design_id": d["id"], "format": {"type": fmt}}).get("job") or {}
        if job.get("status") == "in_progress":
            job = _poll(email, f"/exports/{job['id']}")
        if job.get("status") != "success":
            raise AppError((job.get("error") or {}).get("message") or "Canva is still exporting. Try again in a minute.")
        urls = job.get("urls") or []
        listed = "\n".join(f"- {u}" for u in urls[:10])
        return f"'{d.get('title') or 'Design'}' as {fmt.upper()} ({len(urls)} file{'s' if len(urls) != 1 else ''}, links last 24 hours):\n{listed}"

    return [canva_designs, canva_create_design, canva_generate_design, canva_export]


# ====================================================================== wiring
def tools_for(email: str) -> list:
    e = (email or "").lower()
    out = []
    owner = e in cfg.OWNER_EMAILS
    if owner and notion_configured():
        out += notion_tools()
    if owner and figma_configured():
        out += figma_tools()
    if owner and trello_configured():
        out += trello_tools()
    if canva_configured():
        out += canva_tools(e)
    return out


def status(email: str) -> list[dict]:
    """For Settings > Apps."""
    e = (email or "").lower()
    owner = e in cfg.OWNER_EMAILS

    def key_app(name, ok, how):
        if not ok:
            return {"app": name, "state": "off", "note": how}
        if not owner:
            return {"app": name, "state": "off", "note": "Only the account owner can use this."}
        return {"app": name, "state": "on", "note": "Connected"}

    return [
        key_app("Notion", notion_configured(), "Add NOTION_API_KEY on Render"),
        key_app("Figma", figma_configured(), "Add FIGMA_TOKEN on Render"),
        key_app("Trello", trello_configured(), "Add TRELLO_API_KEY and TRELLO_TOKEN on Render"),
        {"app": "Canva", "state": ("on" if canva_connected(e) else "connect") if canva_configured() else "off",
         "note": ("Connected" if canva_connected(e) else "Tap Connect to sign in to Canva") if canva_configured()
         else "Add CANVA_CLIENT_ID and CANVA_CLIENT_SECRET on Render"},
    ]


def connected_names(email: str) -> list[str]:
    return [s["app"] for s in status(email) if s["state"] == "on"]


def check_all() -> list[tuple[bool, str, str]]:
    """For /setup-check: (ok, label, note). Only checks apps that are set up."""
    rows = []
    if notion_configured():
        try:
            _notion("GET", "/users/me")
            rows.append((True, "Notion", "the key works (share pages with Zola in Notion: ... > Connections)"))
        except AppError as e:
            rows.append((False, "Notion", str(e)))
    else:
        rows.append((True, "Notion", "not set up (optional): add NOTION_API_KEY"))
    if figma_configured():
        try:
            me = _figma("GET", "/me")
            rows.append((True, "Figma", f"the token works ({me.get('handle', 'signed in')}). Tokens expire within 90 days."))
        except AppError as e:
            rows.append((False, "Figma", str(e)))
    else:
        rows.append((True, "Figma", "not set up (optional): add FIGMA_TOKEN"))
    if trello_configured():
        try:
            _trello("GET", "/members/me", {"fields": "username"})
            rows.append((True, "Trello", "the key and token work"))
        except AppError as e:
            rows.append((False, "Trello", str(e)))
    else:
        rows.append((True, "Trello", "not set up (optional): add TRELLO_API_KEY and TRELLO_TOKEN"))
    rows.append((True, "Canva", "ready: each person connects in Settings > Apps" if canva_configured()
                 else "not set up (optional): add CANVA_CLIENT_ID and CANVA_CLIENT_SECRET"))
    return rows


def redirect_host_ok(url: str) -> bool:
    return urlparse(url).scheme == "https" or urlparse(url).hostname in ("127.0.0.1", "localhost")
