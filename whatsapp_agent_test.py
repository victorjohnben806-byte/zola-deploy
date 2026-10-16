import os
os.environ["TZ"] = "Africa/Lagos"
import time
import json
import sqlite3
import base64
import io
import requests
import threading
import PyPDF2
import docx
from werkzeug.middleware.proxy_fix import ProxyFix
from datetime import datetime, timedelta
from typing import Any, Optional
from flask import Flask, request, redirect, session, jsonify, url_for
from pydantic import ConfigDict
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
# Firebase Push Notifications
import firebase_admin
from firebase_admin import credentials, messaging
# Google Auth & Tools
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
from langchain_google_community import GmailToolkit
from langchain_google_community.gmail.utils import build_gmail_service
from langchain_google_community.calendar.utils import build_calendar_service
# AI & Memory
from langchain_groq import ChatGroq
from langchain_core.tools import tool, BaseTool, StructuredTool
from duckduckgo_search import DDGS
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.sqlite import SqliteSaver
# ========================================================
# 🔑 API KEYS & APP INIT
# ========================================================
GROQ_API_KEY = os.environ.get("GROQ_API_KEY")
FIREFLIES_API_KEY = os.environ.get("FIREFLIES_API_KEY")
try:
    if not firebase_admin._apps:
        cred = credentials.Certificate("firebase_service_account.json")
        firebase_admin.initialize_app(cred)
except Exception as e:
    print(f"[Firebase Init Warning] Mobile push requires firebase_service_account.json: {e}")
app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
app.secret_key = os.environ["FLASK_SECRET_KEY"]
# Production deployments must use HTTPS. Do not enable OAUTHLIB_INSECURE_TRANSPORT.
SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://mail.google.com/",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/drive"
]
# ========================================================
# DATABASE & MEMORY
# ========================================================
if not os.path.exists("tokens"):
    os.makedirs("tokens")
DB_FILE = "database.json"
conn = sqlite3.connect("chat_history.sqlite", check_same_thread=False)
memory = SqliteSaver(conn)
memory.setup()
LATEST_ATTACHMENTS = {}
SEEN_EMAIL_IDS = set()
def load_db():
    if not os.path.exists(DB_FILE):
        return {"users": {}, "tasks": {}, "reminders": {}}
    try:
        with open(DB_FILE, "r") as f:
            data = json.load(f)
            if "reminders" not in data: data["reminders"] = {}
            if "tasks" not in data: data["tasks"] = {}
            if "users" not in data: data["users"] = {}
            return data
    except Exception:
        return {"users": {}, "tasks": {}, "reminders": {}}
def save_db(db_data):
    with open(DB_FILE, "w") as f:
        json.dump(db_data, f, indent=4)
# ========================================================
# FLASK AUTH ROUTES
# ========================================================
@app.route('/login')
def login():
    flow = Flow.from_client_config(json.loads(os.environ["GOOGLE_CLIENT_SECRETS_JSON"]), scopes=SCOPES)
    flow.redirect_uri = "https://zola-deploy.onrender.com/oauth2callback"
    authorization_url, state = flow.authorization_url(
        access_type='offline',
        prompt='consent',
        include_granted_scopes='true',
        code_challenge_method='S256'
    )
    session['state'] = state
    session['code_verifier'] = flow.code_verifier
    return redirect(authorization_url)
@app.route('/oauth2callback')
def oauth2callback():
    state = session.get('state')
    flow = Flow.from_client_config(json.loads(os.environ["GOOGLE_CLIENT_SECRETS_JSON"]), scopes=SCOPES, state=state)
    flow.redirect_uri = "https://zola-deploy.onrender.com/oauth2callback"
   
    if 'code_verifier' in session:
        flow.code_verifier = session['code_verifier']
       
    flow.fetch_token(authorization_response=request.url)
    credentials = flow.credentials
   
    try:
        user_info_service = build('oauth2', 'v2', credentials=credentials)
        user_info = user_info_service.userinfo().get().execute()
        user_email = user_info.get('email', 'default_user@gmail.com')
        user_name = user_info.get('name', 'User')
    except Exception as e:
        print(f"[OAuth Profile Fetch Error] {e}")
        user_email = 'authenticated_user'
        user_name = 'User'
        
    session['user_id'] = user_email
    session['user_name'] = user_name
       
    token_path = os.path.join('tokens', f'{user_email}.json')
    with open(token_path, 'w') as token_file:
        token_file.write(credentials.to_json())
        
    db = load_db()
    if user_email not in db["users"]:
        db["users"][user_email] = {}
    db["users"][user_email]["name"] = user_name
    db["users"][user_email]["email"] = user_email
    save_db(db)
   
    return redirect('/')
@app.route('/logout')
def logout():
    session.clear()
    return redirect('/')
# ========================================================
# GLOBAL TOOLS
# ========================================================
@tool
def search_duckduckgo(query: str) -> str:
    """Search the web using DuckDuckGo."""
    with DDGS() as ddgs:
        return str([r for r in ddgs.text(query, max_results=3)])
def send_mobile_push_notification(device_token: str, title: str, body: str):
    try:
        if not firebase_admin._apps: return
        msg = messaging.Message(
            notification=messaging.Notification(title=title, body=body),
            token=device_token,
            android=messaging.AndroidConfig(notification=messaging.AndroidNotification(sound="default")),
            apns=messaging.APNSConfig(payload=messaging.APNSPayload(aps=messaging.Aps(sound="default")))
        )
        messaging.send(msg)
    except Exception as e:
        print(f"[Push Error] {e}")
@tool
def schedule_reminder(user_id: str, task_name: str, event_time_iso: str, pre_reminders_minutes: list[int]) -> str:
    """Schedules a to-do task and specific mobile push notifications prior to the event."""
    db = load_db()
    if user_id not in db["reminders"]: db["reminders"][user_id] = []
    try:
        event_time = datetime.fromisoformat(event_time_iso.replace('Z', '+00:00'))
    except Exception as e:
        return f"Error parsing ISO time: {str(e)}"
   
    triggers = []
    for mins in pre_reminders_minutes:
        trigger_time = event_time - timedelta(minutes=mins)
        triggers.append({
            "trigger_time_iso": trigger_time.isoformat(),
            "message": f"Reminder: {task_name} in {mins} minutes!" if mins > 0 else f"It's time: {task_name}!",
            "sent": False
        })
   
    db["reminders"][user_id].append({
        "task_id": str(int(time.time())),
        "task_name": task_name,
        "event_time": event_time.isoformat(),
        "triggers": triggers,
        "completed": False
    })
    save_db(db)
    return f"Task '{task_name}' added to to-do list. Reminders scheduled {pre_reminders_minutes} mins prior."
@tool
def add_monitoring_task(user_id: str, task_description: str) -> str:
    """Use to set a continuous background monitoring task. MUST pass the user_id."""
    db = load_db()
    if user_id not in db["tasks"]: db["tasks"][user_id] = {}
    task_id = str(int(time.time()))
    db["tasks"][user_id][task_id] = task_description
    save_db(db)
    return f"Task {task_id} added for {user_id}."
@tool
def remove_monitoring_task(user_id: str, task_id: str) -> str:
    """Use to remove a completed task. MUST pass the user_id."""
    db = load_db()
    if user_id in db["tasks"] and task_id in db["tasks"][user_id]:
        del db["tasks"][user_id][task_id]
        save_db(db)
        return f"Task {task_id} removed."
    return "Task ID not found."
def send_fireflies_bot_to_meeting(meeting_url: str, meeting_name: str = "Zola AI Meeting") -> str:
    api_key = FIREFLIES_API_KEY
    if not api_key: return "Error: FIREFLIES_API_KEY is not set in environment."
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    query = "mutation AddToLiveMeeting(meetingLink:String!,title: String) { addToLiveMeeting(meeting_link: meetingLink,title:title) { success } }"
    payload = {"query": query, "variables": {"meetingLink": meeting_url, "title": meeting_name}}
    try: return f"Fireflies Bot Response: {requests.post('https://api.fireflies.ai/graphql', json=payload, headers=headers).text}"
    except Exception as e: return f"Fireflies Error: {str(e)}"
