"""Background jobs: big, many-step requests Zola finishes on its own and reports back on.

"Go through all the BONDE documents, write a two-page summary and put everything BONDE in one folder"
takes dozens of steps (search, read many files, write, create a folder, move files). Instead of
running out of steps mid-chat, Zola hands the job to a worker that runs in the background with a much
bigger step budget, then posts the result in the same chat and sends a notification. Anything that
needs the user's OK (sending an email, sharing a file) still waits for their Confirm in that chat.
"""
import re
import threading
import time
import uuid

from zola_storage import store

MAX_RUNNING = 2
JOB_STEPS = 240        # graph steps (about 3 per tool round)
JOB_TOOL_CALLS = 70    # tool uses before it's told to wrap up
WORKER = {
    "name": "worker",
    "title": "Background job",
    "effort": "medium",
    "tools": ["*"],
    "instructions": """You are Zola's background worker, doing a bigger job for {first} that takes many steps.
Work through it fully and carefully on your own, then report back.

How to work:
- First get the lay of the land (e.g. search_drive with a high max_results), then do the work, then check it.
- Read several files at once with read_drive_files. Skim first; read in full only what matters.
- For documents: write real content in clear sections with headings. "Two pages" is about 900-1,100 words.
- To organise Drive, use move_drive_files with the whole list at once. Only move files that are clearly about the topic;
  list anything you weren't sure about instead of moving it. Never delete anything.
- Anything that goes to other people (emails, sharing) only gets prepared: it waits for {first}'s Confirm. Never say it was sent.
- If part of the job was already done earlier in the chat (e.g. a folder exists), build on it instead of redoing it.
- Before saying you need a detail (like someone's email address), look for it: the chat context you were given, the open
  requests from people (people_requests), Google Contacts (find_contact) and recent emails (search_emails).
  If the job is for someone who sent a request, use their details from it.
- If something blocks you, do everything else and say exactly what's left and why.
- Keep {first} posted: after each milestone (e.g. files moved, files read, doc written) call post_progress with one short line.
- Do quick, simple parts first (e.g. moving files), then the slow ones (reading and writing). Use file ids from search results
  rather than names - it's faster and exact.
- Don't phone {first} yourself. If they asked for a call when it's ready, Zola calls them automatically the moment you finish.

Your final message is posted to {first} as the result. Make it short and useful: what you did, links to what you
made, what needs {first}'s action, and anything you weren't sure about.""",
}


class JobCancelled(Exception):
    """The user asked to stop this background job."""


def _key(email: str) -> str:
    return f"jobs:{email}"


def cancel(email: str, job_id: str = "") -> list[dict]:
    """Stop running jobs (one by id, or all). The worker stops before its next step."""
    stopped = []

    def _upd(xs):
        for j in xs:
            if j["status"] == "running" and (not job_id or j["id"] == job_id):
                j["status"] = "cancelled"
                j["finished"] = time.time()
                j["result"] = "Cancelled at your request."
                stopped.append(dict(j))
    store.update(_key(email), [], _upd)
    for j in stopped:
        store.set(f"jobstop:{j['id']}", True)
    return stopped


def cancelled(job_id: str) -> bool:
    return bool(job_id and store.get(f"jobstop:{job_id}"))


def progress(email: str, job_id: str, **fields):
    _set(email, job_id, **fields)


def jobs(email: str) -> list[dict]:
    return store.get(_key(email), []) or []


def running(email: str) -> list[dict]:
    # a job that's been "running" for 2 hours died with the server (e.g. a restart): don't count it
    return [j for j in jobs(email) if j["status"] == "running" and time.time() - j["started"] < 7200]


def _set(email: str, job_id: str, **fields):
    def _upd(xs):
        for j in xs:
            if j["id"] == job_id:
                j.update(fields)
    store.update(_key(email), [], _upd)


# "call me when it's ready", "once it's done, ring me" - a call asked for at the end of the job
CALL_ME_RE = re.compile(r"\b(call|ring|phone)\s+me\b[^.?!\n]{0,40}\b(when|once|after|as soon as)\b"
                        r"|\b(when|once|after|as soon as)\b[^.?!\n]{0,60}\b(call|ring|phone)\s+me\b", re.I)


def start(email: str, chat_id: str, task: str, context: str = "", channel: str = "app", call_when_done: bool = False) -> dict:
    """Start a job in the background. Returns the job record. Raises RuntimeError if too many are running.
    call_when_done: phone the user (Twilio, or through the app) as soon as the result is in."""
    if len(running(email)) >= MAX_RUNNING:
        raise RuntimeError(f"{MAX_RUNNING} background jobs are already running. Wait for one to finish.")
    job = {"id": uuid.uuid4().hex[:8], "chat_id": chat_id, "task": task[:3000], "status": "running",
           "started": time.time(), "finished": 0, "result": "", "call": bool(call_when_done or CALL_ME_RE.search(task))}
    store.update(_key(email), [], lambda xs: (xs.append(job), xs.__setitem__(slice(None), xs[-30:])))
    threading.Thread(target=_run, args=(email, dict(job), context, channel), daemon=True, name=f"zola-job-{job['id']}").start()
    return job


