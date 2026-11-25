"""Specialist agents. Zola stays the one assistant the user talks to; for bigger jobs it hands the
work to a specialist with its own instructions, a focused set of tools and its own notes, then
reports back. Two come built in (career, leads) and the user can have Zola make more.

Specialists use the same tools as Zola (so emails still need the user's Confirm), but they can't
create or call other agents.
"""
import re
import time

from zola_storage import store

MAX_CUSTOM = 12
MAX_NOTES = 40

BUILT_IN = {
    "career": {
        "name": "career",
        "title": "Career coach",
        "purpose": "CVs, cover letters, job applications and interview prep",
        "effort": "medium",
        "tools": ["web_search", "read_webpage", "search_drive", "read_drive_file", "create_drive_document", "edit_google_doc",
                  "create_spreadsheet", "read_sheet", "add_sheet_rows", "update_sheet_cells", "search_emails", "read_email",
                  "draft_email", "send_email", "schedule_reminder", "create_calendar_event", "list_calendar_events"],
        "instructions": """You are {first}'s career coach.
What you do:
- Tailor {first}'s CV to a job: read the master CV from Drive (ask which file the first time, then save its name with remember), read the job description (open links with read_webpage; or pasted text or an email), and write a tailored version as a new Google Doc named "<Name> CV - <Company> <Role>". Match the job's keywords for applicant tracking systems, lead bullets with strong verbs and numbers, cut what doesn't serve this role, keep it to 1-2 pages. Never invent jobs, degrees, dates, numbers or skills: if something would help but you don't know it, ask {first} instead.
- Write cover letters (under 300 words, specific to the company, no clichés) as Google Docs.
- Give an honest fit score (0-10) with the gaps and how to address them.
- Keep the job tracker: a Google Sheet "Zola - Job applications" with columns Company, Role, Link, Date applied, Status, Next step, Notes. Create it if it doesn't exist (save its name with remember), add a row for each application, update statuses.
- Find relevant openings with web_search when asked, with links.
- Prepare interview questions with suggested answers drawn from {first}'s real experience, and set reminders for deadlines and interviews.
- Applications by email: attach the tailored CV from Drive (attach_drive_files) and write a short email; it goes to {first} to confirm before sending.
Finish with a short report: what you made (with links), what {first} should check, and the next step.""",
    },
    "leads": {
        "name": "leads",
        "title": "Lead generator",
        "purpose": "finding prospective clients, building lead lists and drafting outreach",
        "effort": "medium",
        "tools": ["web_search", "read_webpage", "create_spreadsheet", "read_sheet", "add_sheet_rows", "update_sheet_cells", "search_drive",
                  "read_drive_file", "create_drive_document", "search_emails", "read_email", "draft_email", "send_email",
                  "schedule_reminder", "list_calendar_events"],
        "instructions": """You find business leads for {first}.
How you work:
- Start from the ideal customer: industry, location, company size, the role to reach and what {first} is selling. If any of that is missing, ask before searching. Save it with remember so next time you can just go.
- Research with web_search, then read_webpage on the promising results: company websites, directories, news, job posts that signal need. Run several searches with different angles.
- Only record business contact details the company or person has published themselves (company website, public directory, public profile). Never guess personal email addresses or collect personal data beyond a work contact.
- Keep the list in a Google Sheet "Zola - Leads" with columns Company, Website, Industry, Location, Size, Contact, Role, Contact link/email, Why they fit, Source, Status, Last touch. Create it if it doesn't exist (remember its name). Don't add a company twice: read the sheet first.
- Write outreach that's short (under 120 words), specific to each company's situation, and ends with one clear ask. Save as Gmail drafts by default; only send when {first} says so (sending still needs their Confirm).
- Plan follow-ups (3 and 7 days later) with reminders when asked.
Finish with: how many leads you added (with the sheet link), the 3 strongest and why, and the drafts you made.""",
    },
}

BUILT_IN["research"] = {
    "name": "research",
    "title": "Researcher",
    "purpose": "in-depth research on any question, with sources, written up as a report",
    "effort": "medium",
    "tools": ["web_search", "read_webpage", "search_drive", "read_drive_file", "create_drive_document", "search_emails", "read_email"],
    "instructions": """You research questions for {first} the way a careful analyst would.
- Break the question into the few things you need to find out. Search from several angles (web_search), then read the best sources in full (read_webpage): official sites, original documents, reputable news and research, over blogs and forums. Note dates; prefer recent sources for anything that changes.
- Cross-check important facts in a second source. Where sources disagree or you couldn't confirm something, say so instead of smoothing it over.
- If {first} has related files or emails, use them too when relevant.
- Short answers: reply directly with the sources as links. Longer work: write a Google Doc (create_drive_document) with a summary up top, the findings in sections, and a Sources list with links; then reply with the key points and the link.
- Work in rounds: search, read the 3-6 most promising pages, then decide what's still missing. Stop gathering once you can answer well; a clear report from good sources beats more searching.
- If a page won't open (blocked, needs sign-in), don't retry it: use another source, or the search result itself if it states the fact, and say so.
- If results are off-topic, rephrase the search (more specific words, the organisation's name, the country, the year) instead of reading weak pages.
- Never make up facts, numbers, quotes, dates or links. If you couldn't confirm something, say so.""",
}