def fetch_fireflies_transcripts(limit: int = 5) -> str:
    api_key = FIREFLIES_API_KEY
    if not api_key: return "Error: FIREFLIES_API_KEY is not set."
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    query = "query Transcripts($limit: Int) { transcripts(limit:$limit) { id title date summary { action_items overview } } }"
    try: return f"Fireflies Transcripts: {requests.post('https://api.fireflies.ai/graphql', json={'query': query, 'variables': {'limit': limit}}, headers=headers).text}"
    except Exception as e: return f"Fireflies Error: {str(e)}"
def leave_fireflies_meeting(meeting_url: str) -> str:
    api_key = FIREFLIES_API_KEY
    if not api_key: return "Error: FIREFLIES_API_KEY is not set."
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}
    query = "mutation StopLiveMeeting($meetingLink: String!) { stopLiveMeeting(meeting_link:$meetingLink) { success } }"
    try: return f"Fireflies Leave Response: {requests.post('https://api.fireflies.ai/graphql', json={'query': query, 'variables': {'meetingLink': meeting_url}}, headers=headers).text}"
    except Exception as e: return f"Fireflies Error: {str(e)}"
f_join_tool = StructuredTool.from_function(func=send_fireflies_bot_to_meeting, name="send_fireflies_bot", description="Deploy the Fireflies bot to join a meeting link.")
f_fetch_tool = StructuredTool.from_function(func=fetch_fireflies_transcripts, name="fetch_fireflies_transcripts", description="Fetch transcripts, action items, and notes from recorded meetings.")
f_leave_tool = StructuredTool.from_function(func=leave_fireflies_meeting, name="leave_fireflies_meeting", description="Stop the Fireflies bot and make it leave an active meeting.")
class SafeToolWrapper(BaseTool):
    name: str
    description: str
    args_schema: Optional[Any] = None
    target_tool: Any = None
    model_config = ConfigDict(arbitrary_types_allowed=True)
   
    def _run(self, *args: Any, **kwargs: Any) -> str:
        try:
            result = self.target_tool.invoke(kwargs or (args[0] if len(args) == 1 else args) or {})
            final_string = str(result)
            return final_string[:10000] + "\n...[Truncated]" if len(final_string) > 10000 else final_string
        except Exception as e:
            return f"Error executing tool: {str(e)}"
