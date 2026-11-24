"""Google Docs, Sheets, Slides, Forms, Tasks, Contacts and YouTube Music tools.

Each tool takes the names people actually use ("my budget sheet") as well as links and IDs.
`make(services, user_tz)` returns the tool functions; zola_agent wraps them.
"""
import re
import uuid
from datetime import date
from urllib.parse import parse_qs, urlparse

MIME = {
    "doc": "application/vnd.google-apps.document",
    "sheet": "application/vnd.google-apps.spreadsheet",
    "slides": "application/vnd.google-apps.presentation",
    "form": "application/vnd.google-apps.form",
}
_ID = re.compile(r"^[A-Za-z0-9_-]{20,}$")
_URL_ID = re.compile(r"/d/(?!e/)([A-Za-z0-9_-]{20,})")
MAX_ROWS = 200


def file_id(services, ref: str, kind: str) -> tuple[str, str]:
    """(id, name) from a link, an ID or words from the file's name."""
    ref = (ref or "").strip()
    if not ref:
        raise ValueError(f"Say which {kind} (its name or link).")
    if "forms/d/e/" in ref:
        raise ValueError("That's the link people fill in. Use the form's edit link (docs.google.com/forms/d/.../edit) or its name.")
    m = _URL_ID.search(ref)
    if m:
        return m.group(1), ""
    if ref.startswith("http"):
        q = parse_qs(urlparse(ref).query).get("id")
        if q:
            return q[0], ""
    if _ID.match(ref) and " " not in ref:
        return ref, ""
    safe = ref.replace("\\", "\\\\").replace("'", "\\'")
    res = services.drive.files().list(
        q=f"name contains '{safe}' and mimeType = '{MIME[kind]}' and trashed = false",
        orderBy="modifiedTime desc", pageSize=5, fields="files(id, name)",
    ).execute()
    files = res.get("files", [])
    if not files:
        raise ValueError(f"No Google {kind} called '{ref}' in Drive. Check the name or paste the link.")
    return files[0]["id"], files[0]["name"]


# ---------------------------------------------------------------- Docs formatting
def _doc_requests(text: str, at: int, lead: str = "") -> tuple[str, list]:
    """Plain text plus styling requests from simple markdown (# headings, - bullets; ** dropped).
    lead is "\n" when adding after existing text, so the new text starts its own paragraph."""
    lines, styles, bullets, pos = [], [], [], len(lead)
    for raw in (text or "").replace("\r\n", "\n").split("\n"):
        line, style, bullet = raw, None, False
        if raw.startswith("### "):
            line, style = raw[4:], "HEADING_3"
        elif raw.startswith("## "):
            line, style = raw[3:], "HEADING_2"
        elif raw.startswith("# "):
            line, style = raw[2:], "HEADING_1"
        elif re.match(r"^\s*[-*•] ", raw):
            line, bullet = re.sub(r"^\s*[-*•] ", "", raw), True
        line = line.replace("**", "")
        start, end = at + pos, at + pos + max(1, len(line))
        if style:
            styles.append((start, end, style))
        if bullet:
            bullets.append((start, end))
        lines.append(line)
        pos += len(line) + 1
    while lines and not lines[-1].strip():
        lines.pop()
    body = lead + "\n".join(lines)
    if len(body) <= len(lead):
        return body, []
    reqs = [{"insertText": {"location": {"index": at}, "text": body}}]
    # new text inherits the style around it, so reset it to normal first (not the paragraph before it)
    reqs.append({"updateParagraphStyle": {"range": {"startIndex": at + len(lead), "endIndex": at + len(body)},
                                          "paragraphStyle": {"namedStyleType": "NORMAL_TEXT"}, "fields": "namedStyleType"}})
    for s, e, st in styles:
        reqs.append({"updateParagraphStyle": {"range": {"startIndex": s, "endIndex": e},
                                              "paragraphStyle": {"namedStyleType": st}, "fields": "namedStyleType"}})
    for s, e in bullets:
        reqs.append({"createParagraphBullets": {"range": {"startIndex": s, "endIndex": e}, "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE"}})
    return body, reqs


