# Zola – AI personal assistant

A Flask web app that connects to a user's Gmail, Google Calendar and Google Drive, with a Groq-hosted model running a LangGraph agent.

## What's in here

| File | What it does |
|---|---|
| `whatsapp_agent.py` | Web server: sign-in, pages, API routes. (Name kept so your Render start command still works.) |
| `zola_agent.py` | The agent: tools, system prompt, attachments, confirm-before-sending, chat history |
| `zola_engine.py` | Background loop: reminders, inbox alerts, notifications |
| `zola_storage.py` | Saves users, tokens, reminders, chats and notifications in Postgres (or SQLite locally) |
| `zola_config.py` | Settings, all read from environment variables |
| `zola_push.py` | Push notifications to phones/computers (Web Push) |
| `zola_voice.py` | Natural text-to-speech for spoken replies |
| `zola_llm.py` | Which AI model is used, and automatic fallback when one hits a rate limit |
| `zola_routines.py` | Routines: things Zola does on its own at set times |
| `zola_calls.py` | Phone calls through Twilio (Zola speaks, you can talk back) |
| `zola_whatsapp.py` | WhatsApp alerts through Meta's WhatsApp Cloud API |
| `static/hud.js` | The full-screen live-voice interface |
| `static/sw.js`, `static/manifest.webmanifest`, `static/icons/` | Lets Zola show notifications and be installed on a home screen |
| `whatsapp_agent_test.py` | Thin wrapper so an older start command that points at this file still works |
| `.env.example` | List of every setting, with no values |
| `templates/index.html`, `static/` | The frontend |
| `landing/` | The public landing page, deployed separately as a free Render Static Site (see `landing/README.md`) |

## Deploy on Render

### 1. Rotate the old keys first
The old code had live keys written into it. Create new ones and delete the old ones:
- Groq: console.groq.com → API Keys
- Fireflies: app.fireflies.ai → Integrations → Fireflies API
- Google OAuth client secret: Google Cloud Console → APIs & Services → Credentials → your OAuth client → reset secret
- Firebase service account: Firebase console → Project settings → Service accounts → generate a new key, then delete the old key in Google Cloud IAM
- Also revoke the old saved Google sign-in at myaccount.google.com/permissions (remove "Zola"), then sign in again.

### 2. Add a Postgres database
Render → New → PostgreSQL. Copy its **Internal Database URL**.

### 3. Environment variables (Render → your service → Environment)