# ========================================================
# AGENT BUILDER
# ========================================================
def create_agent_for_user(user_id: str):
    token_path = os.path.join("tokens", f"{user_id}.json")
    if not os.path.exists(token_path):
        return None
       
    creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    gmail_service = build('gmail', 'v1', credentials=creds)
    calendar_service = build('calendar', 'v3', credentials=creds)
    drive_service = build('drive', 'v3', credentials=creds)
    gmail_toolkit = GmailToolkit(api_resource=gmail_service)
    
    def search_google_drive(query: str = "") -> str:
        try:
            q_str = f"name contains '{query}' or fullText contains '{query}'" if query else ""
            results = drive_service.files().list(q=q_str, pageSize=10, fields="files(id, name, mimeType, webViewLink)").execute()
            items = results.get('files', [])
            if not items: return "No matching files found."
            return "\n\n".join([f"Name: {f.get('name')}\nType: {f.get('mimeType')}\nLink: {f.get('webViewLink')}\nID: {f.get('id')}" for f in items])
        except Exception as e: return f"Drive Search Error: {str(e)}"
    def create_drive_folder(folder_name: str, parent_folder_id: str = "") -> str:
        try:
            metadata = {'name': folder_name, 'mimeType': 'application/vnd.google-apps.folder'}
            if parent_folder_id: metadata['parents'] = [parent_folder_id]
            folder = drive_service.files().create(body=metadata, fields='id, webViewLink').execute()
            return f"Folder '{folder_name}' created.\nID: {folder.get('id')}\nLink: {folder.get('webViewLink')}"
        except Exception as e: return f"Folder Error: {str(e)}"
    def upload_attached_file_to_drive(parent_folder_id: str = "") -> str:
        try:
            file_obj = LATEST_ATTACHMENTS.get(user_id)
            if not file_obj: return "No attached file found in the session."
            metadata = {'name': file_obj['name']}
            if parent_folder_id: metadata['parents'] = [parent_folder_id]
            media = MediaIoBaseUpload(io.BytesIO(base64.b64decode(file_obj['base64'])), mimetype=file_obj['type'], resumable=True)
            file = drive_service.files().create(body=metadata, media_body=media, fields='id, webViewLink').execute()
            return f"File '{file_obj['name']}' uploaded.\nID: {file.get('id')}\nLink: {file.get('webViewLink')}"
        except Exception as e: return f"Upload Error: {str(e)}"
    def create_text_file_in_drive(file_name: str, content: str, parent_folder_id: str = "") -> str:
        try:
            metadata = {'name': file_name}
            if parent_folder_id: metadata['parents'] = [parent_folder_id]
            media = MediaIoBaseUpload(io.BytesIO(content.encode('utf-8')), mimetype='text/plain', resumable=True)
            file = drive_service.files().create(body=metadata, media_body=media, fields='id, webViewLink').execute()
            return f"File '{file_name}' created.\nID: {file.get('id')}\nLink: {file.get('webViewLink')}"
        except Exception as e: return f"Create Error: {str(e)}"
    def share_drive_item(file_id: str, role: str = "reader") -> str:
        try:
            permission = {'type': 'anyone', 'role': role}
            drive_service.permissions().create(fileId=file_id, body=permission).execute()
            return f"Permissions updated! Anyone with the link is now a {role}."
        except Exception as e: return f"Sharing Error: {str(e)}"
    def read_drive_file(file_id: str) -> str:
        try:
            file = drive_service.files().get(fileId=file_id, fields='mimeType, name').execute()
            mime_type = file.get('mimeType')
            file_name = file.get('name', 'unknown')
            if mime_type and 'application/vnd.google-apps.document' in mime_type:
                return drive_service.files().export(fileId=file_id, mimeType='text/plain').execute().decode('utf-8')
            elif mime_type and 'application/vnd.google-apps.spreadsheet' in mime_type:
                return drive_service.files().export(fileId=file_id, mimeType='text/csv').execute().decode('utf-8')
            elif mime_type and 'google-apps' in mime_type:
                return f"Unsupported Google Workspace format: {mime_type}"
               
            request = drive_service.files().get_media(fileId=file_id)
            file_stream = io.BytesIO()
            downloader = MediaIoBaseDownload(file_stream, request)
            done = False
            while not done:
                status, done = downloader.next_chunk()
            file_stream.seek(0)
           
            if mime_type == 'application/pdf':
                reader = PyPDF2.PdfReader(file_stream)
                text = [page.extract_text() for page in reader.pages if page.extract_text()]
                return "\n".join(text) if text else "No text found in PDF."
            elif mime_type == 'application/vnd.openxmlformats-officedocument.wordprocessingml.document':
                doc = docx.Document(file_stream)
                return "\n".join([para.text for para in doc.paragraphs])
            elif mime_type and mime_type.startswith('text/'):
                return file_stream.read().decode('utf-8')
            else:
                return f"Cannot read file '{file_name}': Unsupported mimeType {mime_type}."
        except Exception as e:
            return f"Read File Error: {str(e)}"
    def search_calendar_events_detailed(query: str = "") -> str:
        try:
            now = datetime.utcnow().isoformat() + 'Z'
            q_args = {'calendarId': 'primary', 'maxResults': 15, 'singleEvents': True, 'orderBy': 'startTime'}
            if query: q_args['q'] = query
            else: q_args['timeMin'] = now
            events = calendar_service.events().list(**q_args).execute().get('items', [])
            if not events: return "No events found."
            return "\n\n".join([f"Event: {e.get('summary')}\nTime: {e.get('start', {}).get('dateTime')}\nDesc: {e.get('description', '')}" for e in events])
        except Exception as e: return f"Calendar Error: {str(e)}"
    def create_meeting_event(summary: str, start_datetime_iso: str, end_datetime_iso: str, emails_to_invite: str = "") -> str:
        try:
            attendees = [{'email': e.strip()} for e in emails_to_invite.split(',')] if emails_to_invite else []
            body = {
                'summary': summary,
                'start': {'dateTime': start_datetime_iso, 'timeZone': 'Africa/Lagos'},
                'end': {'dateTime': end_datetime_iso, 'timeZone': 'Africa/Lagos'},
                'conferenceData': {'createRequest': {'requestId': str(int(time.time())), 'conferenceSolutionKey': {'type': 'hangoutsMeet'}}},
                'attendees': attendees
            }
            event = calendar_service.events().insert(calendarId='primary', body=body, conferenceDataVersion=1).execute()
            return f"Meeting created!\nEvent: {event.get('summary')}\nMeet Link: {event.get('hangoutLink')}\nID: {event.get('id')}"
        except Exception as e: return f"Meeting Error: {str(e)}"
    def compose_html_email(to_email: str, subject: str, html_body: str) -> str:
        try:
            msg = MIMEMultipart()
            msg['To'], msg['Subject'] = to_email, subject
            msg.attach(MIMEText(html_body.replace('\\n', '<br>').replace('\n', '<br>'), 'html'))
            raw = base64.urlsafe_b64encode(msg.as_bytes()).decode('utf-8')
            gmail_service.users().messages().send(userId='me', body={'raw': raw}).execute()
            return f"Successfully sent new email to {to_email}"
        except Exception as e: return f"Failed to send: {str(e)}"
    def search_gmail_custom(query: str = "") -> str:
        try:
            results = gmail_service.users().messages().list(userId='me', q=query, maxResults=5).execute()
            messages = results.get('messages', [])
            if not messages: return "No emails found."
            res = []
            for m in messages:
                msg = gmail_service.users().messages().get(userId='me', id=m['id'], format='metadata').execute()
                subject = next((h['value'] for h in msg['payload'].get('headers', []) if h['name'] == 'Subject'), 'No Subject')
                res.append(f"ID: {m['id']}\nSubject: {subject}\nSnippet: {msg.get('snippet', '')}")
            return "\n\n".join(res)
        except Exception as e: return f"Gmail Search Error: {str(e)}"
    c_search_tool = StructuredTool.from_function(func=search_calendar_events_detailed, name="search_calendar_events_detailed", description="Search calendar.")
    c_meet_tool = StructuredTool.from_function(func=create_meeting_event, name="create_meeting_event", description="Create calendar event with a Google Meet Link. Pass ISO times.")
    d_search_tool = StructuredTool.from_function(func=search_google_drive, name="search_google_drive", description="Search Google Drive files.")
    d_folder_tool = StructuredTool.from_function(func=create_drive_folder, name="create_drive_folder", description="Create a Google Drive folder.")
    d_upload_tool = StructuredTool.from_function(func=upload_attached_file_to_drive, name="upload_attached_file_to_drive", description="Upload attached file.")
    d_create_tool = StructuredTool.from_function(func=create_text_file_in_drive, name="create_text_file_in_drive", description="Save text/code to a new Drive file.")
    d_share_tool = StructuredTool.from_function(func=share_drive_item, name="share_drive_item", description="Set Drive file to 'Anyone with the link' (public).")
    d_read_tool = StructuredTool.from_function(func=read_drive_file, name="read_drive_file", description="Read the text content of a Drive file. Supports Google Docs, Sheets, PDF, DOCX, and TXT.")
    g_compose_tool = StructuredTool.from_function(func=compose_html_email, name="compose_html_email", description="Send a brand new email. Use <br> for line breaks.")
    g_search_tool = StructuredTool.from_function(func=search_gmail_custom, name="search_gmail", description="Search for emails in Gmail.")
    default_gmail_tools = [t for t in gmail_toolkit.get_tools() if t.name not in ["create_draft", "send_message", "search_gmail"]]
   
    base_tools = [
        search_duckduckgo, schedule_reminder, add_monitoring_task, remove_monitoring_task,
        c_search_tool, c_meet_tool,
        d_search_tool, d_folder_tool, d_upload_tool, d_create_tool, d_share_tool, d_read_tool,
        g_compose_tool, g_search_tool,
        f_join_tool, f_fetch_tool, f_leave_tool
    ] + default_gmail_tools
    
    safe_tools = [SafeToolWrapper(name=t.name, description=t.description, args_schema=t.get_input_schema(), target_tool=t) for t in base_tools]
   
    db = load_db()
    user_data = db.get("users", {}).get(user_id, {})
    user_name = user_data.get("name", session.get("user_name", "User"))
    system_prompt = (
        f"You are Zola, an intelligent personal workspace AI assistant. "
        f"You are conversing with {user_name}. Always address {user_name} by name naturally in your responses "
        f"to make your interactions personal, helpful, warm, and engaging."
    )
    llm = ChatGroq(model=os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b"), max_tokens=800)
    return create_react_agent(llm, tools=safe_tools, checkpointer=memory, prompt=system_prompt)
# ========================================================
# BACKGROUND ENGINE
# ========================================================
def run_autonomous_background_engine():
    print("[Autonomous Engine] Started...")
    while True:
        try:
            db = load_db()
            current_time = datetime.now().astimezone()
           
            for user_id, udata in db.get("users", {}).items():
                device_token = udata.get("fcm_device_token") if isinstance(udata, dict) else None
                alerts = []
                db_changed = False
                user_rems = db.get("reminders", {}).get(user_id, [])
                for reminder in user_rems:
                    if reminder.get("completed"): continue
                   
                    for trigger in reminder.get("triggers", []):
                        if not trigger["sent"] and current_time >= datetime.fromisoformat(trigger["trigger_time_iso"]):
                            msg = trigger['message']
                            alerts.append(f"<b>[Scheduled Alert]</b> {msg}")
                            if device_token:
                                send_mobile_push_notification(device_token, "Zola Reminder", msg)
                            trigger["sent"] = True
                            db_changed = True
                if db_changed: save_db(db)
               
                token_path = os.path.join("tokens", f"{user_id}.json")
                if os.path.exists(token_path):
                    try:
                        creds = Credentials.from_authorized_user_file(token_path, SCOPES)
                        gmail = build_gmail_service(credentials=creds)
                        unread = gmail.users().messages().list(userId='me', q="is:unread label:IMPORTANT", maxResults=2).execute()
                        for m in unread.get('messages', []):
                            if m['id'] not in SEEN_EMAIL_IDS:
                                msg = gmail.users().messages().get(userId='me', id=m['id'], format='metadata').execute()
                                subj = next((h['value'] for h in msg['payload']['headers'] if h['name'] == 'Subject'), 'No Subject')
                                SEEN_EMAIL_IDS.add(m['id'])
                                alerts.append(f"<b>[Urgent Email]</b> {subj}")
                                if device_token: send_mobile_push_notification(device_token, "New Urgent Email", subj)
                    except Exception as e: pass
                   
                if alerts:
                    agent = create_agent_for_user(user_id)
                    if agent:
                        config = {"configurable": {"thread_id": user_id}}
                        proactive_message = "<b>[Autonomous Notice]</b><br>" + "<br>".join(alerts)
                        agent.update_state(config, {"messages": [("ai", proactive_message)]})
        except Exception as e:
            print(f"[Autonomous Engine Loop Error] {e}")
        time.sleep(30)
# ========================================================
# FRONTEND TEMPLATE
# ========================================================
HOME_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Zola | AI Assistant</title>
    <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
    <!-- Marked.js for rendering AI Markdown responses into HTML -->
    <script src="https://cdn.jsdelivr.net/npm/marked/marked.min.js"></script>
    <style>
        :root {
            --bg-base: #0B0E14;
            --bg-surface: rgba(19, 24, 34, 0.75);
            --bg-surface-hover: #1E2535;
            --primary-blue: #0072FF;
            --primary-cyan: #00C6FF;
            --text-primary: #F3F4F6;
            --text-secondary: #9CA3AF;
            --border-color: #1F293D;
            --accent-glow: rgba(0, 198, 255, 0.15);
            --font-family: 'Plus Jakarta Sans', system-ui, -apple-system, sans-serif;
        }
        * { box-sizing: border-box; margin: 0; padding: 0; }
        
        body { 
            font-family: var(--font-family); 
            background: linear-gradient(135deg, #070A0F 0%, #0B0E14 30%, #0D1B2A 70%, #070A0F 100%);
            background-size: 300% 300%;
            animation: gradientBG 18s ease infinite;
            color: var(--text-primary); 
            height: 100vh; 
            overflow: hidden; 
        }
        @keyframes gradientBG {
            0% { background-position: 0% 50%; }
            50% { background-position: 100% 50%; }
            100% { background-position: 0% 50%; }
        }
        .screen { display: none; width: 100%; height: 100%; position: absolute; top:0; left:0; }
        .screen.active { display: flex; }
        
        /* SPLASH SCREEN */
        #splash-screen {
            background: radial-gradient(circle at center, #131B2E 0%, var(--bg-base) 100%);
            justify-content: center;
            align-items: center;
            flex-direction: column;
            z-index: 2000;
        }
        .splash-logo-container {
            display: flex;
            flex-direction: column;
            align-items: center;
            animation: fadeInScale 1.2s ease-out forwards;
        }
        .splash-logo {
            width: 110px;
            height: 110px;
            margin-bottom: 20px;
            filter: drop-shadow(0 0 25px rgba(0, 194, 255, 0.4));
        }
        .splash-title {
            font-size: 38px;
            font-weight: 700;
            letter-spacing: -0.5px;
            background: linear-gradient(135deg, #00C6FF 0%, #0072FF 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .splash-subtitle {
            margin-top: 8px;
            font-size: 12px;
            color: var(--text-secondary);
            letter-spacing: 2.5px;
            text-transform: uppercase;
            font-weight: 600;
        }
        /* AUTH SCREEN */
        #auth-screen {
            justify-content: center;
            align-items: center;
            background: radial-gradient(circle at top right, #10192A 0%, var(--bg-base) 100%);
        }
        .auth-card {
            background: rgba(19, 24, 34, 0.85);
            backdrop-filter: blur(16px);
            border: 1px solid var(--border-color);
            padding: 36px;
            border-radius: 24px;
            width: 100%;
            max-width: 420px;
            box-shadow: 0 20px 50px rgba(0,0,0,0.6);
            display: flex;
            flex-direction: column;
            align-items: center;
        }
        .auth-logo-badge {
            width: 64px;
            height: 64px;
            margin-bottom: 16px;
        }
        .auth-header { text-align: center; margin-bottom: 28px; }
        .auth-header h1 { font-size: 26px; font-weight: 700; color: #FFF; }
        .auth-header p { color: var(--text-secondary); font-size: 14px; margin-top: 6px; }
        .input-group { width: 100%; position: relative; margin-bottom: 14px; }
        .input-group svg { position: absolute; left: 16px; top: 50%; transform: translateY(-50%); color: var(--text-secondary); }
        .input-field {
            width: 100%;
            padding: 14px 16px 14px 48px;
            background: var(--bg-base);
            border: 1px solid var(--border-color);
            border-radius: 14px;
            color: var(--text-primary);
            font-size: 14px;
            outline: none;
            transition: all 0.2s;
            font-family: inherit;
        }
        .input-field:focus { border-color: var(--primary-cyan); box-shadow: 0 0 12px var(--accent-glow); }
        .terms-row {
            display: flex;
            align-items: flex-start;
            gap: 10px;
            margin: 12px 0 20px 0;
            width: 100%;
            font-size: 12px;
            color: var(--text-secondary);
            line-height: 1.4;
        }
        .terms-row input { accent-color: var(--primary-blue); margin-top: 2px; }
        .terms-row a { color: var(--primary-cyan); text-decoration: none; }
        .btn-primary {
            width: 100%;
            padding: 14px;
            background: linear-gradient(135deg, var(--primary-blue) 0%, var(--primary-cyan) 100%);
            color: #FFF;
            border: none;
            border-radius: 14px;
            font-size: 15px;
            font-weight: 600;
            cursor: pointer;
            transition: opacity 0.2s;
            font-family: inherit;
        }
        .btn-primary:hover { opacity: 0.92; }
        .auth-divider {
            display: flex;
            align-items: center;
            width: 100%;
            margin: 20px 0;
            color: var(--text-secondary);
            font-size: 12px;
        }
        .auth-divider::before, .auth-divider::after {
            content: "";
            flex: 1;
            height: 1px;
            background: var(--border-color);
        }
        .auth-divider span { padding: 0 12px; }
        .google-auth-btn {
            width: 100%;
            display: flex;
            align-items: center;
            justify-content: center;
            gap: 12px;
            background: #FFFFFF;
            color: #1F2937;
            padding: 12px;
            border-radius: 14px;
            font-weight: 600;
            font-size: 14px;
            text-decoration: none;
            transition: transform 0.2s, background-color 0.2s;
        }
        .google-auth-btn:hover { background: #F3F4F6; transform: translateY(-1px); }
        /* MAIN DASHBOARD */
        #chat-screen { flex-direction: row; }
        .sidebar {
            width: 280px;
            background: rgba(11, 14, 20, 0.85);
            backdrop-filter: blur(12px);
            border-right: 1px solid var(--border-color);
            display: flex;
            flex-direction: column;
            padding: 20px;
        }
        .brand-header {
            display: flex;
            align-items: center;
            gap: 12px;
            margin-bottom: 24px;
            padding-left: 4px;
        }
        .brand-header svg { width: 36px; height: 36px; }
        .brand-title { font-weight: 700; font-size: 20px; color: #FFF; }
        .new-chat-btn {
            background: var(--bg-surface);
            border: 1px solid var(--border-color);
            padding: 12px 16px;
            border-radius: 12px;
            color: var(--text-primary);
            display: flex;
            align-items: center;
            gap: 10px;
            cursor: pointer;
            font-size: 14px;
            font-weight: 600;
            transition: all 0.2s;
        }
        .new-chat-btn:hover { background: var(--bg-surface-hover); border-color: var(--primary-blue); }
        .chat-main { flex: 1; display: flex; flex-direction: column; background: var(--bg-surface); backdrop-filter: blur(10px); }
        .chat-header {
            padding: 18px 28px;
            border-bottom: 1px solid var(--border-color);
            display: flex;
            align-items: center;
            justify-content: space-between;
        }
        .live-mode-toggle {
            display: flex;
            align-items: center;
            gap: 8px;
            background: var(--bg-base);
            border: 1px solid var(--border-color);
            padding: 6px 14px;
            border-radius: 20px;
            font-size: 12px;
            color: var(--text-secondary);
            cursor: pointer;
        }
        .live-mode-toggle.active {
            border-color: var(--primary-cyan);
            color: var(--primary-cyan);
            background: rgba(0, 198, 255, 0.1);
        }
        .user-badge {
            font-size: 12px;
            background: var(--bg-base);
            border: 1px solid var(--border-color);
            padding: 6px 14px;
            border-radius: 20px;
            color: var(--text-secondary);
        }
        .logout-btn {
            background: transparent;
            border: 1px solid var(--border-color);
            color: var(--text-secondary);
            padding: 6px 14px;
            border-radius: 8px;
            cursor: pointer;
            font-size: 13px;
            font-family: inherit;
        }
        .logout-btn:hover { background: var(--bg-surface-hover); color: #FFF; }
        /* Welcome Empty View */
        .welcome-container {
            flex: 1;
            display: flex;
            flex-direction: column;
            justify-content: center;
            align-items: flex-start;
            max-width: 720px;
            margin: 0 auto;
            width: 100%;
            padding: 20px;
        }
        .welcome-icon-box {
            width: 56px;
            height: 56px;
            background: var(--bg-base);
            border: 1px solid var(--border-color);
            border-radius: 16px;
            display: flex;
            align-items: center;
            justify-content: center;
            margin-bottom: 20px;
        }
        .welcome-title {
            font-size: 28px;
            font-weight: 700;
            line-height: 1.3;
            margin-bottom: 24px;
            color: #FFF;
        }
        .welcome-title span {
            background: linear-gradient(135deg, var(--primary-cyan) 0%, var(--primary-blue) 100%);
            -webkit-background-clip: text;
            -webkit-text-fill-color: transparent;
        }
        .cards-label { font-size: 13px; color: var(--text-secondary); margin-bottom: 14px; font-weight: 600; }
        .action-cards { display: flex; flex-direction: column; gap: 12px; width: 100%; }
        .action-card {
            background: var(--bg-base);
            border: 1px solid var(--border-color);
            border-radius: 16px;
            padding: 16px 20px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            cursor: pointer;
            transition: all 0.2s;
        }
        .action-card:hover {
            border-color: var(--primary-blue);
            transform: translateY(-2px);
            box-shadow: 0 8px 20px rgba(0,0,0,0.3);
        }
        .card-left { display: flex; align-items: center; gap: 16px; }
        .card-icon {
            width: 40px;
            height: 40px;
            border-radius: 12px;
            background: rgba(0, 114, 255, 0.1);
            color: var(--primary-cyan);
            display: flex;
            align-items: center;
            justify-content: center;
        }
        .card-text h4 { font-size: 14px; font-weight: 600; color: #FFF; }
        .card-text p { font-size: 12px; color: var(--text-secondary); margin-top: 2px; }
        /* Chat Stream View */
        .chat-messages {
            flex: 1;
            overflow-y: auto;
            padding: 30px 20px;
            display: none;
            flex-direction: column;
            gap: 20px;
            max-width: 800px;
            margin: 0 auto;
            width: 100%;
        }
        .message { display: flex; gap: 14px; width: 100%; }
        .message.user-message { justify-content: flex-end; }
        .message.user-message .message-content {
            background: var(--bg-surface-hover);
            border: 1px solid var(--border-color);
            border-radius: 20px 20px 4px 20px;
            color: #FFF;
        }
        .message.zola-message .message-content {
            background: var(--bg-base);
            border: 1px solid var(--border-color);
            border-radius: 20px 20px 20px 4px;
            color: var(--text-primary);
            position: relative;
        }
        .avatar {
            width: 36px;
            height: 36px;
            border-radius: 12px;
            display: flex;
            align-items: center;
            justify-content: center;
            flex-shrink: 0;
        }
        .avatar.zola { background: var(--bg-base); border: 1px solid var(--border-color); }
        .message-content { padding: 14px 18px; font-size: 14px; line-height: 1.6; max-width: 85%; }
        .message-content p { margin-bottom: 8px; }
        .message-content p:last-child { margin-bottom: 0; }
        .message-content ul, .message-content ol { margin-left: 20px; margin-bottom: 8px; }
        .message-content li { margin-bottom: 4px; }
        .message-content strong { color: #FFF; font-weight: 600; }
        
        .audio-play-btn {
            background: transparent;
            border: none;
            color: var(--primary-cyan);
            cursor: pointer;
            margin-top: 10px;
            display: inline-flex;
            align-items: center;
            gap: 6px;
            font-size: 12px;
            font-weight: 600;
        }
        .audio-play-btn:hover { opacity: 0.8; }
        /* Animated Typing Dots inside Chat Bubble */
        .typing-dots {
            display: inline-flex;
            align-items: center;
            gap: 4px;
            margin-left: 6px;
        }
        .typing-dots span {
            width: 5px;
            height: 5px;
            background-color: var(--primary-cyan);
            border-radius: 50%;
            display: inline-block;
            animation: bounce 1.4s infinite ease-in-out both;
        }
        .typing-dots span:nth-child(1) { animation-delay: -0.32s; }
        .typing-dots span:nth-child(2) { animation-delay: -0.16s; }
        @keyframes bounce {
            0%, 80%, 100% { transform: scale(0); opacity: 0.3; }
            40% { transform: scale(1); opacity: 1; }
        }
        /* Input Dock */
        .chat-input-wrapper { padding: 20px; max-width: 800px; margin: 0 auto; width: 100%; }
        .chat-input-container {
            background: var(--bg-base);
            border: 1px solid var(--border-color);
            border-radius: 28px;
            display: flex;
            align-items: center;
            padding: 8px 14px;
            gap: 8px;
            box-shadow: 0 10px 30px rgba(0,0,0,0.4);
        }
        .chat-input-container:focus-within { border-color: var(--primary-cyan); }
        textarea {
            flex: 1;
            background: transparent;
            border: none;
            color: var(--text-primary);
            font-family: inherit;
            font-size: 14px;
            resize: none;
            padding: 8px 4px;
            max-height: 150px;
            outline: none;
        }
        .tool-btn {
            background: transparent;
            border: none;
            color: var(--text-secondary);
            width: 36px;
            height: 36px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            cursor: pointer;
            transition: all 0.2s;
            flex-shrink: 0;
        }
        .tool-btn:hover { background: var(--bg-surface-hover); color: #FFF; }
        .tool-btn.active { color: #EF4444; animation: pulse 1.5s infinite; background: rgba(239, 68, 68, 0.15); }
        .send-btn {
            background: linear-gradient(135deg, var(--primary-blue) 0%, var(--primary-cyan) 100%);
            color: white;
            border: none;
            width: 38px;
            height: 38px;
            border-radius: 50%;
            display: flex;
            align-items: center;
            justify-content: center;
            cursor: pointer;
            flex-shrink: 0;
        }
        .send-btn:disabled { opacity: 0.4; cursor: not-allowed; }
        .attachment-preview {
            font-size: 12px;
            color: var(--primary-cyan);
            margin-bottom: 8px;
            display: none;
            align-items: center;
            gap: 8px;
            background: rgba(0,198,255,0.1);
            padding: 6px 12px;
            border-radius: 20px;
            width: fit-content;
        }
        /* Camera Modal */
        #camera-modal { display:none; position:fixed; top:0; left:0; width:100%; height:100%; background:rgba(0,0,0,0.85); z-index:3000; align-items:center; justify-content:center; flex-direction:column; }
        #webcam-video { width: 100%; max-width: 500px; border-radius: 16px; transform: scaleX(-1); border: 1px solid var(--border-color); }
        @keyframes fadeInScale {
            0% { opacity: 0; transform: scale(0.92); }
            100% { opacity: 1; transform: scale(1); }
        }
        @keyframes pulse { 0% { opacity: 1; } 50% { opacity: 0.4; } 100% { opacity: 1; } }
        html {
            width: 100%;
            max-width: 100%;
            overflow-x: clip;
        }
        body {
            width: 100%;
            max-width: 100%;
            overflow-x: clip;
        }
        *, *::before, *::after {
            box-sizing: border-box;
        }
        .screen {
            width: 100%;
            max-width: 100%;
            min-width: 0;
        }
        .screen > * {
            min-width: 0;
        }
        .chat-messages,
        .chat-input-wrapper {
            width: 100%;
            max-width: 800px;
            min-width: 0;
        }
        .message {
            min-width: 0;
            max-width: 100%;
        }
        .message-content {
            min-width: 0;
            max-width: 85%;
            overflow-wrap: anywhere;
            word-break: normal;
        }
        .message-content img,
        .message-content video,
        .message-content table {
            max-width: 100%;
        }
        .message-content pre {
            max-width: 100%;
            overflow-x: auto;
        }
        .message-content pre code {
            overflow-wrap: normal;
        }
        .chat-input-container {
            width: 100%;
            min-width: 0;
            max-width: 100%;
        }
        .chat-input-container textarea {
            width: 100%;
            min-width: 0;
        }
        /* Small phone screens */
        @media (max-width: 600px) {
            .chat-messages {
                padding: 16px 10px;
                gap: 14px;
            }
            .chat-input-wrapper {
                padding: 10px;
            }
            .message {
                gap: 8px;
            }
            .message-content {
                max-width: calc(100% - 42px);
                padding: 12px;
                font-size: 14px;
            }
            .avatar {
                flex-shrink: 0;
                width: 30px;
                height: 30px;
            }
            .chat-input-container {
                padding: 6px 8px;
                gap: 4px;
            }
            .tool-btn {
                width: 32px;
                height: 32px;
                flex-shrink: 0;
            }
            .send-btn {
                width: 36px;
                height: 36px;
                flex-shrink: 0;
            }
            textarea {
                font-size: 16px;
            }
        }
        @media screen and (max-width: 600px) {
    html,
    body {
        width: 100%;
        max-width: 100%;
        overflow-x: hidden;
    }
    #chat-screen {
        width: 100%;
        max-width: 100%;
        min-width: 0;
        flex-direction: column;
    }
    /* Remove the oversized desktop sidebar */
    #chat-screen .sidebar {
        display: none !important;
    }
    /* Let the main chat use the entire screen */
    #chat-screen .chat-main {
        width: 100%;
        max-width: 100%;
        min-width: 0;
        height: 100%;
        flex: 1 1 auto;
    }
    /* Fit the header controls on a narrow screen */
    #chat-screen .chat-header {
        padding: 12px;
        gap: 8px;
        flex-wrap: wrap;
    }
    #chat-screen .chat-header > * {
        min-width: 0;
        max-width: 100%;
    }
    /* Use the full available width for dashboard content */
    #chat-screen .chat-messages,
    #chat-screen .chat-input-wrapper {
        width: 100%;
        max-width: 100%;
        min-width: 0;
        padding-left: 12px;
        padding-right: 12px;
    }
    #chat-screen .message {
        min-width: 0;
        max-width: 100%;
    }
    #chat-screen .message-content {
        min-width: 0;
        max-width: calc(100% - 38px);
        overflow-wrap: anywhere;
    }
    /* Keep feature cards from stretching beyond the screen */
    #chat-screen .action-cards,
    #chat-screen .action-card,
    #chat-screen .card-left,
    #chat-screen .welcome-view {
        width: 100%;
        max-width: 100%;
        min-width: 0;
    }
    #chat-screen .card-left {
        gap: 10px;
    }
    #chat-screen .chat-input-container {
        width: 100%;
        min-width: 0;
        padding: 6px;
        gap: 4px;
    }
    #chat-screen .chat-input-container textarea {
        flex: 1 1 auto;
        width: 100%;
        min-width: 0;
        font-size: 16px;
    }
}
    </style>
