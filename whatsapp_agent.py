"""Zola web server.

Run locally:   python whatsapp_agent.py
On Render:     gunicorn whatsapp_agent:app --workers 1 --threads 8 --timeout 180
(Keep ONE worker: the background reminder engine runs inside the web process.)
"""
import json
import queue
import sys
import threading
import os
import re
import time

# Write each log line straight away: under gunicorn Python holds them back and writes them in batches,
# so recent lines were missing from Render's logs (and lost when the server restarted).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(line_buffering=True)
    except Exception:
        pass
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from functools import wraps
from urllib.parse import quote

import requests
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

import zola_config as cfg

if not cfg.IS_PRODUCTION:
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")  # http://localhost only
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")

from flask import Response, send_from_directory  # noqa: E402

from zola_storage import (  # noqa: E402
    MAIN_CHAT_TITLE, add_notification, get_notification, get_token, get_user, main_chat_id, migrate_legacy_files, save_settings,
    save_token, store, touch_chat, update_user, user_settings,
)
import zola_agent as zagent  # noqa: E402
import zola_booking  # noqa: E402
import zola_requests  # noqa: E402
import zola_calls  # noqa: E402
import zola_face  # noqa: E402
import zola_push  # noqa: E402
import zola_routines  # noqa: E402
import zola_whatsapp  # noqa: E402
import zola_stt  # noqa: E402
import zola_voice  # noqa: E402
from zola_engine import start_engine  # noqa: E402

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(
    SECRET_KEY=cfg.flask_secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=cfg.IS_PRODUCTION,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    MAX_CONTENT_LENGTH=int(cfg.MAX_UPLOAD_MB * 1.4 * 1024 * 1024) + 512 * 1024,
)
ASSET_VERSION = str(int(time.time()))
CHAT_ID_RE = re.compile(r"^c[a-f0-9]{8,32}$")

migrate_legacy_files()
start_engine()


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' https://cdn.jsdelivr.net https://esm.sh; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' data: blob: https:; "
        "media-src 'self' blob: mediastream:; "
        # Deepgram (voice input), and Simli + its LiveKit video servers (talking face)
        "connect-src 'self' wss://api.deepgram.com wss://api.elevenlabs.io https://esm.sh https://*.simli.ai wss://*.simli.ai https://*.simli.com wss://*.simli.com "
        "https://*.livekit.cloud wss://*.livekit.cloud; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    )
    return resp


# ======================================================================
# Auth
# ======================================================================
def _redirect_uri():
    # Explicit setting wins; on Render, RENDER_EXTERNAL_URL is e.g. https://zola-deploy.onrender.com
    if os.getenv("OAUTH_REDIRECT_URI"):
        return os.environ["OAUTH_REDIRECT_URI"]
    if os.getenv("RENDER_EXTERNAL_URL"):
        return os.environ["RENDER_EXTERNAL_URL"].rstrip("/") + "/oauth2callback"
    return url_for("oauth2callback", _external=True)


@app.route("/login")
def login():
    try:
        flow = zagent.oauth_flow(_redirect_uri())
        authorization_url, state = flow.authorization_url(
            access_type="offline", prompt="consent", include_granted_scopes="true", code_challenge_method="S256"
        )
    except zagent.SetupError as e:
        print(f"[OAuth] Setup problem: {e}")
        return _auth_error("setup", str(e))
    except Exception as e:
        import traceback

        traceback.print_exc()
        return _auth_error("setup", f"Couldn't start Google sign-in ({type(e).__name__}: {str(e)[:200]}). Open /setup-check for details.")
    session["oauth_state"] = state
    session["code_verifier"] = flow.code_verifier
    return redirect(authorization_url)


def _auth_error(code, detail=""):
    session.pop("oauth_state", None)
    session.pop("code_verifier", None)
    return redirect(f"/?auth_error={quote(code)}" + (f"&detail={quote(detail[:400])}" if detail else ""))


@app.route("/oauth2callback")
def oauth2callback():
    if request.args.get("error"):
        return _auth_error("denied")
    state = session.get("oauth_state")
    if not state or state != request.args.get("state"):
        return _auth_error("expired")
    try:
        flow = zagent.oauth_flow(_redirect_uri(), state=state)
        if session.get("code_verifier"):
            flow.code_verifier = session["code_verifier"]
        flow.fetch_token(authorization_response=request.url)
        creds = flow.credentials
        profile = zagent.fetch_google_profile(creds)
    except zagent.SetupError as e:
        return _auth_error("setup", str(e))
    except Exception as e:
        import traceback

        traceback.print_exc()
        text = str(e)
        if "invalid_client" in text or "unauthorized_client" in text:
            detail = ("Google rejected Zola's client secret. Paste the JSON from your newest Google download into "
                      "GOOGLE_CLIENT_SECRETS_JSON on Render (resetting the secret makes older copies stop working).")
        elif "redirect_uri_mismatch" in text:
            detail = f"Google doesn't recognise this sign-in address. Add {_redirect_uri()} under Authorized redirect URIs in Google Cloud Console."
        else:
            detail = f"Google sign-in didn't complete ({type(e).__name__}: {text[:200]})."
        return _auth_error("failed", detail)

    email = profile["email"]
    if not email:
        return _auth_error("failed", "Google didn't share your email address. Sign in again and keep the email permission ticked.")
    if cfg.ALLOWED_EMAILS and email not in cfg.ALLOWED_EMAILS:
        return _auth_error("not_allowed")

    try:
        token = json.loads(creds.to_json())
        try:  # what the user actually ticked on Google's screen (they can untick boxes)
            granted = (flow.oauth2session.token or {}).get("scope")
            if isinstance(granted, str):
                granted = granted.split()
            if isinstance(granted, list) and granted:
                token["granted_scopes"] = granted
        except Exception:
            pass
        save_token(email, token)
        update_user(email, lambda u: u.update({"name": profile["name"] or u.get("name", ""), "picture": profile["picture"], "last_login": time.time()}))
    except Exception as e:
        import traceback

        traceback.print_exc()
        return _auth_error("failed", f"Google said yes, but Zola couldn't save your sign-in to the database ({type(e).__name__}: {str(e)[:160]}). Open /setup-check and look at the DATABASE_URL lines.")

    after = session.get("after_login") or {}
    session.clear()
    session.permanent = True
    session["user_id"] = email
    session["google_at"] = time.time()  # just signed in with Google (renews Zola's Google access)
    if after.get("to") == "/app/link" and time.time() - float(after.get("at") or 0) < 900:
        return redirect("/app/link")  # signing in for the Android app: hand the session back to it
    return redirect("/")


@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


# ======================================================================
# Helpers
# ======================================================================
def _reauth_message(email: str, err: Exception) -> str:
    """Why Google signed Zola out, in plain words (the raw reason goes to the logs)."""
    reason = str(err)
    print(f"[Auth] Google sign-in for {email} needs renewing: {reason[:300]}")
    low = reason.lower()
    if "invalid_client" in low or "unauthorized_client" in low:
        return ("Google rejected Zola's app keys. Check GOOGLE_CLIENT_SECRETS_JSON on Render "
                "(they change if you made a new client secret), then sign in again.")
    if "invalid_grant" in low or "expired or revoked" in low:
        return ("Google signed Zola out. While Zola's Google Cloud app is in Testing mode, Google ends sign-ins "
                "every 7 days. Sign in again; publishing the app stops this.")
    return "Your Google access expired. Please sign in again."