| Variable | Required | Value |
|---|---|---|
| `FLASK_SECRET_KEY` | yes | A long random string: `python -c "import secrets; print(secrets.token_hex(32))"` |
| `ANTHROPIC_API_KEY` | recommended | Your Claude API key (console.anthropic.com > API keys). With it, Claude Haiku 5.5 does the chatting and reads photos |
| `CLAUDE_MODEL` | optional | Default `claude-haiku-5-5` |
| `CLAUDE_EFFORT` | optional | How hard Claude thinks: `low` (default, fastest, best for voice), `medium` or `high` |
| `AGENT_MODEL` | optional | Model for the specialist agents (career, leads, research, your own). Default `claude-sonnet-5-5` when Claude is on; set `claude-haiku-5-5` to save money |
| `GROQ_API_KEY` | recommended | Groq key. With Claude on, Groq screens new email and is the backup if Claude is busy. Without Claude, Groq does everything |
| `DATABASE_URL` | yes | The Postgres Internal Database URL |
| `GOOGLE_CLIENT_SECRETS_JSON` | yes* | The whole contents of `client_secrets.json` (*or upload it as a Secret File named `client_secrets.json`) |
| `OAUTH_REDIRECT_URI` | optional | Defaults to Render's own URL + `/oauth2callback`, i.e. `https://zola-deploy.onrender.com/oauth2callback`. Whatever it is must be listed in Google Cloud Console → your OAuth client → Authorized redirect URIs. |
| `FIREFLIES_API_KEY` | optional | Your new Fireflies key |
| `FIREFLIES_OWNER_EMAILS` | optional | Emails allowed to use the meeting notetaker, comma-separated. The key is for one Fireflies account, so only these people get it. If you leave it empty, Zola uses `ZOLA_ADMIN_EMAILS`, or your sign-in when `ALLOWED_EMAILS` has just one address. |
| `ZOLA_OWNER_EMAILS` | optional | Who can use Notion, Figma and Trello (one key each for your accounts). Empty = `ZOLA_ADMIN_EMAILS`, or your sign-in when `ALLOWED_EMAILS` has one address. |
| `NOTION_API_KEY` | optional | Notion internal integration secret |
| `NOTION_PARENT_PAGE` | optional | Link to the Notion page new pages go under when you don't name one |
| `FIGMA_TOKEN` | optional | Figma personal access token (expires within 90 days) |
| `FIGMA_TEAM_ID` | optional | The number after `/team/` in your Figma team link, so Zola can list projects and files |
| `TRELLO_API_KEY`, `TRELLO_TOKEN` | optional | From trello.com/power-ups/admin |
| `CANVA_CLIENT_ID`, `CANVA_CLIENT_SECRET` | optional | From your Canva integration; each person then taps Connect Canva in Settings > Apps |
| `SIMLI_API_KEY` | optional | Turns on the realistic talking face in live voice (simli.com). Only the owner account (`ZOLA_OWNER_EMAILS`) gets it |
| `SIMLI_FACE_ID` | optional | Default face. Each person can also paste their own face ID in Settings > Voice |
| `SIMLI_IDLE_SECONDS` | optional | Close the face after this many quiet seconds (default 120). Simli bills per minute it's open |
| `SIMLI_MAX_MINUTES` | optional | Longest single face session (default 30) |
| `ALLOWED_EMAILS` | optional | Comma-separated list of who may sign in. Empty means any Google account. |
| `FIREBASE_SERVICE_ACCOUNT_JSON` | optional | For phone push notifications later (or Secret File `firebase_service_account.json`) |
| `LLM_MODEL` | optional | Main model. Defaults to `openai/gpt-oss-120b`. **If you set `GROQ_MODEL=qwen/qwen3.8-27b` on Render before, delete it** (see "AI model" below) |
| `LLM_FALLBACK_MODELS` | optional | Backup model(s) tried when the main one is rate limited. Default `openai/gpt-oss-20b` |
| `LLM_TRIAGE_MODEL` | optional | Model that screens new email. Default `openai/gpt-oss-20b` (its own rate limit, so it doesn't eat the chat model's quota) |
| `LLM_REASONING_EFFORT` | optional | `low` (default), `medium` or `high`. Lower = fewer tokens per request |
| `ZOLA_HISTORY_CHARS` | optional | How much past conversation is sent with each request (default 16000 characters) |
| `LLM_PROVIDER` / `LLM_BASE_URL` / `LLM_API_KEY` | optional | To use a non-Groq model, set `LLM_PROVIDER=openai_compatible` plus the provider's base URL, key and `LLM_MODEL` (works with OpenAI, OpenRouter, Google Gemini's OpenAI-compatible endpoint, and others) |
| `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `TWILIO_FROM_NUMBER` | optional | Turns on phone calls (see "Phone calls" below) |
| `TWILIO_SPEECH_LANGUAGE` | optional | How Twilio understands you on calls. Default `en-NG` (Nigerian English) |
| `ZOLA_MAX_CALLS_PER_DAY` | optional | Safety cap on calls per user per day (default 6) |
| `WHATSAPP_TOKEN` / `WHATSAPP_PHONE_NUMBER_ID` / `WHATSAPP_TEMPLATE` | optional | Turns on WhatsApp alerts (see "WhatsApp" below) |
| `ZOLA_LANDING_ORIGINS` | optional | Address of the landing page (e.g. `https://zola-landing.onrender.com`), so only it can send early-access sign-ups |
| `ZOLA_ADMIN_EMAILS` | optional | Your email: you're notified of each sign-up and can ask Zola "who's on the waitlist?" |
| `ELEVENLABS_API_KEY` | optional | Adds a "Premium · ElevenLabs" voice. Without it, Zola uses free Microsoft neural voices |
| `ELEVENLABS_VOICE_ID` | optional | Which ElevenLabs voice to use (default George, `JBFqnCBsd6RMkjVDRZzb`) |
| `DEEPGRAM_API_KEY` | optional | Much more accurate voice input (Deepgram Nova-3). The key needs Member permissions. Without it, Zola uses the browser's own speech recognition |
| `ZOLA_TTS_VOICE` | optional | Default free voice for new users (default `en-US-AvaMultilingualNeural`) |
| `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` / `VAPID_SUBJECT` | optional | Push notification keys. Leave empty: Zola generates and stores a pair automatically |
| `LLM_VISION_MODEL` | optional | Model used to describe photos. Default `qwen/qwen3.8-27b`; run `check_models.py` to see what your key offers |
| `ZOLA_DEFAULT_TIMEZONE` | optional | Defaults to `Africa/Lagos` (each user's browser timezone is picked up automatically) |

### 4. Build and start commands
- Build: `pip install -r requirements.txt`
- Start: `gunicorn whatsapp_agent:app --workers 1 --threads 8 --timeout 180 --bind 0.0.0.0:$PORT`

If your current start command points at `whatsapp_agent_test.py`, it still works: that file now just loads the app from `whatsapp_agent.py`. Using gunicorn is still better than `python …`.

Keep `--workers 1`, because the reminder engine runs inside the web process and a second worker would send every alert twice.

### Background alerts and push notifications
- Every ~2 minutes Zola checks each user's inbox. In **Smart** mode (the default), the AI reads new unread mail (skipping Gmail's Promotions/Social tabs) and alerts only on what matters, using the user's own "what counts as important" description. If the AI is unavailable, it falls back to Gmail's Important label.
- Alerts show in the app (bell + pop-up) and as **push notifications** on every device where the user tapped "Turn on". Push works on Android, Windows, Mac and Linux browsers. On **iPhone/iPad** (iOS 16.4+), the user must first add Zola to the Home Screen (Share → Add to Home Screen) and open it from there.
- Users can change all of this in Settings (gear icon) or just tell Zola in chat ("alert me about anything from investors", "turn email alerts off").