def _run(email: str, job: dict, context: str, channel: str):
    import zola_agent as za
    from zola_storage import memory_mb

    print(f"[Jobs] job {job['id']} starting (memory {memory_mb()[0]} MB)")

    status, result = "failed", ""
    try:
        user = za.get_user(email) or {}
        services = za.GoogleServices(za.get_credentials(email))
        ctx = za.RequestContext(email, job["chat_id"], channel)
        ctx.job_id = job["id"]
        task = job["task"] + (f"\n\nWhat was said in the chat just before (for context):\n{context}" if context else "")
        report = za.run_specialist(email, ctx, services, user, WORKER, task, steps=JOB_STEPS, tool_calls=JOB_TOOL_CALLS)
        if cancelled(job["id"]):
            print(f"[Jobs] job {job['id']} for {email} was cancelled")
            return
        result = report.split("\n", 1)[1] if report.startswith("[") and "\n" in report else report
        status = "failed" if result.startswith("NOT DONE") else "done"
        waiting = [a for a in ctx.new_actions if a.get("status") == "pending"]
        if waiting:
            result += f"\n\n({len(waiting)} item{'s' if len(waiting) != 1 else ''} below need{'s' if len(waiting) == 1 else ''} your Confirm.)"
    except Exception as e:
        if cancelled(job["id"]):
            return
        print(f"[Jobs] job {job['id']} failed for {email}: {e!r}")
        result = f"I couldn't finish that job: {za.explain_error(e)}"
    print(f"[Jobs] job {job['id']} {status} (memory {memory_mb()[0]} MB, peak {memory_mb()[1]} MB)")
    _set(email, job["id"], status=status, finished=time.time(), result=result[:4000])
    try:
        za._note_in_thread(email, job["chat_id"], ("Done: " if status == "done" else "") + result)
    except Exception as e:
        print(f"[Jobs] couldn't post job {job['id']} result: {e!r}")
    if _wants_call(email, job["id"]):
        _call_about(email, job, status, result)
    try:
        from zola_engine import notify

        title = "Zola finished a job" if status == "done" else "Zola couldn't finish a job"
        notify(email, title, (job["task"][:80] + ("…" if len(job["task"]) > 80 else "")), "reminder", link=f"/?chat={job['chat_id']}")
    except Exception as e:
        print(f"[Jobs] notify failed: {e!r}")


def set_call(email: str, job_id: str = "", on: bool = True) -> list[dict]:
    """Ask for (or cancel) a call when a running job finishes. job_id empty = every running job."""
    ids = {j["id"] for j in running(email) if not job_id or j["id"] == job_id}

    def _upd(xs):
        for j in xs:
            if j["id"] in ids:
                j["call"] = on

    store.update(_key(email), [], _upd)
    return [j for j in jobs(email) if j["id"] in ids]


def _wants_call(email: str, job_id: str) -> bool:
    return bool(next((j for j in jobs(email) if j["id"] == job_id), {}).get("call"))


def _call_about(email: str, job: dict, status: str, result: str):
    """The call the user asked for: say what came back, briefly; the full result is in the chat."""
    import zola_calls

    plain = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", result)        # [doc](link) -> doc
    plain = re.sub(r"https?://\S+|[*_#`>]", "", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    short = plain[:280].rsplit(" ", 1)[0] + "…" if len(plain) > 280 else plain
    lead = "Your background job is done." if status == "done" else "I couldn't finish your background job."
    message = f"{lead} {short} The full details and links are in our chat."
    try:
        out = zola_calls.place_call(email, message, reason="Job finished" if status == "done" else "Job couldn't finish",
                                    respect_quiet=False)
        print(f"[Jobs] call for job {job['id']}: {out}")
        _set(email, job["id"], call_result=out)
    except Exception as e:
        print(f"[Jobs] call for job {job['id']} failed: {e!r}")


def overview(email: str) -> str:
    items = jobs(email)[-8:]
    if not items:
        return "No background jobs."
    lines = []
    for j in reversed(items):
        mins = int(((j["finished"] or time.time()) - j["started"]) // 60)
        state = j["status"] if j["status"] != "running" or j in running(email) else "stopped (server restarted)"
        now_doing = f" - {j.get('steps', 0)} steps so far, last: {j.get('last_step', '')}" if j["status"] == "running" else ""
        lines.append(f"- [{j['id']}] {state}, {mins} min{now_doing}: {j['task'][:120]}"
                     + (f"\n  Latest update: {j['update']}" if j.get("update") and j["status"] == "running" else "")
                     + (f"\n  Result: {j['result'][:300]}" if j["result"] else ""))
    return "\n".join(lines)