def append_to_doc(services, doc_id: str, text: str) -> int:
    doc = services.docs.documents().get(documentId=doc_id, fields="body(content(endIndex))").execute()
    end = (doc.get("body", {}).get("content") or [{"endIndex": 2}])[-1]["endIndex"] - 1
    _, reqs = _doc_requests(text, max(1, end), "\n" if end > 1 else "")
    if reqs:
        services.docs.documents().batchUpdate(documentId=doc_id, body={"requests": reqs}).execute()
    return len(text)


def _due_date(value: str) -> str:
    """Google Tasks only keeps the date."""
    value = (value or "").strip()
    if not value:
        return ""
    d = date.fromisoformat(value[:10])
    return f"{d.isoformat()}T00:00:00.000Z"


def _cell(v) -> str:
    return "" if v is None else str(v)


def _table(rows: list[list]) -> str:
    return "\n".join("| " + " | ".join(_cell(c) for c in r) + " |" for r in rows)


def _video_id(ref: str) -> str:
    ref = (ref or "").strip()
    if re.match(r"^[A-Za-z0-9_-]{11}$", ref):
        return ref
    p = urlparse(ref)
    if "youtu" in p.netloc:
        if p.netloc.endswith("youtu.be"):
            return p.path.strip("/")[:11]
        v = parse_qs(p.query).get("v")
        if v:
            return v[0]
    return ""


def _artist(channel: str) -> str:
    return re.sub(r"\s*-\s*Topic$", "", channel or "").strip()


GROUPS = {
    "edit_google_doc": "docs", "read_sheet": "sheets", "add_sheet_rows": "sheets", "update_sheet_cells": "sheets",
    "create_spreadsheet": "sheets", "create_presentation": "slides", "create_form": "forms", "form_responses": "forms",
    "list_tasks": "tasks", "add_task": "tasks", "complete_task": "tasks", "find_contact": "contacts", "add_contact": "contacts",
    "find_music": "music", "music_playlists": "music", "add_to_music_playlist": "music",
}