### Voice
Replies are read aloud with natural neural voices generated on the server (free Microsoft voices via `edge-tts`, including Nigerian English voices Ezinne and Abeo). Users pick a voice and speed in Settings. If the server voice fails, the browser's built-in voice takes over automatically.

### AI model
With `ANTHROPIC_API_KEY` set, Zola uses **Claude Haiku 5.5** (`claude-haiku-5-5`) for chat, voice and photos. Groq's free `openai/gpt-oss-20b` keeps screening new email (it runs every few minutes all day, so it stays on the free model), and Groq's `openai/gpt-oss-120b` takes over automatically if Claude is overloaded or the Claude account runs out of credit. `/setup-check` confirms the key and model. Haiku 5.5 doesn't accept temperature settings, and it thinks before answering; Zola sets `effort` to `low` so replies stay quick.

### Groq rate limits (when not using Claude)
On Groq's free plan each model has its own small per-minute and per-day token allowance, and an assistant with ~25 tools plus chat history uses a lot of tokens per message. That's what caused the "limit" errors. Zola now:
- uses Groq's **production** models: `openai/gpt-oss-120b` for chat and `openai/gpt-oss-20b` for email screening and as the backup;
- switches to the backup model automatically when the main one is rate limited, continuing the same request;
- sends only recent conversation turns and shorter tool results with each request, with "low" reasoning effort.

For steady daily use, upgrade the Groq account to the paid Developer plan (console.groq.com → Settings → Billing). Limits go up a lot and gpt-oss-120b costs very little per message.

### Routines
Things Zola does on its own at set times, like "every weekday at 7am, brief me on my day". Create them in chat or in Settings → Routines. Each routine has its own chat with every result, sends a notification, and can also send the result on WhatsApp or read it to you on a phone call. If the server was asleep at the scheduled time, the routine still runs when it wakes up (within 6 hours).