def api(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        email = session.get("user_id")
        if not email:
            return jsonify(status="error", code="auth", message="Please sign in with Google."), 401
        if request.method != "GET" and request.headers.get("X-Requested-With") != "zola":
            return jsonify(status="error", message="Bad request."), 400
        try:
            return fn(email, *args, **kwargs)
        except zagent.NeedsReauth as e:
            return jsonify(status="error", code="reauth", message=_reauth_message(email, e)), 401
        except Exception as e:
            print(f"[API] {request.path} failed for {email}: {e!r}")
            import traceback

            traceback.print_exc()
            return jsonify(status="error", message=_friendly_error(e, email)), 500

    return wrapper


_SECRETISH = re.compile(r"(sk-[A-Za-z0-9_\-]{8,}|gsk_[A-Za-z0-9]{8,}|Bearer\s+\S+|[A-Za-z0-9_\-]{40,}|[\w.+-]+@[\w-]+\.[\w.]+)")


def _error_detail(e: Exception) -> str:
    """Short, key-free reason for the owner, so problems can be fixed without digging through logs."""
    msg = re.sub(r"\s+", " ", str(e)).strip()
    msg = _SECRETISH.sub("…", msg)
    return f"{type(e).__name__}: {msg[:220]}" if msg else type(e).__name__


def _friendly_error(e: Exception, email: str | None = None) -> str:
    text = f"{type(e).__name__} {e}".lower()
    if "rate limit" in text or "rate_limit" in text or "ratelimit" in text or "429" in text:
        return "Zola's AI provider is busy right now (rate limit). Please try again in a minute."
    if "credit balance" in text:
        return "Zola's Claude account is out of credit. Top it up at console.anthropic.com > Billing."
    if "authentication" in text or "invalid x-api-key" in text or "401" in text:
        return "Zola's AI key was rejected. Check ANTHROPIC_API_KEY (or GROQ_API_KEY) in the server settings."
    if "model" in text and ("not found" in text or "decommissioned" in text or "does not exist" in text):
        return "The AI model Zola is set to use isn't available. Check CLAUDE_MODEL / LLM_MODEL in the server settings."
    if ("operationalerror" in text or "interfaceerror" in text) and any(w in text for w in ("ssl", "eof", "connection", "server closed")):
        return "Zola lost its link to the database for a moment. Please send that again."
    if "overloaded" in text or "529" in text:
        return "Claude is overloaded right now. Please try again in a minute."
    if "prompt is too long" in text or "too many tokens" in text or "context length" in text or "request too large" in text:
        return "This chat has got too long for Zola to read in one go. Start a new chat and ask again."
    if "timeout" in text or "timed out" in text:
        return "Zola took too long to answer that. Please try again, or ask for a smaller piece at a time."
    base = "Something went wrong on Zola's side. Please try again."
    if email and email.lower() in {x.lower() for x in cfg.OWNER_EMAILS}:
        base += f" (Details for you: {_error_detail(e)})"
    return base


def _chats(email):
    return store.get(f"chats:{email}", []) or []


def _touch_chat(email, chat_id, first_message):
    return touch_chat(email, chat_id, first_message or "New chat")


def _first_name(user, email):
    return (user.get("name") or email.split("@")[0]).strip().split(" ")[0]


# ======================================================================
# Pages & API
# ======================================================================
@app.route("/")
def index():
    return render_template("index.html", v=ASSET_VERSION)


@app.route("/privacy")
def privacy_page():
    return render_template("legal.html", page="privacy", title="Privacy policy")


@app.route("/terms")
def terms_page():
    return render_template("legal.html", page="terms", title="Terms of service")


@app.route("/healthz")
def healthz():
    try:  # the uptime monitor's visit keeps Zola warm, not just awake
        zagent.warm_up()
    except Exception as e:
        print(f"[Warm] skipped: {e!r}")
    return "ok", 200


@app.route("/setup-check")
def setup_check():
    """Shows which settings are in place. Never shows secret values."""
    import platform

    lines = []

    def row(ok, name, note):
        lines.append(f"{'OK  ' if ok else 'FIX '} {name}: {note}")

    row(bool(os.getenv("FLASK_SECRET_KEY")), "FLASK_SECRET_KEY", "set" if os.getenv("FLASK_SECRET_KEY") else "missing")
    if cfg.USE_CLAUDE:
        row(True, "AI model", f"Claude ({cfg.LLM_MODEL}, effort {cfg.CLAUDE_EFFORT}) for chat and photos; "
            f"specialist agents: {cfg.AGENT_MODEL or cfg.LLM_MODEL}; "
            f"email screening: {cfg.LLM_TRIAGE_MODEL}; backup: {', '.join(cfg.LLM_FALLBACK_MODELS) or 'none (add GROQ_API_KEY for one)'}")
        try:
            import langchain_anthropic  # noqa: F401

            row(True, "langchain-anthropic", "installed")
        except ImportError:
            row(False, "langchain-anthropic", "not installed - make sure requirements.txt has langchain-anthropic, then redeploy")
        if getattr(cfg, "CLAUDE_WEB_SEARCH", False):
            if getattr(zagent, "_SERVER_SEARCH", {}).get("off"):
                row(False, "Web search", "Anthropic refused Claude's web search, so Zola is using the free search. Allow web search "
                    "for your organisation in the Claude Console, then redeploy (or set CLAUDE_WEB_SEARCH=0 to stop trying)")
            else:
                row(True, "Web search", f"Claude's own (up to {cfg.WEB_SEARCH_MAX_USES} searches per reply, {cfg.AGENT_WEB_SEARCH_MAX_USES} per agent step; "
                    "about $10 per 1,000 searches). If it isn't allowed in the Claude Console, Zola falls back to the free search")
        else:
            row(True, "Web search", "free search (set CLAUDE_WEB_SEARCH=1 for Claude's own, better results)")
        for setting, model in (("CLAUDE_MODEL", cfg.LLM_MODEL), ("AGENT_MODEL", cfg.AGENT_MODEL)):
            if not model or (setting == "AGENT_MODEL" and model == cfg.LLM_MODEL) or not model.startswith("claude"):
                continue
            try:  # free call: confirms the key works and the model name exists
                r = requests.get(f"https://api.anthropic.com/v1/models/{model}", timeout=15,
                                 headers={"x-api-key": cfg.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01"})
                if r.status_code == 200:
                    row(True, "ANTHROPIC_API_KEY" if setting == "CLAUDE_MODEL" else "AGENT_MODEL", f"works, and {model} is available")
                elif r.status_code in (401, 403):
                    row(False, "ANTHROPIC_API_KEY", "rejected - copy the key again from console.anthropic.com > API keys")
                    break
                elif r.status_code == 404:
                    row(False, setting, f"Anthropic doesn't know '{model}' - check the spelling")
                else:
                    row(False, "ANTHROPIC_API_KEY", f"Anthropic answered {r.status_code}")
            except Exception as e:
                row(False, "ANTHROPIC_API_KEY", f"couldn't reach Anthropic ({type(e).__name__})")
                break
    elif cfg.LLM_PROVIDER == "groq":
        row(bool(os.getenv("GROQ_API_KEY")), "GROQ_API_KEY", "set" if os.getenv("GROQ_API_KEY") else "missing - Zola can't think without it (or add ANTHROPIC_API_KEY to use Claude)")
    try:
        c = zagent.google_client_config()["web"]
        row(True, "GOOGLE_CLIENT_SECRETS_JSON", f"valid web client (id ending …{c['client_id'].split('.')[0][-6:]})")
        uris = c.get("redirect_uris") or []
        want = _redirect_uri()
        if uris and want not in uris:
            row(False, "Redirect URL", f"the downloaded JSON doesn't list {want}. Add it in Google Cloud Console, then download and paste the JSON again.")
    except zagent.SetupError as e:
        row(False, "GOOGLE_CLIENT_SECRETS_JSON", str(e))
    row(True, "Redirect URL to add in Google Cloud Console", _redirect_uri())
    if cfg.DATABASE_URL:
        from zola_storage import db_diagnose

        try:
            for ok, name, note in db_diagnose():
                row(ok, name, note)
        except Exception as e:
            row(False, "Database check", f"couldn't run ({type(e).__name__})")
        try:
            store.get("meta:legacy_migrated")
            row(True, "Database reading", "Zola can read its data")
        except Exception as e:
            row(False, "Database reading", f"fails ({type(e).__name__}: {str(e)[:160]})")
        try:
            store.update("meta:setup_check", {}, lambda v: v.update({"last": time.time()}))
            row(True, "Database saving", "Zola can save sign-ins and settings")
        except Exception as e:
            row(False, "Database saving", f"fails ({type(e).__name__}: {str(e)[:160]})")
    else:
        row(False, "DATABASE_URL", "not set - data is wiped on every redeploy")
    def _mask(e: str) -> str:
        # this page is public: never print full email addresses
        name, _, domain = e.partition("@")
        return f"{name[:1]}***@{domain}"

    row(True, "Allowed sign-ins", ", ".join(_mask(e) for e in sorted(cfg.ALLOWED_EMAILS)) if cfg.ALLOWED_EMAILS else "anyone with a Google account (who is a test user in Google Cloud)")
    import zola_meetings

    if zola_meetings.configured():
        ok, note = zola_meetings.check_key()
        row(ok, "Fireflies (meeting notetaker)", note)
        if cfg.FIREFLIES_OWNER_EMAILS:
            row(True, "Who can use the notetaker", ", ".join(_mask(e) for e in sorted(cfg.FIREFLIES_OWNER_EMAILS)))
        else:
            row(False, "Who can use the notetaker", "nobody yet: add FIREFLIES_OWNER_EMAILS with your email address")
    else:
        row(True, "Fireflies (meeting notetaker)", "not set up (optional): add FIREFLIES_API_KEY to let Zola send a notetaker into meetings")
    from zola_storage import memory_mb

    mem_now, mem_peak = memory_mb()
    if mem_now:
        limit = int(os.getenv("ZOLA_MEMORY_LIMIT_MB", "512"))
        row(mem_peak < limit * 0.85, "Memory", f"{mem_now} MB in use now, highest {mem_peak} MB since the last restart, of {limit} MB"
            + (" - close to the limit: Render restarts the service if it goes over. A bigger instance (2 GB) removes the risk."
               if mem_peak >= limit * 0.85 else ""))
    stt = zola_stt.providers()
    if not stt:
        row(True, "Voice input", "the browser's own speech recognition (add ELEVENLABS_API_KEY or DEEPGRAM_API_KEY for much better accuracy)")
    for n_, provider in enumerate(stt):
        label = {"elevenlabs": "ElevenLabs Scribe", "deepgram": "Deepgram"}[provider]
        try:
            zola_stt.eleven_token() if provider == "elevenlabs" else zola_stt.grant_token()
            row(True, "Voice input", f"{label} works" + (" (used first)" if n_ == 0 and len(stt) > 1 else " (backup)" if n_ else ""))
        except Exception as e:
            row(False, "Voice input", f"{label}: {e}" if isinstance(e, PermissionError) else f"{label} didn't answer ({type(e).__name__})")
    ok, note = zola_face.check()
    row(ok, "Talking face (Simli)", note)
    try:
        import zola_apps

        for ok, label, note in zola_apps.check_all():
            row(ok, label, note)
        if cfg.OWNER_EMAILS:
            row(True, "Who can use Notion, Figma, Trello", ", ".join(_mask(e) for e in sorted(cfg.OWNER_EMAILS)))
        elif any(c() for c in (zola_apps.notion_configured, zola_apps.figma_configured, zola_apps.trello_configured)):
            row(False, "Who can use Notion, Figma, Trello", "nobody yet: add ZOLA_OWNER_EMAILS with your email address")
        if zola_apps.canva_configured():
            row(True, "Canva redirect URL", f"{_canva_redirect()} (add this in the Canva Developer Portal > Authentication)")
    except Exception as e:
        row(False, "Other apps", f"couldn't check ({type(e).__name__})")
    row(True, "Python", platform.python_version())
    return Response("Zola setup check\n\n" + "\n".join(lines) + "\n", mimetype="text/plain")


@app.route("/sw.js")
def service_worker():
    # Served from the site root so it can show notifications for the whole app
    resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript", max_age=0)
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/manifest.webmanifest")
def manifest():
    return send_from_directory(app.static_folder, "manifest.webmanifest", mimetype="application/manifest+json")


@app.route("/api/me")
def api_me():
    email = session.get("user_id")
    if not email or not get_token(email):
        session.pop("user_id", None)
        return jsonify(authenticated=False)
    user = get_user(email)
    return jsonify(
        authenticated=True,
        email=email,
        name=user.get("name") or email,
        first_name=_first_name(user, email),
        picture=user.get("picture", ""),
        timezone=user.get("timezone") or cfg.DEFAULT_TIMEZONE,
        settings=user_settings(email, user),
        voice_input="cloud" if zola_stt.configured() else "browser",
        live_face=zola_face.allowed(email),
        ai_model=cfg.LLM_MODEL,
        money_tracking=bool(_money_on(email)),
        main_chat_id=main_chat_id(email),
    )


# ---------------------------------------------------------------- Settings > Apps
def _canva_redirect():
    if os.getenv("RENDER_EXTERNAL_URL"):
        return os.environ["RENDER_EXTERNAL_URL"].rstrip("/") + "/canva/callback"
    return url_for("canva_callback", _external=True)


@app.route("/api/connections")
@api
def api_connections(email):
    import zola_apps

    missing = zagent.missing_google(email)
    google = {"app": "Google", "state": "fix" if missing else "on",
              "note": ("Reconnect to turn on: " + ", ".join(missing)) if missing
              else "Gmail, Calendar, Drive, Docs, Sheets, Slides, Forms, Tasks, Contacts, YouTube Music"}
    return jsonify(status="ok", apps=[google] + zola_apps.status(email))


@app.route("/connect/canva")
def connect_canva():
    import zola_apps

    if not session.get("user_id"):
        return redirect("/")
    if not zola_apps.canva_configured():
        return redirect("/?app_error=" + quote("Canva isn't set up on the server yet (CANVA_CLIENT_ID and CANVA_CLIENT_SECRET)."))
    url, state, verifier = zola_apps.canva_start(_canva_redirect())
    session["canva_state"], session["canva_verifier"] = state, verifier
    return redirect(url)


@app.route("/canva/callback")
def canva_callback():
    import zola_apps

    email = session.get("user_id")
    state, verifier = session.pop("canva_state", None), session.pop("canva_verifier", None)
    if not email:
        return redirect("/")
    if request.args.get("error"):
        return redirect("/?app_error=" + quote("Canva wasn't connected (permission was declined)."))
    if not state or state != request.args.get("state") or not request.args.get("code"):
        return redirect("/?app_error=" + quote("The Canva sign-in expired. Try Connect Canva again."))
    try:
        zola_apps.canva_finish(email, request.args["code"], verifier, _canva_redirect())
    except Exception as e:
        print(f"[Canva] connect failed for {email}: {e!r}")
        return redirect("/?app_error=" + quote(f"Canva didn't connect: {str(e)[:200]}"))
    return redirect("/?connected=canva")


@app.route("/api/connections/canva", methods=["DELETE"])
@api
def disconnect_canva(email):
    import zola_apps

    zola_apps.canva_disconnect(email)
    return jsonify(status="ok")


@app.route("/api/settings", methods=["GET", "POST"])
@api
def api_settings(email):
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        changes = {}
        if data.get("email_alerts") in cfg.EMAIL_ALERT_MODES:
            changes["email_alerts"] = data["email_alerts"]
        if isinstance(data.get("alert_criteria"), str):
            changes["alert_criteria"] = data["alert_criteria"].strip()[:1000]
        if isinstance(data.get("voice"), str) and zola_voice.valid_voice(data["voice"]):
            changes["voice"] = data["voice"]
        if isinstance(data.get("phone"), str):
            phone = re.sub(r"[\s\-()]", "", data["phone"])
            if phone.startswith("0") and len(phone) == 11:  # Nigerian local format 080... -> +23480...
                phone = "+234" + phone[1:]
            if phone and not zola_calls.valid_phone(phone):
                return jsonify(status="error", message="Enter your number with country code, like +2348012345678."), 400
            changes["phone"] = phone
        for flag in ("call_urgent", "whatsapp_alerts"):
            if isinstance(data.get(flag), bool):
                changes[flag] = data[flag]
        for key in ("quiet_start", "quiet_end"):
            if isinstance(data.get(key), str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d|", data[key]):
                changes[key] = data[key]
        if isinstance(data.get("learn_memory"), bool):
            changes["learn_memory"] = data["learn_memory"]
        if data.get("live_look") in ("holo", "orb", "video"):
            changes["live_look"] = data["live_look"]
        if isinstance(data.get("face_id"), str):
            fid = data["face_id"].strip()
            if fid and not re.fullmatch(r"[A-Za-z0-9_-]{6,64}", fid):
                return jsonify(status="error", message="That doesn't look like a Simli face ID (copy it from app.simli.com)."), 400
            changes["face_id"] = fid
        if data.get("call_ring_on") in ("phone", "all"):
            changes["call_ring_on"] = data["call_ring_on"]
        if data.get("alert_sound") in ("on", "calls_only"):
            changes["alert_sound"] = data["alert_sound"]
        if data.get("call_sound") in ("phone", "zola"):
            changes["call_sound"] = data["call_sound"]
        if isinstance(data.get("nag_until_done"), bool):
            changes["nag_until_done"] = data["nag_until_done"]
        if data.get("nag_minutes") in (30, 60, 120, 180):
            changes["nag_minutes"] = data["nag_minutes"]
        if data.get("nag_urgent_minutes") in (15, 30, 60):
            changes["nag_urgent_minutes"] = data["nag_urgent_minutes"]
        if isinstance(data.get("voice_interrupt"), bool):
            changes["voice_interrupt"] = data["voice_interrupt"]
        if data.get("turn_pause") in ("fast", "balanced", "patient"):
            changes["turn_pause"] = data["turn_pause"]
        if isinstance(data.get("voice_words"), str):
            changes["voice_words"] = re.sub(r"[ \t]+", " ", data["voice_words"]).strip()[:600]
        if data.get("listen_lang") in ("", *cfg.LISTEN_LANGS):
            changes["listen_lang"] = data["listen_lang"]
        if "voice_rate" in data:
            try:
                changes["voice_rate"] = max(-30, min(30, int(data["voice_rate"])))
            except (TypeError, ValueError):
                pass
        settings = save_settings(email, changes)
    else:
        settings = user_settings(email)
    return jsonify(status="success", settings=settings, voices=zola_voice.voices(), listen_langs=cfg.LISTEN_LANGS,
                   capabilities={"calls": zola_calls.configured(), "whatsapp": zola_whatsapp.configured()})


@app.route("/api/contact/test", methods=["POST"])
@api
def api_contact_test(email):
    channel = (request.get_json(silent=True) or {}).get("channel")
    if channel == "call":
        msg = zola_calls.place_call(email, "This is a test call. Calls from me are working.", reason="Test", respect_quiet=False)
    elif channel == "whatsapp":
        msg = zola_whatsapp.send(email, "Test", "WhatsApp alerts from Zola are working.")
    else:
        return jsonify(status="error", message="channel must be call or whatsapp"), 400
    in_app = msg.startswith("Calling through the Zola app")
    ok = msg in ("Calling now.", "Sent on WhatsApp.") or in_app
    call_id = store.get(f"lastappcall:{email}", "") if in_app else ""
    return jsonify(status="success" if ok else "error", message=msg, app_call=call_id)


# ---------------------------------------------------------------- routines
@app.route("/api/routines", methods=["GET", "POST"])
@api
def api_routines(email):
    if request.method == "POST":
        d = request.get_json(silent=True) or {}
        try:
            zola_routines.create(email, d.get("title", ""), d.get("instruction", ""), d.get("time", ""),
                                 d.get("days", []), d.get("deliver", ["app"]))
        except ValueError as e:
            return jsonify(status="error", message=str(e)), 400
    items = [{**r, "schedule": zola_routines.describe(r)} for r in zola_routines.list_routines(email)]
    return jsonify(status="success", routines=items, templates=zola_routines.TEMPLATES)


@app.route("/api/routines/<routine_id>", methods=["POST", "DELETE"])
@api
def api_routine(email, routine_id):
    if request.method == "DELETE":
        zola_routines.delete(email, routine_id)
        return jsonify(status="success")
    try:
        r = zola_routines.update(email, routine_id, request.get_json(silent=True) or {})
    except (ValueError, KeyError) as e:
        return jsonify(status="error", message=str(e).strip("'")), 400
    return jsonify(status="success", routine={**r, "schedule": zola_routines.describe(r)})


@app.route("/api/routines/<routine_id>/run", methods=["POST"])
@api
def api_routine_run(email, routine_id):
    r = next((x for x in zola_routines.list_routines(email) if x["id"] == routine_id), None)
    if not r:
        return jsonify(status="error", message="Routine not found."), 404
    zola_routines.run_in_background(email, r)
    return jsonify(status="success", chat_id=r["chat_id"])


# ---------------------------------------------------------------- early-access waitlist (from the landing page)
_WAITLIST_HITS: dict[str, list[float]] = {}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _cors(resp):
    origin = (request.headers.get("Origin") or "").rstrip("/")
    if origin and (not cfg.LANDING_ORIGINS or origin in cfg.LANDING_ORIGINS):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


@app.route("/api/waitlist", methods=["POST", "OPTIONS"])
def api_waitlist():
    if request.method == "OPTIONS":
        return _cors(Response(status=204))
    ip = (request.access_route[0] if request.access_route else request.remote_addr) or "?"
    now = time.time()
    hits = [t for t in _WAITLIST_HITS.get(ip, []) if now - t < 3600]
    if len(hits) >= 5:
        return _cors(jsonify(status="error", message="Too many tries from this network. Please try again later.")), 429
    _WAITLIST_HITS[ip] = hits + [now]

    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()[:200]
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:80]
    if not EMAIL_RE.match(email):
        return _cors(jsonify(status="error", message="Enter an email address like you@example.com.")), 400

    def _add(items):
        if any(x.get("email") == email for x in items):
            return False
        items.append({"email": email, "name": name, "source": str(data.get("source") or "")[:40], "joined_at": now})
        return True

    added = store.update("waitlist", [], _add)
    if added:
        from zola_engine import notify

        for admin in cfg.ADMIN_EMAILS:
            try:
                notify(admin, "Early access", f"{name + ' (' + email + ')' if name else email} joined the waitlist", "waitlist", whatsapp=False)
            except Exception as e:
                print(f"[Waitlist] Couldn't notify {admin}: {e}")
    return _cors(jsonify(status="success", already=not added))


# ---------------------------------------------------------------- booking page (public)
_BOOK_HITS: dict[str, list[float]] = {}


def _book_limited(kind: str, per_hour: int) -> bool:
    ip = (request.access_route[0] if request.access_route else request.remote_addr) or "?"
    key, now = f"{kind}:{ip}", time.time()
    hits = [t for t in _BOOK_HITS.get(key, []) if now - t < 3600]
    if len(hits) >= per_hour:
        return True
    _BOOK_HITS[key] = hits + [now]
    if len(_BOOK_HITS) > 5000:  # keep memory bounded
        for k in list(_BOOK_HITS)[:1000]:
            del _BOOK_HITS[k]
    return False


def _book_owner_services(slug: str):
    owner = zola_booking.owner_for(slug)
    if not owner:
        return None, None
    try:
        return owner, zagent.GoogleServices(zagent.get_credentials(owner))
    except Exception as e:
        print(f"[Booking] calendar unavailable for /book/{slug}: {e!r}")
        return owner, None


@app.route("/book/<slug>")
def book_page(slug):
    owner = zola_booking.owner_for(slug)
    if not owner:
        return render_template("book.html", v=ASSET_VERSION, info=None, slug=""), 404
    return render_template("book.html", v=ASSET_VERSION, info=zola_booking.public_info(owner), slug=slug.lower())


@app.route("/api/book/<slug>/slots")
def book_slots(slug):
    if _book_limited("slots", 120):
        return jsonify(status="error", message="Too many tries from this network. Please wait a bit."), 429
    owner, services = _book_owner_services(slug)
    if not owner:
        return jsonify(status="error", message="This booking page doesn't exist or is turned off."), 404
    if not services:
        return jsonify(status="error", message="This booking page isn't available right now. Please try again later."), 503
    try:
        minutes = int(request.args.get("minutes") or 0)
        slots = zola_booking.free_slots(services, owner, minutes)
    except zola_booking.BookingError as e:
        return jsonify(status="error", message=str(e)), 400
    except Exception as e:
        print(f"[Booking] slots failed for /book/{slug}: {e!r}")
        return jsonify(status="error", message="This booking page isn't available right now. Please try again later."), 503
    return jsonify(status="success", slots=[t.isoformat() for t in slots[:400]])


@app.route("/api/book/<slug>", methods=["POST"])
def book_request(slug):
    data = request.get_json(silent=True) or {}
    if data.get("website"):  # hidden field only bots fill in
        return jsonify(status="success", result="requested", message="Request sent.")
    if _book_limited("request", 5):
        return jsonify(status="error", message="Too many requests from this network. Please try again later."), 429
    owner, services = _book_owner_services(slug)
    if not owner:
        return jsonify(status="error", message="This booking page doesn't exist or is turned off."), 404
    if not services:
        return jsonify(status="error", message="This booking page isn't available right now. Please try again later."), 503
    try:
        out = zola_booking.request_time(services, owner, data)
    except zola_booking.BookingError as e:
        return jsonify(status="error", message=str(e)), 400
    except Exception as e:
        print(f"[Booking] request failed for /book/{slug}: {e!r}")
        return jsonify(status="error", message="Something went wrong sending that. Please try again."), 500
    return jsonify(status="success", result=out["status"], message=out["message"])


@app.route("/ask/<slug>")
def ask_page(slug):
    owner = zola_requests.owner_for(slug)
    if not owner:
        return render_template("ask.html", v=ASSET_VERSION, info=None, slug=""), 404
    return render_template("ask.html", v=ASSET_VERSION, info=zola_requests.public_info(owner), slug=slug.lower())


@app.route("/api/ask/<slug>", methods=["POST"])
def ask_submit(slug):
    data = request.get_json(silent=True) or {}
    if data.get("website"):  # hidden field only bots fill in
        return jsonify(status="success", message="Sent.")
    if _book_limited("ask", 6):
        return jsonify(status="error", message="Too many requests from this network. Please try again later."), 429
    owner = zola_requests.owner_for(slug)
    if not owner:
        return jsonify(status="error", message="This page doesn't exist or is turned off."), 404
    due = None
    if data.get("due"):
        try:
            due = datetime.fromisoformat(str(data["due"]).replace("Z", "+00:00"))
            if due.tzinfo is None:
                raise ValueError
        except ValueError:
            return jsonify(status="error", message="Pick the deadline again."), 400
    try:
        services = zagent.GoogleServices(zagent.get_credentials(owner))
    except Exception as e:
        print(f"[Requests] Google unavailable for /ask/{slug}: {e!r}")
        services = None  # still saved and reminded; just no Google Task
    try:
        item = zola_requests.submit(services, owner, data.get("name", ""), data.get("contact", ""), data.get("text", ""), due=due)
    except zola_requests.RequestError as e:
        return jsonify(status="error", message=str(e)), 400
    except Exception as e:
        print(f"[Requests] submit failed for /ask/{slug}: {e!r}")
        return jsonify(status="error", message="Something went wrong sending that. Please try again."), 500
    first = zola_requests.first_name(owner)
    when = ""
    if item["due"]:
        when = " for " + datetime.fromisoformat(item["due"]).astimezone(ZoneInfo(zola_requests.user_tz(owner))).strftime("%a %d %b, %H:%M")
    return jsonify(status="success", title=item["title"],
                   message=f"Sent. Zola has added it to {first}'s to-do list{when} and will remind {first}.")


@app.route("/api/requests", methods=["GET", "POST"])
@api
def api_requests(email):
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        try:
            zola_requests.update(email, **{k: data[k] for k in ("enabled", "slug", "intro", "receipts", "email_alias") if k in data})
        except zola_booking.BookingError as e:
            return jsonify(status="error", message=str(e)), 400
    s = zola_requests.settings(email)
    open_items = [i for i in zola_requests.items(email) if i["status"] == "open"]
    return jsonify(status="success", settings=s, link=zola_requests.link(email), alias=zola_requests.alias(email),
                   slug=zola_requests.slug(email) or zola_booking._suggest_slug(email), chat_id=zola_requests.chat_id(email),
                   open=[{k: i[k] for k in ("id", "name", "title", "due", "urgent")} for i in open_items][-50:])


@app.route("/api/calls/app/<call_id>", methods=["GET", "POST"])
@api
def api_app_call(email, call_id):
    """A call through the app: what Zola says when you answer (POST marks it answered)."""
    info = zola_calls.app_call_info(email, call_id)
    if not info:
        return jsonify(status="error", message="That call has ended."), 404
    if request.method == "POST":
        zola_calls.answered(email, call_id)
    return jsonify(status="success", **info)


@app.route("/api/todo/<kind>/<item_id>/<op>", methods=["POST"])
@api
def api_todo(email, kind, item_id, op):
    """The Done / Snooze buttons on a reminder notification."""
    import zola_nag

    if op not in ("done", "snooze") or kind not in ("reminder", "request", "task"):
        return jsonify(status="error", message="Unknown action."), 400
    try:
        services = zagent.GoogleServices(zagent.get_credentials(email))
    except Exception:
        services = None
    items = [i for i in zola_nag.open_items(email, services if kind == "task" else None) if i["kind"] == kind and i["id"] == item_id]
    if not items:
        return jsonify(status="success", message="Already done.")
    try:
        msg = zola_nag.mark_done(email, items[0], services) if op == "done" else zola_nag.snooze(email, items[0], 30)
    except Exception as e:
        return jsonify(status="error", message=str(e)), 400
    return jsonify(status="success", message=msg)


@app.route("/api/requests/<rid>/done", methods=["POST"])
@api
def api_request_done(email, rid):
    try:
        services = zagent.GoogleServices(zagent.get_credentials(email))
    except Exception:
        services = None
    item = zola_requests.complete(services, email, rid)
    if not item:
        return jsonify(status="error", message="That request was already done or doesn't exist."), 404
    return jsonify(status="success")


@app.route("/api/booking", methods=["GET", "POST"])
@api
def api_booking(email):
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        fields = {k: data[k] for k in ("enabled", "slug", "title", "intro", "days", "start", "end", "lengths", "notice_hours",
                                       "days_ahead", "buffer", "auto") if k in data}
        try:
            zola_booking.update(email, **fields)
        except (zola_booking.BookingError, TypeError, ValueError) as e:
            return jsonify(status="error", message=str(e) if isinstance(e, zola_booking.BookingError) else "Check the booking settings."), 400
    s = zola_booking.settings(email)
    return jsonify(status="success", booking=s, link=zola_booking.link(email), chat_id=zola_booking.chat_id(email),
                   waiting=len(zagent.open_actions(email, kind="booking")), lengths=list(zola_booking.LENGTHS),
                   suggested_slug=s["slug"] or zola_booking._suggest_slug(email))


# ---------------------------------------------------------------- Twilio voice webhooks
def _twilio_ok() -> bool:
    url = cfg.PUBLIC_BASE_URL + request.path + (("?" + request.query_string.decode()) if request.query_string else "")
    return zola_calls.valid_signature(url, request.form.to_dict(), request.headers.get("X-Twilio-Signature", ""))


def _xml(body):
    return Response(body, mimetype="text/xml")


@app.route("/twilio/voice", methods=["POST"])
def twilio_voice():
    if not _twilio_ok():
        return "Forbidden", 403
    return _xml(zola_calls.voice_start(request.args.get("call", "")))


@app.route("/twilio/heard", methods=["POST"])
def twilio_heard():
    if not _twilio_ok():
        return "Forbidden", 403
    return _xml(zola_calls.heard(request.args.get("call", ""), request.form.get("SpeechResult", "")))


@app.route("/twilio/answer", methods=["POST"])
def twilio_answer():
    if not _twilio_ok():
        return "Forbidden", 403
    return _xml(zola_calls.answer(request.args.get("call", ""), request.args.get("job", "")))


@app.route("/twilio/audio/<audio_id>.mp3")
def twilio_audio(audio_id):
    data = zola_calls.audio(audio_id)
    if data is None:
        return "Not found", 404
    return Response(data, mimetype="audio/mpeg", headers={"Cache-Control": "no-store"})


@app.route("/api/tts", methods=["POST"])
@api
def api_tts(email):
    data = request.get_json(silent=True) or {}
    text = str(data.get("text") or "")[:4000]
    s = user_settings(email)
    voice = str(data.get("voice") or s["voice"])
    rate = data.get("rate", s["voice_rate"])
    if data.get("stream"):
        # Live voice: send the audio as it's made so the first words play sooner
        gen = zola_voice.synthesize_stream(text, voice, rate)
        try:
            first = next(gen)
        except Exception as e:
            print(f"[Voice] TTS failed: {e!r}")
            return jsonify(status="error", code="tts", message="The AI voice isn't available right now."), 503

        def body():
            yield first
            try:
                yield from gen
            except Exception as e:
                print(f"[Voice] TTS stream ended early: {e!r}")

        return Response(body(), mimetype="audio/mpeg", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    try:
        audio = zola_voice.synthesize(text, voice, rate)
    except Exception as e:
        print(f"[Voice] TTS failed: {e!r}")
        return jsonify(status="error", code="tts", message="The AI voice isn't available right now."), 503
    return Response(audio, mimetype="audio/mpeg", headers={"Cache-Control": "no-store"})


# Fixed lines for the landing page's voice demo. Public, but only these exact
# sentences can be spoken, and each is made once and then served from memory.
DEMO_LINES = [
    ("What does my afternoon look like?", "en-NG-AbeoNeural"),
    ("You have a design review at 3, and a call with Ada at 4:30. Two emails need a reply before then.", "en-NG-EzinneNeural"),
    ("Remind me about the review at 2:45.", "en-NG-AbeoNeural"),
    ("Done. I'll remind you at 2:45.", "en-NG-EzinneNeural"),
]
_demo_audio: dict[int, bytes] = {}


@app.route("/demo-voice/<int:n>.mp3")
def demo_voice(n):
    if not 0 <= n < len(DEMO_LINES):
        return Response("Not found", status=404, mimetype="text/plain")
    if n not in _demo_audio:
        text, voice = DEMO_LINES[n]
        try:
            _demo_audio[n] = zola_voice.synthesize(text, voice, 0)
        except Exception as e:
            print(f"[Voice] Demo line {n} failed: {e!r}")
            resp = Response("Voice unavailable", status=503, mimetype="text/plain")
            resp.headers["Access-Control-Allow-Origin"] = "*"
            return resp
    resp = Response(_demo_audio[n], mimetype="audio/mpeg")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Cross-Origin-Resource-Policy"] = "cross-origin"
    return resp


_stt_hits: dict[str, list[float]] = {}


def _money_on(email: str) -> bool:
    try:
        import zola_money

        return bool(zola_money.state(email).get("enabled"))
    except Exception:
        return False


@app.route("/api/memory", methods=["GET", "DELETE"])
@api
def api_memory(email):
    import zola_memory

    if request.method == "DELETE":
        zola_memory.forget_all(email)
        return jsonify(status="success")
    facts = sorted(zola_memory.facts(email), key=lambda f: f.get("at", 0), reverse=True)
    return jsonify(status="success", facts=facts, labels=zola_memory.LABELS)


@app.route("/api/memory/<fact_id>", methods=["DELETE"])
@api
def api_memory_fact(email, fact_id):
    import zola_memory

    if not re.fullmatch(r"f[0-9a-f]{10}", fact_id):
        return jsonify(status="error", message="Unknown memory."), 404
    gone = zola_memory.forget(email, fact_id)
    return jsonify(status="success", removed=len(gone))


_face_hits: dict = {}


@app.route("/api/face/token", methods=["POST"])
@api
def api_face_token(email):
    """A one-session pass for the talking face (the Simli key stays on the server)."""
    if not zola_face.allowed(email):
        return jsonify(status="error", message="The talking face isn't set up for your account."), 404
    now = time.time()
    hits = [t for t in _face_hits.get(email, []) if now - t < 3600]
    if len(hits) >= 30:
        return jsonify(status="error", message="Too many face sessions this hour. Try again later."), 429
    _face_hits[email] = hits + [now]
    face = zola_face.face_for(user_settings(email))
    try:
        token = zola_face.session_token(face)
    except ValueError as e:
        print(f"[Face] token failed for {email}: {e}")
        return jsonify(status="error", message=str(e)), 502
    return jsonify(status="success", session_token=token, face_id=face)


@app.route("/api/stt/token", methods=["POST"])
@api
def api_stt_token(email):
    """A short-lived pass for the browser to stream voice to the speech service (never the real key)."""
    if not zola_stt.configured():
        return jsonify(status="error", message="Cloud speech recognition isn't set up."), 404
    now = time.time()
    hits = [t for t in _stt_hits.get(email, []) if now - t < 3600]
    if len(hits) >= 120:
        return jsonify(status="error", message="Too many voice sessions this hour. Try again later."), 429
    _stt_hits[email] = hits + [now]
    avoid = set((request.get_json(silent=True) or {}).get("avoid") or [])
    settings = user_settings(email)
    user = get_user(email)
    words = zola_stt.vocabulary(email, user, settings)
    for provider in [p for p in zola_stt.providers() if p not in avoid]:
        try:
            grant = zola_stt.grant_for(provider, settings.get("listen_lang") or "en-NG", words)
            return jsonify(status="success", **grant)
        except Exception as e:
            print(f"[Voice] {provider} token failed: {e!r}")
    return jsonify(status="error", message="Voice recognition is unavailable right now."), 502


@app.route("/api/push/key")
@api
def api_push_key(email):
    return jsonify(status="success", public_key=zola_push.vapid_keys()["public"])


@app.route("/api/push/subscribe", methods=["POST"])
@api
def api_push_subscribe(email):
    try:
        data = request.get_json(silent=True) or {}
        kind = zola_push.device_kind(str(data.get("device") or ""), request.headers.get("User-Agent", ""))
        count = zola_push.subscribe(email, data.get("subscription") or {}, kind)
    except ValueError as e:
        return jsonify(status="error", message=str(e)), 400
    return jsonify(status="success", devices=count)


@app.route("/api/push/unsubscribe", methods=["POST"])
@api
def api_push_unsubscribe(email):
    zola_push.unsubscribe(email, str((request.get_json(silent=True) or {}).get("endpoint") or ""))
    return jsonify(status="success")


@app.route("/api/push/test", methods=["POST"])
@api
def api_push_test(email):
    first = _first_name(get_user(email), email)
    note = add_notification(email, "Test", f"Hi {first}, notifications are working.", "info")
    sent = zola_push.send(email, "Zola · Test", f"Hi {first}, notifications are working on this device.", "/", note["id"])
    return jsonify(status="success", delivered=sent)


@app.route("/api/chat", methods=["POST"])
@api
def api_chat(email):
    data = request.get_json(silent=True) or {}
    text = str(data.get("message") or "").strip()[:8000]
    attachment = data.get("attachment") if isinstance(data.get("attachment"), dict) else None
    if not text and not attachment:
        return jsonify(status="error", message="Type a message or attach a file."), 400

    tz_name = str(data.get("timezone") or "")
    if tz_name and tz_name != get_user(email).get("timezone"):
        try:
            ZoneInfo(tz_name)  # raises if the browser sent something invalid
            update_user(email, lambda u: u.update({"timezone": tz_name}))
        except Exception:
            pass

    chat_id = str(data.get("chat_id") or "")
    if not CHAT_ID_RE.match(chat_id):
        # one continuous chat, like messaging a contact; a separate chat only when asked for
        chat_id = "c" + uuid.uuid4().hex[:16] if data.get("new_chat") is True else main_chat_id(email)
    chat = _touch_chat(email, chat_id, text or f"📎 {attachment.get('name', 'File')}")
    reply_to = _reply_target(email, data.get("reply_to"))

    channel = "live" if data.get("live") is True else "app"
    if data.get("stream") is True:
        return _stream_chat(email, chat_id, chat, text, attachment, channel, reply_to)
    result = zagent.run_chat(email, chat_id, text, attachment, channel=channel, reply_to=reply_to)
    return jsonify(status="success", chat_id=chat_id, chat=chat, response=result["response"], actions=result["actions"],
                   reply_to=reply_to)


def _reply_target(email, raw) -> dict | None:
    """What the user is answering: one of their alerts (by id - looked up here, so the text can't be
    made up) or one of Zola's messages in the chat (the quoted text)."""
    if not isinstance(raw, dict):
        return None
    note_id = str(raw.get("alert") or "")
    if note_id:
        note = get_notification(email, note_id)
        if not note:
            return None
        when = datetime.fromtimestamp(note.get("created_at") or time.time(), ZoneInfo(get_user(email).get("timezone") or cfg.DEFAULT_TIMEZONE))
        link = note.get("link") or ""
        return {"kind": "alert", "id": note_id, "title": note.get("title", ""), "body": note.get("body", ""),
                "when": when.strftime("%a %d %b, %I:%M %p").replace(" 0", " "),
                "link": link if link.startswith("https://") else ""}
    quote = str(raw.get("quote") or "").strip()
    if quote:
        return {"kind": "message", "title": "Zola's message", "body": quote[:2000]}
    return None


def _stream_chat(email, chat_id, chat, text, attachment, channel, reply_to=None):
    """Server-sent events: 'text' pieces as Zola writes (so live voice can start speaking at the first
    sentence), then 'done' with the same fields as a normal reply, or 'error'."""
    events: queue.Queue = queue.Queue()

    def on_text(piece):
        events.put(("reset", {}) if piece is None else ("text", {"t": piece}))

    def work():
        try:
            result = zagent.run_chat(email, chat_id, text, attachment, channel=channel, on_text=on_text, reply_to=reply_to)
            events.put(("done", {"status": "success", "chat_id": chat_id, "chat": chat, "reply_to": reply_to,
                                 "response": result["response"], "actions": result["actions"]}))
        except zagent.NeedsReauth as e:
            events.put(("error", {"code": "reauth", "message": _reauth_message(email, e)}))
        except Exception as e:
            print(f"[API] streamed chat failed for {email}: {e!r}")
            import traceback

            traceback.print_exc()
            events.put(("error", {"message": _friendly_error(e, email)}))

    threading.Thread(target=work, daemon=True, name="zola-chat").start()

    def gen():
        yield ": start\n\n"  # gets the response going through proxies straight away
        while True:
            try:
                kind, payload = events.get(timeout=15)
            except queue.Empty:
                yield ": still working\n\n"  # keeps the connection open during long tool runs
                continue
            yield f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            if kind in ("done", "error"):
                return

    return Response(gen(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/chats")
@api
def api_chats(email):
    """The main chat first (always there, even before the first message), then older separate chats."""
    main_id = main_chat_id(email)
    chats = sorted(_chats(email), key=lambda c: c.get("updated_at", 0), reverse=True)
    main = next((c for c in chats if c["id"] == main_id), None) or {"id": main_id, "title": MAIN_CHAT_TITLE, "updated_at": 0}
    others = [c for c in chats if c["id"] != main_id]
    return jsonify(status="success", main={**main, "main": True}, chats=[{**main, "main": True}] + others[:100])


@app.route("/api/chats/<chat_id>", methods=["GET", "DELETE"])
@api
def api_chat_detail(email, chat_id):
    if not CHAT_ID_RE.match(chat_id):
        return jsonify(status="error", message="Unknown chat."), 404
    if request.method == "DELETE":
        if chat_id == main_chat_id(email):
            return jsonify(status="error", message="This is your main chat with Zola, so it can't be deleted."), 400

        def _rm(chats):
            chats[:] = [c for c in chats if c["id"] != chat_id]

        store.update(f"chats:{email}", [], _rm)
        zagent.delete_chat_history(email, chat_id)
        return jsonify(status="success")
    chat = next((c for c in _chats(email) if c["id"] == chat_id), None)
    if not chat and chat_id == main_chat_id(email):
        chat = {"id": chat_id, "title": MAIN_CHAT_TITLE, "updated_at": 0, "main": True}
    if not chat:
        return jsonify(status="error", message="Unknown chat."), 404
    before = request.args.get("before", type=int)
    page = zagent.chat_page(email, chat_id, before=before, limit=request.args.get("limit", default=60, type=int))
    return jsonify(
        status="success",
        chat={**chat, "main": chat_id == main_chat_id(email)},
        messages=page["messages"],
        start=page["start"],
        more=page["more"],
        actions=zagent.pending_actions_for_chat(email, chat_id) if before is None else [],
    )


@app.route("/api/actions/<action_id>", methods=["POST"])
@api
def api_action(email, action_id):
    decision = (request.get_json(silent=True) or {}).get("decision")
    if decision not in ("confirm", "cancel"):
        return jsonify(status="error", message="decision must be confirm or cancel"), 400
    out = zagent.execute_action(email, action_id, decision)
    if not out["ok"]:
        return jsonify(status="error", message=out["message"])
    return jsonify(status=out["status"], message=out["message"])


@app.route("/api/notifications", methods=["GET"])
@api
def api_notifications(email):
    items = store.get(f"notifs:{email}", []) or []
    return jsonify(status="success", notifications=[n for n in items if not n.get("read")][-30:])


@app.route("/api/claude-sheet", methods=["GET", "POST", "DELETE"])
@api
def api_claude_sheet(email):
    """Claude -> Zola updates: the Google Sheet Claude tasks write to."""
    import zola_claude

    if request.method == "DELETE":
        return jsonify(status="success", message=zola_claude.disconnect(email))
    if request.method == "POST":
        link = str((request.get_json(silent=True) or {}).get("link") or "")
        try:
            services = zagent.GoogleServices(zagent.get_credentials(email))
        except Exception:
            return jsonify(status="error", message="Connect Google first (Settings > Apps)."), 400
        msg = zola_claude.connect(email, link, services)
        ok = msg.startswith("Connected")
        return jsonify(status="success" if ok else "error", message=msg), (200 if ok else 400)
    s = zola_claude.settings(email)
    return jsonify(status="success", sheet_id=s.get("sheet_id", ""), received=s.get("row", 0))


@app.route("/api/notifications/<note_id>", methods=["GET"])
@api
def api_notification(email, note_id):
    note = get_notification(email, note_id)
    if not note:
        return jsonify(status="error", message="That alert is no longer here."), 404
    return jsonify(status="success", notification=note)


@app.route("/api/notifications/read", methods=["POST"])
@api
def api_notifications_read(email):
    ids = set((request.get_json(silent=True) or {}).get("ids") or [])

    def _mark(items):
        for n in items:
            if not ids or n["id"] in ids:
                n["read"] = True

    store.update(f"notifs:{email}", [], _mark)
    return jsonify(status="success")


@app.route("/api/devices", methods=["POST"])
@api
def api_devices(email):
    """The Zola Android app registers its Firebase push token here, so calls ring on the phone like real calls."""
    import zola_fcm

    token = str((request.get_json(silent=True) or {}).get("token") or "").strip()
    if not token or len(token) > 4096:
        return jsonify(status="error", message="Missing token."), 400
    zola_fcm.add_token(email, token)
    return jsonify(status="success", calls_ready=zola_fcm.ready())


# ---------------------------------------------------------------- the Android app
ANDROID_APK_URL = os.getenv("ANDROID_APK_URL") or \
    "https://github.com/victorjohnben806-byte/zola-deploy/releases/download/android-latest/zola.apk"
APP_LINK_TTL = 300


@app.route("/app")
def android_app_download():
    """Short link to the latest Zola Android app (zola.apk)."""
    return redirect(ANDROID_APK_URL)


@app.route("/app/config")
def android_app_config():
    """Public Firebase values the app needs to receive pushes (from google-services.json; nothing secret)."""
    import zola_fcm

    return jsonify(status="success", firebase=zola_fcm.client_config())


@app.route("/app/link")
def android_app_link():
    """Google won't sign in inside apps, so the app opens this page in the browser. Once signed in here, the
    'Open the Zola app' button hands a one-time code back to the app, which swaps it for its own session."""
    email = session.get("user_id")
    # Always go through Google here, even if this browser is already signed in to Zola: the app usually lands
    # here because Google's access ran out, and only a fresh Google sign-in renews it.
    if not email or time.time() - float(session.get("google_at") or 0) > 600:
        session["after_login"] = {"to": "/app/link", "at": time.time()}
        return redirect("/login")
    import secrets

    code = secrets.token_urlsafe(32)
    store.set(f"applink:{code}", {"email": email, "at": time.time()})
    intent = f"intent://signin?code={code}#Intent;scheme=zola;package=com.zola.assistant;end"
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Open Zola</title>
<style>body{{font-family:system-ui,sans-serif;background:#0c1019;color:#fff;display:flex;min-height:100vh;margin:0;
align-items:center;justify-content:center;text-align:center;padding:24px;box-sizing:border-box}}
a.btn{{display:inline-block;background:#30a46c;color:#fff;text-decoration:none;padding:16px 28px;border-radius:999px;
font-size:18px;font-weight:600;margin-top:20px}}p{{color:#aeb6c6;max-width:340px;margin:12px auto}}</style></head>
<body><main><h1>You're signed in</h1><p>Tap the button to go back to the Zola app. The link works once and only for
the next 5 minutes.</p><a class="btn" href="{intent}">Open the Zola app</a></main>
<script>setTimeout(function(){{location.href={json.dumps(intent)};}},300);</script></body></html>"""
    return Response(page, mimetype="text/html", headers={"Cache-Control": "no-store"})


@app.route("/app/call-rang", methods=["POST"])
def android_call_rang():
    """The app reports that a call is ringing on the phone (the call id is the key; nothing else is shared)."""
    call_id = str((request.get_json(silent=True) or {}).get("call") or "")
    if re.fullmatch(r"a[a-f0-9]{8,32}", call_id):
        zola_calls.rang_in_app(call_id)
    return jsonify(status="success")


@app.route("/app/claim")
def android_app_claim():
    """The app swaps the one-time code from /app/link for a signed-in session of its own."""
    code = str(request.args.get("code") or "")
    found = {}

    def _take(item):  # single use: read it and wipe it in one step
        found.update(item or {})
        item.clear()

    if re.fullmatch(r"[A-Za-z0-9_\-]{20,100}", code):
        store.update(f"applink:{code}", {}, _take)
        store.delete(f"applink:{code}")
    email = found.get("email")
    if not email or time.time() - float(found.get("at") or 0) > APP_LINK_TTL:
        return _auth_error("expired")
    session.clear()
    session.permanent = True
    session["user_id"] = email
    return redirect("/")


@app.errorhandler(500)
def server_error(e):
    original = getattr(e, "original_exception", None) or e
    print(f"[Error] {request.method} {request.path} failed: {original!r}")
    if request.path.startswith("/api/"):
        return jsonify(status="error", message="Something went wrong on Zola's server. Please try again."), 500
    name = type(original).__name__
    return Response(
        "Zola hit a problem on the server.\n\n"
        f"Page: {request.path}\nError type: {name}\n\n"
        "Open /setup-check to see which setting needs fixing, or check the Logs tab on Render "
        "for the lines starting with 'Traceback' just after this happened.\n",
        status=500, mimetype="text/plain",
    )


@app.errorhandler(413)
def too_large(_):
    return jsonify(status="error", message=f"That file is too big. The limit is {cfg.MAX_UPLOAD_MB} MB."), 413


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    print(f"Zola running on http://127.0.0.1:{port}")
    app.run(host=os.getenv("HOST", "0.0.0.0"), port=port, debug=False, threaded=True)