</head>
<body>
    <svg style="display:none;">
        <symbol id="zola-logo" viewBox="0 0 100 100">
            <defs>
                <linearGradient id="zolaGrad" x1="0%" y1="0%" x2="100%" y2="100%">
                    <stop offset="0%" stop-color="#00C6FF"/>
                    <stop offset="100%" stop-color="#0052D4"/>
                </linearGradient>
            </defs>
            <rect x="19" y="32" width="10" height="24" rx="5" fill="url(#zolaGrad)"/>
            <rect x="71" y="32" width="10" height="24" rx="5" fill="url(#zolaGrad)"/>
            <rect x="48.5" y="10" width="3" height="11" rx="1.5" fill="url(#zolaGrad)"/>
            <circle cx="50" cy="8" r="5.5" fill="url(#zolaGrad)"/>
            <path d="M 25,44 C 25,26 36,18 50,18 C 64,18 75,26 75,44 C 75,60 64,68 50,68 C 45,68 41,71 37,76 C 38.5,70 41,67 41,65 C 31,63 25,55 25,44 Z" fill="url(#zolaGrad)"/>
            <ellipse cx="50" cy="43" rx="20" ry="15" fill="#FFFFFF"/>
            <ellipse cx="50" cy="43" rx="17.5" ry="12.8" fill="#0B0E14"/>
            <path d="M 39,43 C 39,37 45,37 45,43" stroke="#00C6FF" stroke-width="2.8" stroke-linecap="round" fill="none"/>
            <path d="M 55,43 C 55,37 61,37 61,43" stroke="#00C6FF" stroke-width="2.8" stroke-linecap="round" fill="none"/>
            <path d="M 45,49 Q 50,53 55,49" stroke="#00C6FF" stroke-width="2.5" stroke-linecap="round" fill="none"/>
        </symbol>
    </svg>
    <div id="camera-modal">
        <video id="webcam-video" autoplay playsinline></video>
        <canvas id="webcam-canvas" style="display:none;"></canvas>
        <div style="margin-top: 20px; display: flex; gap: 12px;">
            <button class="btn-primary" onclick="capturePhoto()" style="width: 140px;">Capture</button>
            <button class="btn-primary" onclick="closeCamera()" style="background: #27272A; width: 140px;">Cancel</button>
        </div>
    </div>
    <!-- 1. SPLASH SCREEN -->
    <div id="splash-screen" class="screen active">
        <div class="splash-logo-container">
            <svg class="splash-logo"><use href="#zola-logo"/></svg>
            <div class="splash-title">Zola</div>
            <div class="splash-subtitle">AI-Powered Assistant</div>
        </div>
    </div>
    <!-- 2. AUTH SCREEN -->
    <div id="auth-screen" class="screen">
        <div class="auth-card">
            <svg class="auth-logo-badge"><use href="#zola-logo"/></svg>
            <div class="auth-header">
                <h1>Sign Up</h1>
                <p>Let's create your account</p>
            </div>
            <div class="input-group">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
                <input type="text" class="input-field" placeholder="Name">
            </div>
            <div class="input-group">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 4h16c1.1 0 2 .9 2 2v12c0 1.1-.9 2-2 2H4c-1.1 0-2-.9-2-2V6c0-1.1.9-2 2-2z"/><polyline points="22,6 12,13 2,6"/></svg>
                <input type="email" class="input-field" placeholder="Email">
            </div>
            <div class="input-group">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
                <input type="password" class="input-field" placeholder="Password">
            </div>
            <div class="terms-row">
                <input type="checkbox" id="terms-check" checked>
                <label for="terms-check">By tapping here you agree to our <a href="#">Terms & Conditions</a> & <a href="#">Privacy Policy</a></label>
            </div>
            <button class="btn-primary" onclick="window.location.href='/login'">Sign Up</button>
            <div class="auth-divider"><span>OR</span></div>
            <a href="/login" class="google-auth-btn">
                <svg width="20" height="20" viewBox="0 0 24 24">
                    <path fill="#4285F4" d="M23.745 12.27c0-.7-.06-1.4-.19-2.07H12v4.51h6.6c-.29 1.52-1.14 2.82-2.4 3.68v3.05h3.88c2.27-2.09 3.665-5.17 3.665-9.17z"/>
                    <path fill="#34A853" d="M12 24c3.24 0 5.95-1.08 7.93-2.91l-3.88-3.05c-1.08.72-2.45 1.16-4.05 1.16-3.12 0-5.77-2.1-6.72-4.93H1.26v3.15C3.25 21.3 7.31 24 12 24z"/>
                    <path fill="#FBBC05" d="M5.28 14.27c-.25-.72-.38-1.49-.38-2.27s.13-1.55.38-2.27V6.58H1.26C.46 8.17 0 10.02 0 12s.46 3.83 1.26 5.42l4.02-3.15z"/>
                    <path fill="#EA4335" d="M12 4.75c1.77 0 3.35.61 4.6 1.8l3.42-3.42C17.95 1.19 15.24 0 12 0 7.31 0 3.25 2.7 1.26 6.58l4.02 3.15c.95-2.83 3.6-4.98 6.72-4.98z"/>
                </svg>
                Sign in with Google
            </a>
        </div>
    </div>
    <!-- 3. CHAT DASHBOARD -->
    <div id="chat-screen" class="screen">
        <div class="sidebar">
            <div class="brand-header">
                <svg><use href="#zola-logo"/></svg>
                <div class="brand-title">Zola</div>
            </div>
            <button class="new-chat-btn" onclick="startNewChat()">
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
                New Chat
            </button>
        </div>
        <div class="chat-main">
            <div class="chat-header">
                <div style="font-weight:600;">Personal Assistant</div>
                <div style="display:flex; align-items:center; gap:12px;">
                    <div class="live-mode-toggle" id="live-mode-toggle" onclick="toggleLiveMode()">
                        <span>🎙️ Live Voice</span>
                    </div>
                    <div class="user-badge" id="active-user-display">User Loading...</div>
                    <button class="logout-btn" onclick="logout()">Log Out</button>
                </div>
            </div>
            <div class="welcome-container" id="welcome-view">
                <div class="welcome-icon-box">
                    <svg width="28" height="28"><use href="#zola-logo"/></svg>
                </div>
                <div class="welcome-title">
                    Hey <span id="welcome-user-name">there</span>, ready to boost your <span>productivity</span>?
                </div>
                <div class="cards-label">Things you can do</div>
                <div class="action-cards">
                    <div class="action-card" onclick="quickPrompt('Schedule a meeting with my team for tomorrow at 3pm')">
                        <div class="card-left">
                            <div class="card-icon">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>
                            </div>
                            <div class="card-text">
                                <h4>Schedule a Meeting</h4>
                                <p>Set up Google Calendar & Meet links automatically</p>
                            </div>
                        </div>
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/></svg>
                    </div>
                    <div class="action-card" onclick="quickPrompt('Search my Google Drive for recent project proposals')">
                        <div class="card-left">
                            <div class="card-icon">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>
                            </div>
                            <div class="card-text">
                                <h4>Search My Drive</h4>
                                <p>Locate, read, and summarize PDFs or Docs</p>
                            </div>
                        </div>
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="5" y1="12" x2="19" y2="12"/><polyline points="12 5 19 12 12 19"/></svg>
                    </div>
                </div>
            </div>
            <div class="chat-messages" id="chat-messages"></div>
            <div class="chat-input-wrapper">
                <div class="attachment-preview" id="attachment-preview">
                    <span id="attachment-name">📎 File attached</span>
                    <button style="background:none; border:none; color:inherit; cursor:pointer;" onclick="clearAttachment()">✕</button>
                </div>
                <div class="chat-input-container">
                    <input type="file" id="file-input" style="display:none;" onchange="handleFileSelected(event)">
                    <button class="tool-btn" title="Attach File" onclick="document.getElementById('file-input').click()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg>
                    </button>
                    <button class="tool-btn" title="Take Photo" onclick="openCamera()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z"/><circle cx="12" cy="13" r="4"/></svg>
                    </button>
                   
                    <textarea id="message-input" rows="1" placeholder="Ask Zola anything..." oninput="this.style.height = '';this.style.height = this.scrollHeight + 'px'"></textarea>
                   
                    <button class="tool-btn" id="mic-btn" title="Voice Input" onclick="toggleVoice()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/></svg>
                    </button>
                    <button class="send-btn" id="send-btn" onclick="handleSend()">
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>
                    </button>
                </div>
            </div>
        </div>
    </div>
    <script>
        let currentUserId = 'default';
        let currentUserName = 'Victor John';
        let currentAttachment = null;
        let isRecording = false;
        let shouldKeepListening = false;
        let recognition = null;
        let liveModeActive = false;
        let videoStream = null;
        let activeSpeechUtterance = null;
       
        window.onload = function() {
            setTimeout(() => {
                document.getElementById('splash-screen').classList.remove('active');
                if (currentUserId && currentUserId !== 'default' && currentUserId !== '') {
                    document.getElementById('chat-screen').classList.add('active');
                    
                    const firstName = currentUserName ? currentUserName.trim().split(' ')[0] : 'User';
                    document.getElementById('active-user-display').innerText = firstName;
                    document.getElementById('welcome-user-name').innerText = firstName;
                } else {
                    document.getElementById('auth-screen').classList.add('active');
                }
            }, 1200);
            // Pre-warm SpeechSynthesis voices
            if ('speechSynthesis' in window) {
                window.speechSynthesis.onvoiceschanged = function() {
                    window.speechSynthesis.getVoices();
                };
            }
        };
       
        function logout() { window.location.href = '/logout'; }
       
        function quickPrompt(text) {
            document.getElementById('message-input').value = text;
            handleSend();
        }
       
        function startNewChat() {
            document.getElementById('chat-messages').style.display = 'none';
            document.getElementById('chat-messages').innerHTML = '';
            document.getElementById('welcome-view').style.display = 'flex';
        }
        function toggleVoice() {
            if (isRecording) {
                shouldKeepListening = false;
                stopVoice();
            } else {
                shouldKeepListening = true;
                startVoiceRecognition();
            }
        }
        function startVoiceRecognition() {
            const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
            if (!SpeechRecognition) { alert("Speech recognition is not supported in this browser."); return; }
            if (!recognition) {
                recognition = new SpeechRecognition();
                recognition.continuous = true;
                recognition.interimResults = true;
                recognition.onstart = function() {
                    isRecording = true;
                    document.getElementById('mic-btn').classList.add('active');
                };
                recognition.onresult = function(e) {
                    let fullTranscript = '';
                    for (let i = 0; i < e.results.length; i++) {
                        fullTranscript += e.results[i][0].transcript;
                    }
                    if (fullTranscript) {
                        const msgInput = document.getElementById('message-input');
                        msgInput.value = fullTranscript;
                        msgInput.style.height = '';
                        msgInput.style.height = msgInput.scrollHeight + 'px';
                    }
                };
                recognition.onerror = function(event) {
                    if (event.error === 'no-speech') return;
                    console.warn("Speech recognition error:", event.error);
                };
                recognition.onend = function() {
                    if (shouldKeepListening) {
                        try { recognition.start(); } catch(e){}
                    } else {
                        isRecording = false;
                        document.getElementById('mic-btn').classList.remove('active');
                    }
                };
            }
            try { recognition.start(); } catch(e){}
        }
        function stopVoice() {
            shouldKeepListening = false;
            if (recognition) {
                try { recognition.stop(); } catch(e){}
            }
            isRecording = false;
            document.getElementById('mic-btn').classList.remove('active');
        }
        /* DYNAMIC NATURAL / HUMAN VOICE SELECTOR */
        function getBestHumanVoice() {
            const voices = window.speechSynthesis.getVoices();
            if (!voices || voices.length === 0) return null;
            
            // Priority list of realistic, natural-sounding voice models across devices
            const priorityNames = [
                'Google US English',
                'Google UK English Female',
                'Microsoft Jenny Online (Natural) - English (United States)',
                'Microsoft Aria Online (Natural) - English (United States)',
                'Microsoft Guy Online (Natural) - English (United States)',
                'Samantha',
                'Victoria',
                'Karen',
                'Daniel',
                'Alex'
            ];
            
            for (const name of priorityNames) {
                const match = voices.find(v => v.name.includes(name) || v.name === name);
                if (match) return match;
            }
            // Fallback to any voice with 'Natural', 'Neural', or 'Google' in English
            const naturalEnglish = voices.find(v => v.lang.startsWith('en') && (v.name.includes('Natural') || v.name.includes('Neural') || v.name.includes('Google')));
            if (naturalEnglish) return naturalEnglish;
            // Fallback to standard English voice
            const englishVoice = voices.find(v => v.lang.startsWith('en-US') || v.lang.startsWith('en-GB') || v.lang.startsWith('en'));
            if (englishVoice) return englishVoice;
            return voices[0];
        }
        /* HUMAN-LIKE TEXT TO SPEECH ENGINE */
        function playResponseAudio(text, btnElement) {
            if (!('speechSynthesis' in window)) {
                alert("Text-to-speech is not supported in this browser.");
                return;
            }
            if (window.speechSynthesis.speaking || window.speechSynthesis.pending) {
                window.speechSynthesis.cancel();
                if (btnElement) btnElement.innerHTML = '🔊 Play Response';
                return;
            }
            // Remove HTML, markdown tags, and formatting symbols for clear speech
            const cleanText = text.replace(/<[^>]*>/g, '').replace(/[*_#`~]/g, '').trim();
            if (!cleanText) return;
            window.speechSynthesis.cancel();
            activeSpeechUtterance = new SpeechSynthesisUtterance(cleanText);
            
            // Select natural voice & adjust cadence
            const bestVoice = getBestHumanVoice();
            if (bestVoice) {
                activeSpeechUtterance.voice = bestVoice;
            }
            activeSpeechUtterance.rate = 0.98; // Realistic conversational speed
            activeSpeechUtterance.pitch = 1.02; // Warm inflection
            if (btnElement) btnElement.innerHTML = '⏹️ Stop Playing';
            activeSpeechUtterance.onend = function() {
                if (btnElement) btnElement.innerHTML = '🔊 Play Response';
                if (liveModeActive) {
                    toggleVoice();
                }
            };
            activeSpeechUtterance.onerror = function(e) {
                console.error("TTS Error:", e);
                if (btnElement) btnElement.innerHTML = '🔊 Play Response';
            };
            window.speechSynthesis.speak(activeSpeechUtterance);
        }
        /* Live Chat Hands-Free Mode */
        function toggleLiveMode() {
            liveModeActive = !liveModeActive;
            const liveBtn = document.getElementById('live-mode-toggle');
            if (liveModeActive) {
                liveBtn.classList.add('active');
                liveBtn.innerHTML = '🎙️ Live Voice (ON)';
                toggleVoice();
            } else {
                liveBtn.classList.remove('active');
                liveBtn.innerHTML = '🎙️ Live Voice';
                stopVoice();
                if (window.speechSynthesis) window.speechSynthesis.cancel();
            }
        }
        function handleFileSelected(event) {
            const file = event.target.files[0];
            if (!file) return;
            const reader = new FileReader();
            reader.onload = function(e) {
                currentAttachment = { name: file.name, type: file.type, base64: e.target.result.split(',')[1] };
                document.getElementById('attachment-preview').style.display = 'flex';
                document.getElementById('attachment-name').innerText = '📎 ' + file.name;
            };
            reader.readAsDataURL(file);
        }
       
        function clearAttachment() {
            currentAttachment = null;
            document.getElementById('attachment-preview').style.display = 'none';
            document.getElementById('file-input').value = '';
        }
       
        async function openCamera() {
            document.getElementById('camera-modal').style.display = 'flex';
            try {
                videoStream = await navigator.mediaDevices.getUserMedia({ video: true });
                document.getElementById('webcam-video').srcObject = videoStream;
            } catch (err) {
                alert("Camera access denied: " + err.message);
                closeCamera();
            }
        }
       
        function closeCamera() {
            document.getElementById('camera-modal').style.display = 'none';
            if (videoStream) { videoStream.getTracks().forEach(t => t.stop()); videoStream = null; }
        }
       
        function capturePhoto() {
            const video = document.getElementById('webcam-video');
            const canvas = document.getElementById('webcam-canvas');
            canvas.width = video.videoWidth; canvas.height = video.videoHeight;
            const ctx = canvas.getContext('2d');
            ctx.translate(canvas.width, 0); ctx.scale(-1, 1);
            ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
            currentAttachment = { name: "webcam-capture.jpg", type: "image/jpeg", base64: canvas.toDataURL('image/jpeg').split(',')[1] };
            document.getElementById('attachment-preview').style.display = 'flex';
            document.getElementById('attachment-name').innerText = '📸 webcam-capture.jpg';
            closeCamera();
        }
        /* CHAT INTERFACE TYPING INDICATOR CONTROLLERS */
        function showTypingIndicator() {
            document.getElementById('welcome-view').style.display = 'none';
            const chatMessages = document.getElementById('chat-messages');
            chatMessages.style.display = 'flex';
            
            let indicator = document.getElementById('typing-indicator-bubble');
            if (!indicator) {
                indicator = document.createElement('div');
                indicator.id = 'typing-indicator-bubble';
                indicator.className = 'message zola-message';
                indicator.innerHTML = `
                    <div class="avatar zola"><svg width="24" height="24"><use href="#zola-logo"/></svg></div>
                    <div class="message-content" style="display: flex; align-items: center; font-style: italic; color: var(--text-secondary);">
                        Zola is typing<div class="typing-dots"><span></span><span></span><span></span></div>
                    </div>
                `;
            }
            chatMessages.appendChild(indicator);
            chatMessages.scrollTop = chatMessages.scrollHeight;
        }
        function hideTypingIndicator() {
            const indicator = document.getElementById('typing-indicator-bubble');
            if (indicator && indicator.parentNode) {
                indicator.parentNode.removeChild(indicator);
            }
        }
        /* APPEND MESSAGE WITH MARKDOWN PARSER & DOM BINDINGS */
        function appendMessage(content, sender) {
            hideTypingIndicator();
            document.getElementById('welcome-view').style.display = 'none';
            const chatMessages = document.getElementById('chat-messages');
            chatMessages.style.display = 'flex';
            
            const messageDiv = document.createElement('div');
            const isUser = sender === 'user';
            messageDiv.className = 'message ' + (isUser ? 'user-message' : 'zola-message');
            const avatarHtml = isUser ? '' : `<div class="avatar zola"><svg width="24" height="24"><use href="#zola-logo"/></svg></div>`;
            
            let displayHtml = '';
            if (isUser) {
                displayHtml = content.replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\\n/g, "<br>");
            } else {
                displayHtml = (typeof marked !== 'undefined') ? marked.parse(content) : content;
            }
            const contentDiv = document.createElement('div');
            contentDiv.className = 'message-content';
            contentDiv.innerHTML = displayHtml;
            
            if (!isUser) {
                const audioBtn = document.createElement('button');
                audioBtn.className = 'audio-play-btn';
                audioBtn.innerHTML = '🔊 Play Response';
                
                audioBtn.onclick = function() {
                    playResponseAudio(content, audioBtn);
                };
                
                contentDiv.appendChild(document.createElement('br'));
                contentDiv.appendChild(audioBtn);
            }
            messageDiv.innerHTML = avatarHtml;
            messageDiv.appendChild(contentDiv);
            chatMessages.appendChild(messageDiv);
            chatMessages.scrollTop = chatMessages.scrollHeight;
            if (!isUser && liveModeActive) {
                playResponseAudio(content, contentDiv.querySelector('.audio-play-btn'));
            }
        }
       
        async function handleSend() {
            stopVoice();
            const messageInput = document.getElementById('message-input');
            const text = messageInput.value.trim();
            if (!text && !currentAttachment) return;
            
            appendMessage(text || "[Attached File]", 'user');
            const payload = { user_id: currentUserId, message: text, attachment: currentAttachment };
            
            messageInput.value = '';
            messageInput.style.height = 'auto';
            clearAttachment();
            
            document.getElementById('send-btn').disabled = true;
            showTypingIndicator();
            try {
                const response = await fetch('/api/chat', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                const data = await response.json();
                hideTypingIndicator();
                document.getElementById('send-btn').disabled = false;
                
                if (data.status === 'success') {
                    appendMessage(data.response, 'zola');
                } else {
                    appendMessage("Error: " + data.message, 'zola');
                }
            } catch (err) {
                hideTypingIndicator();
                document.getElementById('send-btn').disabled = false;
                appendMessage("Failed to reach server: " + err.message, 'zola');
            }
        }
       
        document.getElementById('message-input').addEventListener('keydown', function(e) {
            if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                handleSend();
            }
        });
    </script>
</body>
</html>
"""
# ========================================================
# FLASK API ENDPOINTS
# ========================================================
@app.route("/")
def dashboard():
    current_user_id = session.get('user_id', '')
    current_user_name = session.get('user_name', 'User')
    dynamic_html = HOME_HTML.replace(
        "let currentUserId = 'default';",
        f"let currentUserId = '{current_user_id}';"
    ).replace(
        "let currentUserName = 'User';",
        f"let currentUserName = '{current_user_name}';"
    )
    return dynamic_html
@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json() or {}
    user_id = session.get("user_id")
    user_message = data.get('message', '')
    attachment = data.get('attachment')
   
    if not user_id:
        return jsonify({
            "status": "error",
            "message": "User not authenticated. Please sign in with Google."
        })
       
    user_message = data.get("message", "")
    attachment = data.get("attachment")
    token_path = os.path.join("tokens", f"{user_id}.json")
   
    if not os.path.exists(token_path):
        return jsonify({
            "status": "error",
            "message": f"Google Workspace credentials token for '{user_id}' was not found. Please sign in with Google."
        })
       
    if attachment:
        LATEST_ATTACHMENTS[user_id] = attachment
       
    try:
        agent = create_agent_for_user(user_id)
        if not agent:
            return jsonify({"status": "error", "message": "Failed to initialize agent for user."})
           
        config = {"configurable": {"thread_id": user_id}}
        result = agent.invoke({"messages": [("user", user_message)]}, config=config)
       
        last_message = result["messages"][-1].content
        return jsonify({"status": "success", "response": last_message})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})
if __name__ == "__main__":
    bg_thread = threading.Thread(target=run_autonomous_background_engine, daemon=True)
    bg_thread.start()
    print("Starting Zola Server...")
    print("Dashboard available at: http://127.0.0.1:5000")
    app.run(host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "5000")), debug=False, use_reloader=False)