### Phone calls (Twilio)
Zola can ring the user's phone: for urgent emails (if they turn it on), for reminders they asked to be called about, for routines delivered by call, or when asked in chat ("call me"). Zola speaks in the same voice as the app, and the user can talk back; the conversation is saved as a chat. Only Zola places calls (there's no dial-in), so nobody can phone in pretending to be the user. Anything that needs confirming, like sending an email, still waits for the confirm button in the app.
1. Create a Twilio account, buy a phone number with Voice, and add some credit. Calls to Nigerian mobiles are billed per minute.
2. Set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_FROM_NUMBER` (e.g. `+15551234567`) on Render.
3. Twilio trial accounts can only call numbers you've verified in the Twilio console, so verify your own number or upgrade.
4. In Zola: Settings → Calls → add your number → "Test call".

WhatsApp *calls* aren't possible here, because Meta doesn't allow businesses to start WhatsApp calls to users in Nigeria. Zola uses normal phone calls instead.

### WhatsApp alerts
1. In Meta for Developers, create an app with the WhatsApp product, and note the **Phone number ID** and a **permanent access token** (from a System User).
2. Create a **Utility** message template named e.g. `zola_alert` with body text like `Zola: {{1}} - {{2}}` and wait for approval. Meta only lets businesses start a WhatsApp conversation with an approved template.
3. Set `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` and `WHATSAPP_TEMPLATE=zola_alert` on Render.
4. In Zola: Settings → Calls → turn on "Send important alerts on WhatsApp" → "Test WhatsApp".

### Live voice
The "Live voice" button opens a full-screen interface: Zola listens, replies out loud, then listens again. Tap the glowing core to interrupt or to start talking, and press Esc or ✕ to close. Voice input uses the browser's speech recognition, which works best in Chrome and Edge.

### 5. Keeping reminders on time
Render's free plan puts the service to sleep after about 15 minutes without visits, and while it sleeps no reminders or inbox alerts go out. When it wakes up, missed reminders arrive marked "(Late)". This also stops routines, urgent-email calls and WhatsApp alerts. To keep it awake, either move to a paid instance or have a free uptime monitor (UptimeRobot, cron-job.org) request `https://zola-deploy.onrender.com/healthz` every 10 minutes.

### 6. Google "Testing" mode
While your OAuth consent screen is in **Testing**, Google expires sign-ins after 7 days, so users have to sign in again each week (Zola now shows a clear "sign in again" message instead of breaking). Only test users you've added can sign in. Publishing the app removes both limits, but because it uses Gmail's full-access scope Google will require a verification review first.

## Run locally
```bash
pip install -r requirements.txt
export GROQ_API_KEY=...            # new key
# put client_secrets.json next to the code (it's git-ignored)
python whatsapp_agent.py           # http://127.0.0.1:5000
```
Without `DATABASE_URL`, local data goes in `zola_local.sqlite` and `chat_history.sqlite`. Any old `tokens/` folder and `database.json` are imported automatically the first time.

## Never commit
`client_secrets.json`, `credentials.json`, `firebase_service_account.json`, `tokens/`, `database.json`, `*.sqlite`. All are listed in `.gitignore`.

## Meeting notetaker (Fireflies)

Ask Zola things like "join my meeting", "join my 3pm design review", "join all my meetings today", or paste a Zoom, Meet or Teams link.

- A meeting that's happening now (or starts within 3 minutes) gets the notetaker straight away.
- A later meeting is scheduled, and the notetaker joins a minute before it starts. "What meetings is the notetaker joining?" lists them; "don't join the design review" cancels one.
- If the meeting has a waiting room, admit **Fireflies.ai Notetaker**.
- Fireflies allows 3 join requests every 20 minutes. Zola says so when the limit is hit.
- `/setup-check` shows whether the Fireflies key works and who can use the notetaker.

## Connecting your apps

Settings > Apps shows what's connected. `/setup-check` tests every key.

**Google (Docs, Sheets, Slides, Forms, Tasks, Contacts, YouTube Music).** In Google Cloud Console > APIs & Services > Library, enable: Google Docs API, Google Sheets API, Google Slides API, Google Forms API, Google Tasks API, People API and YouTube Data API v3. Then in Zola open Settings > Apps, tap **Reconnect Google** and tick every box. Until you reconnect, Gmail, Calendar and Drive keep working; Zola says when something needs the new permission.