def make(services, user_tz: str) -> list:

    # ================================================================ Docs
    def edit_google_doc(document: str, append_text: str = "", find: str = "", replace_with: str = "") -> str:
        """Edit a Google Doc (name, link or ID). append_text adds text at the end; '# ' and '## ' lines
        become headings and '- ' lines bullets. find + replace_with replaces every match.
        To read a doc use read_drive_file."""
        did, name = file_id(services, document, "doc")
        done = []
        if find:
            res = services.docs.documents().batchUpdate(documentId=did, body={"requests": [{"replaceAllText": {
                "containsText": {"text": find, "matchCase": False}, "replaceText": replace_with}}]}).execute()
            n = ((res.get("replies") or [{}])[0].get("replaceAllText") or {}).get("occurrencesChanged", 0)
            if not n:
                return f"NOT CHANGED: '{find}' wasn't found in the document."
            done.append(f"replaced {n} match{'es' if n != 1 else ''} of '{find}'")
        if append_text:
            append_to_doc(services, did, append_text)
            done.append("added the new text at the end")
        if not done:
            return "Nothing to do: give append_text, or find and replace_with."
        return f"Updated {name or 'the document'}: {', '.join(done)}. https://docs.google.com/document/d/{did}/edit"

    # ================================================================ Sheets
    def read_sheet(spreadsheet: str, cell_range: str = "") -> str:
        """Read a Google Sheet (name, link or ID). cell_range like 'Sheet1!A1:F50'; empty reads the
        first tab. Also lists the tab names."""
        sid, _ = file_id(services, spreadsheet, "sheet")
        meta = services.sheets.spreadsheets().get(spreadsheetId=sid, fields="properties.title,sheets.properties.title").execute()
        tabs = [s["properties"]["title"] for s in meta.get("sheets", [])]
        rng = cell_range or f"'{tabs[0]}'!A1:Z{MAX_ROWS}"
        values = services.sheets.spreadsheets().values().get(spreadsheetId=sid, range=rng).execute().get("values", [])
        head = f"{meta['properties']['title']} (tabs: {', '.join(tabs)})\nRange {rng}:"
        if not values:
            return head + "\n(empty)"
        more = f"\n...showing the first {MAX_ROWS} rows" if len(values) >= MAX_ROWS else ""
        return f"{head}\n{_table(values[:MAX_ROWS])}{more}"

    def add_sheet_rows(spreadsheet: str, rows: list[list[str]], tab: str = "") -> str:
        """Add rows to the bottom of a Google Sheet. rows is a list of rows, each a list of cell values
        in column order (match the header row - read the sheet first if unsure). Formulas like =SUM(B2:B9) work."""
        sid, name = file_id(services, spreadsheet, "sheet")
        if not tab:
            meta = services.sheets.spreadsheets().get(spreadsheetId=sid, fields="sheets.properties.title").execute()
            tab = meta["sheets"][0]["properties"]["title"]
        res = services.sheets.spreadsheets().values().append(
            spreadsheetId=sid, range=f"'{tab}'!A1", valueInputOption="USER_ENTERED", insertDataOption="INSERT_ROWS",
            body={"values": [[_cell(c) for c in r] for r in rows]},
        ).execute()
        where = (res.get("updates") or {}).get("updatedRange", tab)
        return f"Added {len(rows)} row{'s' if len(rows) != 1 else ''} to {name or 'the sheet'} ({where})."

    def update_sheet_cells(spreadsheet: str, cell_range: str, values: list[list[str]]) -> str:
        """Overwrite cells in a Google Sheet. cell_range like 'Sheet1!B4' or 'Budget!A2:C3'; values is a
        list of rows. Formulas work."""
        sid, name = file_id(services, spreadsheet, "sheet")
        res = services.sheets.spreadsheets().values().update(
            spreadsheetId=sid, range=cell_range, valueInputOption="USER_ENTERED",
            body={"values": [[_cell(c) for c in r] for r in values]},
        ).execute()
        return f"Updated {res.get('updatedCells', 0)} cell(s) in {name or 'the sheet'} ({res.get('updatedRange', cell_range)})."

    def create_spreadsheet(title: str, headers: list[str] | None = None, rows: list[list[str]] | None = None) -> str:
        """Create a new Google Sheet, optionally with a bold, frozen header row and starting rows."""
        ss = services.sheets.spreadsheets().create(body={"properties": {"title": title}},
                                                     fields="spreadsheetId,spreadsheetUrl,sheets.properties.sheetId").execute()
        sid = ss["spreadsheetId"]
        data = ([headers] if headers else []) + (rows or [])
        if data:
            services.sheets.spreadsheets().values().update(
                spreadsheetId=sid, range="A1", valueInputOption="USER_ENTERED",
                body={"values": [[_cell(c) for c in r] for r in data]}).execute()
        if headers:
            gid = ss["sheets"][0]["properties"]["sheetId"]
            services.sheets.spreadsheets().batchUpdate(spreadsheetId=sid, body={"requests": [
                {"repeatCell": {"range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1},
                                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}}, "fields": "userEnteredFormat.textFormat.bold"}},
                {"updateSheetProperties": {"properties": {"sheetId": gid, "gridProperties": {"frozenRowCount": 1}},
                                           "fields": "gridProperties.frozenRowCount"}},
            ]}).execute()
        return f"Created the sheet '{title}': {ss['spreadsheetUrl']}"

    # ================================================================ Slides
    def create_presentation(title: str, slides: list[dict], subtitle: str = "") -> str:
        """Create a Google Slides deck. slides is a list like [{"title": "Problem", "points": ["...", "..."]}].
        A title slide is added first. Speaker notes aren't supported."""
        pres = services.slides.presentations().create(body={"title": title}).execute()
        pid = pres["presentationId"]
        first = pres.get("slides", [{}])[0].get("objectId")
        reqs, bullets = [], []
        if first:
            reqs.append({"deleteObject": {"objectId": first}})

        def _ids():
            return "z" + uuid.uuid4().hex[:12], "z" + uuid.uuid4().hex[:12], "z" + uuid.uuid4().hex[:12]

        sid, t, b = _ids()
        reqs += [
            {"createSlide": {"objectId": sid, "slideLayoutReference": {"predefinedLayout": "TITLE"},
                             "placeholderIdMappings": [{"layoutPlaceholder": {"type": "CENTERED_TITLE"}, "objectId": t},
                                                       {"layoutPlaceholder": {"type": "SUBTITLE"}, "objectId": b}]}},
            {"insertText": {"objectId": t, "text": title}},
        ]
        if subtitle:
            reqs.append({"insertText": {"objectId": b, "text": subtitle}})
        for s in slides or []:
            sid, t, b = _ids()
            points = s.get("points") or ([s["body"]] if s.get("body") else [])
            reqs += [
                {"createSlide": {"objectId": sid, "slideLayoutReference": {"predefinedLayout": "TITLE_AND_BODY"},
                                 "placeholderIdMappings": [{"layoutPlaceholder": {"type": "TITLE"}, "objectId": t},
                                                           {"layoutPlaceholder": {"type": "BODY"}, "objectId": b}]}},
                {"insertText": {"objectId": t, "text": str(s.get("title") or " ")}},
            ]
            if points:
                reqs.append({"insertText": {"objectId": b, "text": "\n".join(str(p) for p in points)}})
                if s.get("points"):
                    bullets.append({"createParagraphBullets": {"objectId": b, "textRange": {"type": "ALL"},
                                                               "bulletPreset": "BULLET_DISC_CIRCLE_SQUARE"}})
        services.slides.presentations().batchUpdate(presentationId=pid, body={"requests": reqs + bullets}).execute()
        return f"Created the deck '{title}' with {len(slides or []) + 1} slides: https://docs.google.com/presentation/d/{pid}/edit"

    # ================================================================ Forms
    def create_form(title: str, questions: list[dict], description: str = "") -> str:
        """Create a Google Form that's open for responses. questions: [{"question": "Your name", "type": "short",
        "required": true}, {"question": "Which day?", "type": "choice", "options": ["Sat", "Sun"]}].
        type: short, paragraph, choice, checkboxes, dropdown, scale (1-5), date."""
        form = services.forms.forms().create(body={"info": {"title": title, "documentTitle": title}}).execute()
        fid = form["formId"]
        reqs = []
        if description:
            reqs.append({"updateFormInfo": {"info": {"description": description}, "updateMask": "description"}})
        kinds = {"choice": "RADIO", "checkboxes": "CHECKBOX", "checkbox": "CHECKBOX", "dropdown": "DROP_DOWN"}
        for i, q in enumerate(questions or []):
            kind = (q.get("type") or "short").lower()
            if kind in kinds:
                opts = [{"value": str(o)} for o in (q.get("options") or ["Option 1"])]
                body = {"choiceQuestion": {"type": kinds[kind], "options": opts}}
            elif kind == "paragraph":
                body = {"textQuestion": {"paragraph": True}}
            elif kind == "scale":
                body = {"scaleQuestion": {"low": 1, "high": int(q.get("high") or 5)}}
            elif kind == "date":
                body = {"dateQuestion": {}}
            else:
                body = {"textQuestion": {"paragraph": False}}
            reqs.append({"createItem": {"location": {"index": i}, "item": {
                "title": str(q.get("question") or f"Question {i + 1}"),
                "questionItem": {"question": {"required": bool(q.get("required")), **body}}}}})
        if reqs:
            services.forms.forms().batchUpdate(formId=fid, body={"requests": reqs}).execute()
        note = ""
        try:  # forms made through the API start unpublished
            from google.auth.transport.requests import AuthorizedSession

            r = AuthorizedSession(services.creds).post(
                f"https://forms.googleapis.com/v1/forms/{fid}:setPublishSettings",
                json={"publishSettings": {"publishState": {"isPublished": True, "isAcceptingResponses": True}}}, timeout=30)
            if r.status_code >= 400:
                note = " It may still be unpublished: open the edit link and click Publish."
        except Exception:
            note = " It may still be unpublished: open the edit link and click Publish."
        link = form.get("responderUri") or f"https://docs.google.com/forms/d/{fid}/viewform"
        return f"Created the form '{title}' with {len(questions or [])} questions.\nShare: {link}\nEdit: https://docs.google.com/forms/d/{fid}/edit{note}"

    def form_responses(form: str, limit: int = 30) -> str:
        """Summarise responses to a Google Form (name or edit link): totals for choice questions and the
        latest written answers."""
        fid, name = file_id(services, form, "form")
        f = services.forms.forms().get(formId=fid).execute()
        qs, choice = {}, set()
        for it in f.get("items", []):
            q = (it.get("questionItem") or {}).get("question") or {}
            if q.get("questionId"):
                qs[q["questionId"]] = it.get("title") or "Question"
                if "choiceQuestion" in q or "scaleQuestion" in q:
                    choice.add(q["questionId"])
        resps = services.forms.forms().responses().list(formId=fid).execute().get("responses", [])
        title = f.get("info", {}).get("title") or name or "Form"
        if not resps:
            return f"'{title}' has no responses yet."
        resps.sort(key=lambda r: r.get("lastSubmittedTime", ""), reverse=True)
        tallies = {q: {} for q in choice}
        for r in resps:
            for qid, ans in (r.get("answers") or {}).items():
                if qid in tallies:
                    for v in ((ans.get("textAnswers") or {}).get("answers") or []):
                        tallies[qid][v.get("value")] = tallies[qid].get(v.get("value"), 0) + 1
        out = [f"'{title}': {len(resps)} response{'s' if len(resps) != 1 else ''}."]
        for qid, counts in tallies.items():
            if counts:
                out.append(f"{qs[qid]}: " + ", ".join(f"{k} ({v})" for k, v in sorted(counts.items(), key=lambda x: -x[1])))
        out.append("Latest:")
        for r in resps[: max(1, min(int(limit), 100))]:
            parts = []
            for qid, ans in (r.get("answers") or {}).items():
                vals = [v.get("value", "") for v in ((ans.get("textAnswers") or {}).get("answers") or [])]
                if vals:
                    parts.append(f"{qs.get(qid, 'Q')}: {', '.join(vals)}")
            when = r.get("lastSubmittedTime", "")[:16].replace("T", " ")
            out.append(f"- {when} " + "; ".join(parts))
        return "\n".join(out)

    # ================================================================ Tasks
    def _lists(list_name: str = ""):
        lists = services.tasks.tasklists().list(maxResults=100).execute().get("items", [])
        if list_name:
            lists = [l for l in lists if list_name.lower() in l.get("title", "").lower()]
            if not lists:
                raise ValueError(f"No Google Tasks list called '{list_name}'.")
        return lists

    def list_tasks(include_completed: bool = False, list_name: str = "") -> str:
        """List Google Tasks (the to-dos in Gmail, Calendar and the Tasks app), with due dates."""
        out = []
        for l in _lists(list_name):
            items = services.tasks.tasks().list(tasklist=l["id"], showCompleted=include_completed, showHidden=include_completed,
                                                maxResults=100).execute().get("items", [])
            rows = []
            for t in items:
                due = f" (due {date.fromisoformat(t['due'][:10]).strftime('%a %d %b')})" if t.get("due") else ""
                done = " [done]" if t.get("status") == "completed" else ""
                rows.append(f"- {t.get('title') or '(untitled)'}{due}{done}")
            if rows:
                out.append(f"{l['title']}:\n" + "\n".join(rows))
        return "\n".join(out) or "No open tasks in Google Tasks."

    def add_task(title: str, due_date: str = "", notes: str = "", list_name: str = "") -> str:
        """Add a to-do to Google Tasks. due_date is YYYY-MM-DD (Google Tasks keeps the day, not the time;
        for a timed alert use schedule_reminder)."""
        l = _lists(list_name)[0] if list_name else {"id": "@default", "title": "My Tasks"}
        body = {"title": title}
        if notes:
            body["notes"] = notes
        if due_date:
            body["due"] = _due_date(due_date)
        services.tasks.tasks().insert(tasklist=l["id"], body=body).execute()
        when = f" due {date.fromisoformat(due_date[:10]).strftime('%a %d %b')}" if due_date else ""
        return f"Added '{title}' to {l['title']}{when}."

    def complete_task(which: str, delete: bool = False) -> str:
        """Tick off (or delete) a Google Task. which: words from its title."""
        w = which.lower().strip()
        for l in _lists():
            for t in services.tasks.tasks().list(tasklist=l["id"], showCompleted=False, maxResults=100).execute().get("items", []):
                if w and (w in (t.get("title") or "").lower() or w == t.get("id")):
                    if delete:
                        services.tasks.tasks().delete(tasklist=l["id"], task=t["id"]).execute()
                        return f"Deleted '{t['title']}'."
                    services.tasks.tasks().patch(tasklist=l["id"], task=t["id"], body={"status": "completed"}).execute()
                    return f"Marked '{t['title']}' as done."
        return f"NOT DONE: no open task matching '{which}'."

    # ================================================================ Contacts
    def find_contact(name: str) -> str:
        """Look up someone's email and phone in Google Contacts and people the user has emailed."""
        mask = "names,emailAddresses,phoneNumbers,organizations"
        people = services.people
        people.people().searchContacts(query="", readMask=mask).execute()  # Google asks for a warm-up call
        found = people.people().searchContacts(query=name, readMask=mask, pageSize=10).execute().get("results", [])
        try:
            if "https://www.googleapis.com/auth/contacts.other.readonly" in services.granted or not services.granted:
                found += people.otherContacts().search(query=name, readMask="names,emailAddresses,phoneNumbers",
                                                        pageSize=10).execute().get("results", [])
        except Exception:
            pass
        rows, seen = [], set()
        for r in found:
            p = r.get("person", {})
            nm = ((p.get("names") or [{}])[0]).get("displayName", "")
            emails = [e["value"] for e in p.get("emailAddresses", []) if e.get("value")]
            phones = [x["value"] for x in p.get("phoneNumbers", []) if x.get("value")]
            org = ((p.get("organizations") or [{}])[0]).get("name", "")
            key = (nm, tuple(emails))
            if key in seen or not (nm or emails):
                continue
            seen.add(key)
            rows.append(f"- {nm or '(no name)'}{' at ' + org if org else ''}: {', '.join(emails) or 'no email'}"
                        f"{'; ' + ', '.join(phones) if phones else ''}")
        return "\n".join(rows[:10]) or f"No contact matching '{name}'."

    def add_contact(name: str, email: str = "", phone: str = "", company: str = "", notes: str = "") -> str:
        """Save a new person to Google Contacts."""
        first, _, last = name.strip().partition(" ")
        body = {"names": [{"givenName": first, "familyName": last}]}
        if email:
            body["emailAddresses"] = [{"value": email}]
        if phone:
            body["phoneNumbers"] = [{"value": phone}]
        if company:
            body["organizations"] = [{"name": company}]
        if notes:
            body["biographies"] = [{"value": notes, "contentType": "TEXT_PLAIN"}]
        services.people.people().createContact(body=body).execute()
        return f"Saved {name} to your Google Contacts."

    # ================================================================ YouTube Music
    def find_music(query: str, kind: str = "song") -> str:
        """Find songs (or playlists, kind='playlist') on YouTube Music. Returns links that open in the
        YouTube Music app. Zola can't press play on the phone itself - give the user the link."""
        yt = services.youtube
        args = {"part": "snippet", "q": query, "maxResults": 5}
        if kind == "playlist":
            args["type"] = "playlist"
        else:
            args.update(type="video", videoCategoryId="10")
        items = yt.search().list(**args).execute().get("items", [])
        rows = []
        for it in items:
            sn, ident = it.get("snippet", {}), it.get("id", {})
            if ident.get("videoId"):
                rows.append(f"- {sn.get('title')} by {_artist(sn.get('channelTitle'))}: https://music.youtube.com/watch?v={ident['videoId']}")
            elif ident.get("playlistId"):
                rows.append(f"- {sn.get('title')} ({_artist(sn.get('channelTitle'))}): https://music.youtube.com/playlist?list={ident['playlistId']}")
        return "\n".join(rows) or f"Nothing found for '{query}'."

    def music_playlists() -> str:
        """List the user's own YouTube Music playlists."""
        items = services.youtube.playlists().list(part="snippet,contentDetails", mine=True, maxResults=50).execute().get("items", [])
        return "\n".join(f"- {p['snippet']['title']} ({p.get('contentDetails', {}).get('itemCount', 0)} songs): "
                         f"https://music.youtube.com/playlist?list={p['id']}" for p in items) or "No playlists yet."

    def add_to_music_playlist(playlist: str, songs: list[str]) -> str:
        """Add songs to one of the user's YouTube Music playlists (made, private, if it doesn't exist).
        songs: song names like 'Essence Wizkid' or YouTube links."""
        yt = services.youtube
        mine = yt.playlists().list(part="snippet", mine=True, maxResults=50).execute().get("items", [])
        pl = next((p for p in mine if p["snippet"]["title"].lower() == playlist.lower()), None) \
            or next((p for p in mine if playlist.lower() in p["snippet"]["title"].lower()), None)
        made = ""
        if not pl:
            pl = yt.playlists().insert(part="snippet,status", body={"snippet": {"title": playlist},
                                                                   "status": {"privacyStatus": "private"}}).execute()
            made = " (new private playlist)"
        added, missed = [], []
        for song in songs[:25]:
            vid, label = _video_id(song), song
            if not vid:
                hits = yt.search().list(part="snippet", q=song, type="video", videoCategoryId="10", maxResults=1).execute().get("items", [])
                if not hits:
                    missed.append(song)
                    continue
                vid, label = hits[0]["id"]["videoId"], hits[0]["snippet"]["title"]
            yt.playlistItems().insert(part="snippet", body={"snippet": {
                "playlistId": pl["id"], "resourceId": {"kind": "youtube#video", "videoId": vid}}}).execute()
            added.append(label)
        msg = f"Added {len(added)} song{'s' if len(added) != 1 else ''} to {pl['snippet']['title']}{made}: {', '.join(added) or 'none'}."
        if missed:
            msg += f" Couldn't find: {', '.join(missed)}."
        return msg + f" https://music.youtube.com/playlist?list={pl['id']}"

    return [
        edit_google_doc, read_sheet, add_sheet_rows, update_sheet_cells, create_spreadsheet,
        create_presentation, create_form, form_responses,
        list_tasks, add_task, complete_task, find_contact, add_contact,
        find_music, music_playlists, add_to_music_playlist,
    ]