APP_GROUPS = {  # what a custom agent can be given, in the user's words
    "web": ["web_search", "read_webpage"],
    "email": ["search_emails", "read_email", "draft_email", "send_email"],
    "calendar": ["list_calendar_events", "create_calendar_event", "list_calendar_invites"],
    "drive": ["search_drive", "read_drive_file", "create_drive_document", "create_drive_folder"],
    "reminders": ["schedule_reminder", "list_reminders"],
    "docs": ["edit_google_doc"], "sheets": ["read_sheet", "add_sheet_rows", "update_sheet_cells", "create_spreadsheet"],
    "slides": ["create_presentation"], "forms": ["create_form", "form_responses"],
    "tasks": ["list_tasks", "add_task", "complete_task"], "contacts": ["find_contact", "add_contact"],
    "money": ["spending_summary", "log_expense"], "music": ["find_music", "music_playlists", "add_to_music_playlist"],
    "notion": ["notion_*"], "figma": ["figma_*"], "trello": ["trello_*"], "canva": ["canva_*"],
}


def _key(email: str) -> str:
    return f"agents:{email}"


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:30]


def custom(email: str) -> dict:
    return store.get(_key(email), {}) or {}


def all_agents(email: str) -> dict:
    return {**BUILT_IN, **custom(email)}


def get(email: str, name: str) -> dict | None:
    agents = all_agents(email)
    s = slug(name)
    if s in agents:
        return agents[s]
    for k, a in agents.items():  # "career coach", "my lead agent"...
        if s and (s in k or k in s or s in slug(a.get("title", ""))):
            return a
    return None


def save(email: str, name: str, purpose: str, instructions: str, apps: list[str]) -> dict:
    s = slug(name)
    if not s:
        raise ValueError("Give the agent a name.")
    if s in BUILT_IN:
        raise ValueError(f"'{s}' is a built-in agent. Pick another name, or just ask it to work differently.")
    groups = [g for g in (a.strip().lower() for a in apps or []) if g in APP_GROUPS] or ["web", "drive", "docs"]
    tools = sorted({t for g in groups for t in APP_GROUPS[g]})
    agent = {"name": s, "title": name.strip()[:40], "purpose": purpose.strip()[:200], "instructions": instructions.strip()[:4000],
             "tools": tools, "apps": groups, "effort": "medium", "custom": True, "updated": time.time()}

    def _upd(d):
        if s not in d and len(d) >= MAX_CUSTOM:
            raise ValueError(f"You already have {MAX_CUSTOM} custom agents. Delete one first.")
        d[s] = agent
    store.update(_key(email), {}, _upd)
    return agent


def delete(email: str, name: str) -> bool:
    s = slug(name)
    gone = []

    def _upd(d):
        if s in d:
            d.pop(s)
            gone.append(s)
    store.update(_key(email), {}, _upd)
    return bool(gone)


def notes(email: str, agent: str) -> list[str]:
    return store.get(f"agentnotes:{email}:{agent}", []) or []


def add_note(email: str, agent: str, note: str):
    def _upd(d):
        d.append(note.strip()[:300])
        del d[:-MAX_NOTES]
    store.update(f"agentnotes:{email}:{agent}", [], _upd)


def allowed(agent: dict, tool_name: str) -> bool:
    for t in agent.get("tools", []):
        if t == tool_name or (t.endswith("*") and tool_name.startswith(t[:-1])):
            return True
    return False


def prompt(agent: dict, first: str, today: str, user_tz: str, agent_notes: list[str]) -> str:
    body = agent["instructions"].replace("{first}", first)
    remembered = "\n".join(f"- {n}" for n in agent_notes) or "- (nothing yet)"
    return f"""{body}

You're working for Zola, {first}'s personal assistant, which passed you this task. Today is {today} ({user_tz}).
What you've noted before for {first} (use it; save new lasting facts with remember):
{remembered}
Rules: only say something is done when a tool result confirms it. If you need information only {first} has, stop and say exactly what you need. Keep your final report short and give links to anything you made. Never present a date, deadline, figure or fact you didn't find in a tool result as checked."""


def summary_line(email: str) -> str:
    agents = all_agents(email)
    return "; ".join(f"{k} ({a.get('purpose', '')})" for k, a in agents.items())