**Notion.** Go to notion.so/profile/integrations > New integration (Internal), name it Zola, copy the secret into `NOTION_API_KEY`. In Notion, open each top page Zola should use, click ... > Connections and add Zola (sub-pages are included).

**Figma.** Figma > Settings > Security > Generate new token. Give it read access to file content, file metadata and projects, and read/write for comments. Put it in `FIGMA_TOKEN`. Figma tokens last at most 90 days; `/setup-check` tells you when it stops working. Figma's API can read files, export frames and comment, but it can't edit designs.

**Trello.** At trello.com/power-ups/admin create a Power-Up (any name), open API key, copy the key into `TRELLO_API_KEY`, then click the Token link next to it, allow access and copy the token into `TRELLO_TOKEN`.

**Canva.** Your Canva account needs two-step verification on. At canva.com/developers > Your integrations > Create an integration, choose **Public** (it stays in draft, which works for your own account without review). Under Scopes tick design:meta (read), design:content (read and write) and profile (read). Under Authentication add the redirect URL that `/setup-check` shows (`https://<your app>/canva/callback`). Generate a client secret and put the ID and secret in `CANVA_CLIENT_ID` and `CANVA_CLIENT_SECRET`. Then in Zola tap Settings > Apps > **Connect Canva**. "Draft a design from a brief" uses Canva's AI and your Canva AI credits.

## Live voice look

Settings > Voice > Live voice look chooses what you see while you talk to Zola:
- **Holographic face** (default): a glowing wireframe head drawn on your device. It blinks, glances around, looks up while thinking, and moves its lips with Zola's voice. Free, no extra service.
- **Glowing orb**: the original pulsing core.
- **Realistic face (Simli)**: only offered when `SIMLI_API_KEY` is set (see below). If it can't start, the holographic face takes over.

## Talking face (live voice)

With `SIMLI_API_KEY` set, live voice shows a realistic face that speaks Zola's replies with matching lip movement. Zola still does the thinking (Claude) and the voice (your chosen voice); Simli only draws the face, and its video carries the voice in sync.

1. Sign up at app.simli.com and copy your API key into `SIMLI_API_KEY` on Render.
2. Pick a face, or make one from a photo, at app.simli.com, and copy its face ID. Put it in `SIMLI_FACE_ID` on Render or paste it in Zola under Settings > Voice > Talking face.
3. In Settings > Voice, set Live voice look to Realistic face. Then open live voice. The face connects while you talk (a second or two), so it's ready when Zola answers.

The face closes when you end live voice, when you close the tab, or after 2 quiet minutes, so you only pay while you're using it. If it can't start, live voice carries on with the voice only and tells you why. Settings > Voice has a switch to turn it off.

## Expenses

Say "start tracking my expenses". Zola makes a **Zola - Money** Google Sheet in your Drive, reads bank alert emails from the last 30 days (GTBank, Access, Zenith, UBA, First Bank, Kuda, Opay, Moniepoint, PalmPay and others) and keeps adding new ones every half hour (`MONEY_SCAN_MINUTES`). You can also tell it ("I spent 5k on fuel") or send a photo of a receipt. Ask things like "how much did I spend on food this month?" or "set a ₦60,000 budget for eating out" (it warns you at 80% and 100%). Banks that only send SMS alerts won't show up until you turn on email alerts in the bank's app.

## Web search

With Claude on, Zola uses Claude's own web search (Anthropic runs the searches, with far better results than the free search). It costs about $10 per 1,000 searches on top of the normal Claude usage, capped at 5 searches per reply (`WEB_SEARCH_MAX_USES`) and 10 per step for specialist agents (`AGENT_WEB_SEARCH_MAX_USES`). Web search has to be allowed for your organisation in the Claude Console; if Anthropic refuses it, Zola switches to the free search on its own and /setup-check shows it. Set `CLAUDE_WEB_SEARCH=0` to always use the free search.

Specialist agents now get warned when they're close to their step limit, and if they still run out they write up what they found instead of returning nothing.

## One chat with Zola

Zola works like messaging a contact: there's one continuous chat. Opening the app always opens it, and alerts, reminders, call notes, routine results, background-job results and requests from people all land in it.

- **Reply to an alert**: tap any alert (in the bell panel, as a pop-up, or as a phone notification) and the chat opens with that alert quoted above the message box. Say "go ahead and handle this" and Zola acts on it. You can also reply to any of Zola's messages (Reply, under the message).
- **Older chats** are folded away in the menu. "Start a separate chat" is there too, for the rare thing you want kept apart.
- **Long history**: the chat opens with the newest messages; "Show earlier messages" loads more. After about 300 messages the oldest turns move to an archive (still shown when you scroll up, and Zola can search them with search_chat_history). Old saved copies of the conversation are cleared from the database after each reply, so one long chat doesn't fill up Supabase.

## "Call me when…"

Zola phones you whenever you ask, now or later. It uses your phone line if Twilio is set up, or rings through the Zola app for free:
- **now**: "call me"
- **at a time**: "remind me at 4 and call me"
- **when a background job finishes**: "call me when it's ready" (also works for a job that's already running)
- **when someone replies**: "email Victor and call me when he replies". The email card shows "When they reply: Zola calls you". After you Confirm, Zola watches for his reply. When it arrives, Zola calls you with what he said, sends the usual alert, and puts his reply in your chat. It only counts mail that arrives after you asked, and it calls once. For an email you've already sent, just say "call me when Victor replies".

Calls you ask for come through even in quiet hours, aren't held back by the daily call limit (that only applies to automatic calls), and if the phone line fails (e.g. a Twilio trial number) Zola rings through the app instead. The "urgent email" call setting is separate: it's only for unexpected urgent mail.

## Requests from people

Instead of people asking you directly ("can you send me X by Friday?"), they send it to Zola, which adds it to your to-do list and reminds you. Turn it on in Settings > Requests, then share either:

- **Your request page**: `https://<your-zola>/ask/<name>`. People write what they need, optionally pick a deadline, and leave their name (plus an email or phone number if they want). It works from WhatsApp, Instagram, anywhere.
- **Your +zola email address**: `yourname+zola@gmail.com`. Gmail delivers it to your normal inbox; Zola turns each new email sent to it into a request (checked every few minutes), instead of a normal email alert.

For each request, Zola:
- works out a short to-do and the deadline from their words (e.g. "by Friday 5pm"). Their text is only ever treated as information, never as instructions;
- adds it to Google Tasks (with the due date) and sets reminders: the morning before, 3 hours before, and at the deadline (or the next morning if there's no deadline);
- notifies you now (and on WhatsApp if alerts are on), and posts it in your chat with Zola.

Ask Zola "what have people asked me to do?", or "I've sent Ada the deck, mark it done and tell her". Marking it done ticks off the Google Task, stops the reminders, and can draft a "done" email for you to confirm. Optional: email people a "got it" note (off by default). Code: `zola_requests.py`, `templates/ask.html`, `static/ask.js`.

## Voice input accuracy

Zola picks the best speech recognition you've set up: **ElevenLabs Scribe** first (uses your existing `ELEVENLABS_API_KEY`; very good with accents), then **Deepgram**, then the browser's own. Set `STT_PROVIDER` to `elevenlabs`, `deepgram` or `browser` to choose. Both cloud services get a list of words to listen out for: your name, people, companies and places Zola knows about you, your apps, and anything you add in Settings > Voice > "Names and words Zola should listen for". If ElevenLabs refuses (for example the key doesn't have the Speech to Text permission), Zola switches to Deepgram on its own; /setup-check shows a "Voice input" row.

## Reminders until it's done

Zola keeps reminding you until you say a thing is done (Settings > Alerts > "Keep reminding me"):
- **Reminders you set** go off as usual, then come back in an hourly "Still to do" nudge until you tell Zola they're done ("just remind me once" turns this off for one reminder).
- **Google Tasks due today** (or overdue) are in the same nudge from 9am.
- **Requests from people**: when one arrives, Zola asks "Is this important and urgent?" (buttons on the notification and a card in your chat with Zola). Urgent ones get their own reminder every 30 minutes, with Done and Snooze buttons on the phone notification, until you say they're done. Not-urgent ones join the hourly nudge once they're due.
- Say "the deck is done" (or tap Done) to stop them; "snooze it for an hour" pauses one. No nudges in quiet hours (22:00-07:00 by default). After 3 days, Zola stops reminding about something and tells you, instead of nagging forever.
- How often is up to you: everyday to-dos every 30 min / 1 h / 2 h / 3 h; urgent ones every 15 / 30 / 60 min.

## Calls without a phone line (free)

Without Twilio, "calls" come through the Zola app: a ringing "Zola is calling" notification (and a ringing screen if Zola is open). Tap Answer and Zola speaks in live voice and listens, just like a phone call. Settings > Calls > Test call tries it. Phone calls through Twilio still work the same when it's set up.

By default these calls ring only on your phone (Settings > Calls > "Calls through the app ring on": My phone only / All my devices). Each device says whether it's a phone when notifications are turned on for it; open Zola once on each device after updating so older devices get labelled. If no phone has notifications on, Zola says so instead of ringing your computer.

Ringtone: while Zola is open, calls play the ringtone chosen on that device (Classic, Marimba, Soft chime, Pulse, or your own short sound file, kept on that device). When Zola is closed, the phone shows the call as a notification that vibrates like a ringing phone and stays until you answer; its sound is the phone's notification sound for Zola (a website can't pick a separate sound for some notifications). For a truly separate call ringtone, use a real phone line (Twilio) and give its number its own ringtone in your contacts. Note: a Twilio free trial can only call verified numbers in your own country, which usually rules out Nigerian numbers from a trial.

## Memory (Render's "exceeded its memory limit" email)

Render's 512 MB instances (Free and Starter) restart the service if it uses more memory than that. The heaviest thing Zola does is reading files (a background job reading many PDFs at once). To stay under the limit:
- At most 2 files are downloaded and read at the same time (`ZOLA_HEAVY_AT_ONCE`), and only one at a time once memory passes 380 MB (`ZOLA_MEMORY_SOFT_MB`).
- Files are downloaded to a temporary file on disk, not into memory, then deleted straight after reading; long PDFs are read only as far as needed.
- Videos and sound files are refused before anything is downloaded.
- /setup-check has a "Memory" row: how much Zola is using now and the highest since the last restart. If the highest keeps getting close to 512 MB, move to a 2 GB instance (Render > your service > Settings > Instance type), or set `ZOLA_MEMORY_LIMIT_MB` if you're on a different size.

## Database connection drops

Supabase sometimes closes a quiet database connection ("SSL error: unexpected eof while reading"). Zola now keeps connections alive (TCP keepalives), checks any connection that's been idle for 15 seconds before using it, and if a link still drops mid-request it retries once on a fresh connection, both for its own saved data and for chat replies. You'd only see an error if the database is really unreachable.

## Big jobs (background work)

One chat reply can take about 15 tool steps. Bigger requests ("go through all the BONDE documents, write a two-page summary, and put everything BONDE in one folder") are handed to a background worker with a much larger budget (about 70 tool uses). Zola says it's on it, the worker finishes on its own, posts the result in the same chat and sends a notification. Emails or sharing it prepares still wait for your Confirm. If a normal reply runs out of steps, Zola now passes the rest to a background job automatically instead of saying "Sorry, need more steps". Ask "what are you working on?" to see jobs. At most 2 run at once; a server restart stops a running job.

You can stop a job ("cancel the background work"): it stops before its next step, and whatever it already did stays done. "Cancel that and start afresh" stops the old job and starts the new one. While a job runs, it posts short progress updates in the chat (e.g. "Moved 7 files into Bonde"), and "how far are you?" shows its latest step. If you asked to be called when it's ready, it calls you as its last step.

Moving files in Drive only changes which folder they're in, so their size doesn't matter. What takes time in a job is reading the files and writing; Zola reads up to 4 files at once and reads big PDFs only as far as it needs.

Drive tools for this: `search_drive` (up to 100 results, by name or content), `read_drive_files` (several files in one step), `move_drive_files` (into a folder, created if needed; files only shared with you are listed, not moved) and `undo_drive_move`. Zola never deletes files.

## Live voice speed

Live voice is built to feel like a conversation:
- Your words stream to speech recognition as you talk; your turn ends after a short pause (Settings > Voice: "a moment" 0.45s, "about half a second" 0.7s (default), or "about a second" 1.2s).
- Claude's reply streams back word by word, and Zola starts speaking at the first sentence. That first sentence's audio is played while it's still being made (streamed MP3), and the next sentences are prepared while it plays. Short phrases Zola says often are kept ready in memory.
- You can talk over Zola: she stops and listens (Settings > Voice > "Let me interrupt Zola by talking"; cloud speech recognition only). Her own voice coming back through the mic is recognised and ignored.
- The live screen shows REPLY · 1.2s: the time from your last word to Zola's first sound. Hover it (or check the browser console) for the split: pause, thinking, voice.

If replies are slow only on the first message after a while, Render may have put the server to sleep (free plan); a paid instance stays awake.

## Booking page

Other people can't chat with Zola, but they can ask for time on your calendar through your booking page: Settings > Booking > "Turn on my booking page", then share the link (`https://<your-zola>/book/<name>`). Or tell Zola: "turn on my booking page, weekdays 10 to 4, 30-minute calls".

- Visitors pick a length and a free time (worked out from your Google Calendar's free/busy; they never see what's in it), give their name and email, and say what it's about. Times show in their own time zone.
- Each request becomes a card in your chat with Zola, with a notification (and WhatsApp, if alerts are on). Confirm creates the event with a Google Meet link and emails them the invite. Cancel emails them politely, with the link to pick another time.
- A requested time is held so nobody else can ask for it. Requests you don't answer expire 15 minutes before the start, and the person is told.
- Optional: "Book automatically" skips your Confirm.
- Spam limits: 5 requests an hour per network, a hidden bot trap, and at most 25 requests waiting.

Code: `zola_booking.py`, `templates/book.html`, `static/book.js`, `static/book.css`. Settings are stored under `booking:<email>`.

## Subscription reminders

Zola never pays for anything and never stores card numbers. Tell it about a subscription ("Canva Pro renews on the 28th, ₦18,500 a month, I pay with my virtual card") and it reminds you a few days before each renewal (3 by default, between 8am and 9pm), in the app, as a push notification, and on WhatsApp if WhatsApp alerts are on. Renewal dates move on by themselves. Ask "what subscriptions do I have?" for the list and a monthly total. With expense tracking on, "find my subscriptions" looks for payments that repeat. Saved in the database under `subs:<email>` (zola_subs.py).

## Specialist agents

For bigger jobs Zola hands the work to a specialist and reports back:
- **career**: tailors your CV to a job (as a new Google Doc, never inventing experience), writes cover letters, scores your fit, keeps a "Zola - Job applications" sheet and preps interviews.
- **leads**: finds prospective clients that match who you sell to, builds a "Zola - Leads" sheet using only published business contacts, and drafts personalised outreach as Gmail drafts.
- Your own: ask "create an agent that ..." and Zola writes its instructions and picks the apps it may use. "List my agents" and "delete the ... agent" manage them.

Agents use Zola's tools, so emails they prepare still wait for your Confirm. Each agent keeps short notes (like which file is your master CV) so you don't repeat yourself.

## Memory

Zola remembers lasting things about you across chats: people in your life, your work and projects, how you like things done, your plans. It learns them from what you say (a quick background step after each reply) and when you say "remember that...". Everything it knows is listed in **Settings > Memory**, where you can forget any item, forget everything, or turn learning off. It never keeps passwords, codes, card or account numbers.

## Faster live voice

In live voice, Zola's reply is streamed: it starts speaking as soon as the first sentence is written, and says a few words ("Let me check your calendar") before using a tool. With Claude, the unchanging part of Zola's instructions is cached, so each reply starts sooner and costs less.

## Reading the web

Zola can read web pages and online PDFs (job posts, articles, company sites) with `read_webpage`, not just search snippets. Pages that need a login or only work in a full browser are explained rather than guessed at. The **research** agent does in-depth questions from several sources and can write the answer up as a Google Doc with links.
