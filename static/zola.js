/* Zola web client */
(() => {
    "use strict";

    const $ = (id) => document.getElementById(id);
    const MAX_UPLOAD_MB = 10;
    const isTouch = window.matchMedia("(pointer: coarse)").matches;
    // Running inside the Zola Android app (calls ring natively there)
    const IN_APP = /ZolaAndroid\//.test(navigator.userAgent) && Boolean(window.ZolaApp);
    const state = {
        me: null,
        chatId: null,
        chats: [],
        attachment: null,
        busy: false,
        abort: null,
        live: false,
        notifs: [],
        shownNotifIds: new Set(),
        notifTimer: null,
        separate: false, // true while in a separate chat (or starting one) instead of the main chat
        replyTo: null,   // the alert or message being answered
        loaded: null,    // what's on screen: {id, total, start}
    };

    // ------------------------------------------------------------ utils
    const escapeHtml = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const icon = (name, cls = "ic") => `<svg class="${cls}"><use href="#i-${name}"/></svg>`;
    const tz = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; } };

    function renderMarkdown(text) {
        if (window.marked && window.DOMPurify) {
            const html = window.marked.parse(String(text || ""), { breaks: true, gfm: true });
            return window.DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
        }
        return escapeHtml(text).replace(/\n/g, "<br>");
    }

    function relTime(ts) {
        const s = Math.max(0, Date.now() / 1000 - ts);
        if (s < 60) return "just now";
        if (s < 3600) return `${Math.floor(s / 60)} min ago`;
        if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
        if (s < 7 * 86400) return `${Math.floor(s / 86400)} d ago`;
        return new Date(ts * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" });
    }

    function toast(title, body, kind = "info", onClick = null) {
        const el = document.createElement(onClick ? "button" : "div");
        el.className = "toast" + (kind === "error" ? " error" : "") + (onClick ? " tappable" : "");
        el.innerHTML = `<strong>${escapeHtml(title)}</strong>${escapeHtml(body)}`;
        if (onClick) el.addEventListener("click", () => { el.remove(); onClick(); });
        $("toasts").appendChild(el);
        setTimeout(() => el.remove(), 6000);
    }

    async function api(path, { method = "GET", body, signal } = {}) {
        const opts = { method, headers: { "X-Requested-With": "zola" }, signal, credentials: "same-origin" };
        if (body !== undefined) {
            opts.headers["Content-Type"] = "application/json";
            opts.body = JSON.stringify(body);
        }
        const res = await fetch(path, opts);
        let data = {};
        try { data = await res.json(); } catch { data = { status: "error", message: `Server error (${res.status}).` }; }
        if (res.status === 401) {
            showAuth(data.code === "reauth" ? (data.message || "Your Google access expired. Please sign in again.") : "");
            throw new Error(data.message || "Please sign in.");
        }
        if (data.status === "error") throw new Error(data.message || "Something went wrong.");
        return data;
    }

    function showScreen(id) {
        document.querySelectorAll(".screen").forEach((s) => s.classList.toggle("active", s.id === id));
    }

    // ------------------------------------------------------------ boot
    async function boot() {
        const params = new URLSearchParams(location.search);
        const authError = params.get("auth_error");
        if (authError) history.replaceState(null, "", "/");

        const started = Date.now();
        let me = { authenticated: false };
        try { me = await (await fetch("/api/me", { credentials: "same-origin" })).json(); } catch { /* offline */ }
        await new Promise((r) => setTimeout(r, Math.max(0, 600 - (Date.now() - started))));

        if (!me.authenticated) {
            const messages = {
                denied: "Sign-in was cancelled. Zola needs access to your Google account to work.",
                expired: "That sign-in link expired. Please try again.",
                failed: "Google sign-in didn't complete. Please try again.",
                not_allowed: "This Google account isn't on Zola's access list.",
                setup: "Sign-in isn't set up correctly on the server yet.",
            };
            const detail = params.get("detail");
            showAuth(authError ? detail || messages[authError] || messages.failed : "");
            return;
        }
        state.me = me;
        showApp();
        const appError = params.get("app_error"), connected = params.get("connected");
        if (appError || connected) {
            history.replaceState(null, "", "/");
            if (connected) toast(`${connected[0].toUpperCase()}${connected.slice(1)} connected`, "Zola can now work with it. Try asking in chat.");
            else toast("App not connected", appError, "error");
            openSettings("apps");
        }
        openFromUrl(params);
    }

    // Links from notifications: ?alert= (answer that alert in the main chat), ?chat= (an older chat),
    // ?call= (Zola is calling). With none of them, the main chat opens - like opening a contact.
    async function openFromUrl(params) {
        const openId = params.get("chat"), alertId = params.get("alert"), callId = params.get("call");
        if (openId || alertId || callId) history.replaceState(null, "", "/");
        if (alertId && /^n\d{6,25}$/.test(alertId)) { await openAlert(alertId); return; }
        if (openId && /^c[a-f0-9]{8,32}$/.test(openId)) {
            if (isMain(openId)) await openMain(); else await openChat(openId);
        } else if (!state.chatId) {
            await openMain();
        }
        if (callId && /^a[a-f0-9]{8,32}$/.test(callId)) {
            if (params.get("answer") === "1") answerCall(callId); // answered on the phone's call screen
            else ringInApp(callId, { sound: false }); // she tapped the call: it already rang
        }
    }
    // The Android app opens alerts and answered calls here without reloading the page
    window.zolaOpen = (url) => { if (state.me) openFromUrl(new URL(url, location.origin).searchParams); else location.href = url; };

    // ---- the Zola Android app: real phone-style calls. In the app: what's set up on this phone (with buttons that
    // open the right phone setting). In a phone's browser: a link to download the app.
    function renderAndroidBox() {
        const box = $("android-app-box");
        if (!box) return;
        const text = $("android-app-text"), fixes = $("android-app-fixes");
        fixes.textContent = "";
        const button = (label, onclick, primary) => {
            const b = document.createElement("button");
            b.type = "button";
            b.className = primary ? "btn-primary" : "btn-ghost";
            b.textContent = label;
            b.onclick = onclick;
            fixes.appendChild(b);
        };
        if (IN_APP) {
            let st = {};
            try { st = JSON.parse(window.ZolaApp.status()); } catch { /* old app */ }
            const todo = [];
            if (!st.notifications) todo.push(["notifications", "Turn on notifications"]);
            if (st.full_screen === false) todo.push(["full_screen", "Allow full-screen calls"]);
            if (!st.battery) todo.push(["battery", "Let Zola run in the background"]);
            if (st.overlay === false) todo.push(["overlay", "Let calls open full screen (display over other apps)"]);
            text.textContent = !st.push
                ? "Zola app: calls aren't connected yet. Zola's server still needs its Firebase settings."
                : todo.length ? "Zola app: tap each button below so calls ring even when your phone is locked or asleep."
                    : "Zola app: calls ring like a normal phone call, with your phone's ringtone.";
            for (const [which, label] of todo) button(label, () => window.ZolaApp.openSetting(which), true);
            button("Change the ringtone", () => window.ZolaApp.openSetting("sound"));
            document.querySelectorAll(".web-calls-only").forEach((el) => { el.hidden = true; });
            box.hidden = false;
        } else if (/Android/i.test(navigator.userAgent)) {
            text.textContent = "Get the Zola app for Android: calls ring like a normal phone call, with your ringtone and a full-screen call screen, even when your phone is locked.";
            button("Download the Zola app", () => { location.href = "/app"; }, true);
            box.hidden = false;
        } else {
            box.hidden = true;
        }
    }
    // Coming back from a phone setting: show what changed
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden && IN_APP && !$("android-app-box")?.hidden) renderAndroidBox();
    });

    // ---- calls through the app (no phone line needed): ring, answer, then talk in live voice
    function isMobileDevice() {
        if (navigator.userAgentData && typeof navigator.userAgentData.mobile === "boolean") return navigator.userAgentData.mobile;
        return /Android|iPhone|iPad|iPod|Mobi/i.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    }
    const ringsHere = () => state.me?.settings?.call_ring_on === "all" || isMobileDevice();

    // Ringtones are made in the browser (no files to download); "My own sound" is kept on this device only.
    const RINGTONES = {
        classic: { every: 3, notes: [[0, 440, 0.4, "sine"], [0, 480, 0.4, "sine"], [0.5, 440, 0.4, "sine"], [0.5, 480, 0.4, "sine"]] },
        marimba: { every: 2.4, notes: [[0, 659, 0.25, "triangle"], [0.18, 784, 0.25, "triangle"], [0.36, 988, 0.3, "triangle"], [0.6, 784, 0.25, "triangle"], [0.78, 988, 0.4, "triangle"]] },
        chime: { every: 3.2, notes: [[0, 880, 0.9, "sine"], [0.35, 660, 1.1, "sine"]] },
        pulse: { every: 1.6, notes: [[0, 520, 0.15, "square"], [0.22, 520, 0.15, "square"], [0.44, 520, 0.15, "square"]] },
    };
    const ringChoice = () => { try { return localStorage.getItem("zola_ringtone") || "classic"; } catch { return "classic"; } };
    // "My own sound" is kept in this browser's storage (IndexedDB: room for a full ringtone, unlike localStorage)
    let ownSoundUrl = "";
    const ringFile = () => ownSoundUrl;
    function soundStore(mode, work) {
        return new Promise((resolve, reject) => {
            const open = indexedDB.open("zola", 1);
            open.onupgradeneeded = () => open.result.createObjectStore("kv");
            open.onerror = () => reject(open.error);
            open.onsuccess = () => {
                const tx = open.result.transaction("kv", mode), req = work(tx.objectStore("kv"));
                tx.oncomplete = () => resolve(req && req.result);
                tx.onerror = () => reject(tx.error);
            };
        });
    }
    async function loadOwnSound() {
        try {
            const blob = await soundStore("readonly", (s) => s.get("ringtone"));
            if (blob) { ownSoundUrl = URL.createObjectURL(blob); return; }
            const old = localStorage.getItem("zola_ringtone_file"); // saved by an older version
            if (old) ownSoundUrl = old;
        } catch { /* no storage: built-in ringtones still work */ }
    }
    loadOwnSound();

    let ringer = null;
    function startRingtone(choice = ringChoice(), vibrate = true) {
        stopRingtone();
        if (choice === "custom" && ringFile()) {
            const a = new Audio(ringFile());
            a.loop = true;
            ringer = { stop: () => { a.pause(); a.removeAttribute("src"); } };
            a.play().catch(() => { // the sound wouldn't play (format, or the browser blocked it): use the built-in ring
                if (ringer && ringer.audio === a) startRingtone("classic", false);
            });
            ringer.audio = a;
        } else {
            try {
                const tone = RINGTONES[choice] || RINGTONES.classic;
                const ctx = new (window.AudioContext || window.webkitAudioContext)();
                const play = () => tone.notes.forEach(([at, freq, len, type]) => {
                    const o = ctx.createOscillator(), g = ctx.createGain(), t0 = ctx.currentTime + at;
                    o.frequency.value = freq; o.type = type;
                    g.gain.setValueAtTime(0.0001, t0);
                    g.gain.exponentialRampToValueAtTime(type === "square" ? 0.06 : 0.18, t0 + 0.03);
                    g.gain.exponentialRampToValueAtTime(0.0001, t0 + len);
                    o.connect(g).connect(ctx.destination);
                    o.start(t0); o.stop(t0 + len + 0.05);
                });
                play();
                const t = setInterval(play, tone.every * 1000);
                ringer = { stop: () => { clearInterval(t); ctx.close().catch(() => {}); } };
            } catch { ringer = null; }
        }
        if (vibrate && navigator.vibrate) navigator.vibrate([500, 250, 500, 1200, 500, 250, 500, 1200, 500, 250, 500]);
    }
    function stopRingtone() { if (ringer) ringer.stop(); ringer = null; if (navigator.vibrate) navigator.vibrate(0); }

    function setupRingtoneSettings() {
        const sel = $("ringtone");
        sel.value = ringChoice() === "custom" && !ringFile() ? "classic" : ringChoice();
        const hint = () => {
            const own = ringFile() ? " Your own sound is saved on this device." : "";
            $("ringtone-hint").textContent = "Calls vibrate like a phone ringing and stay on screen until you answer. With \"My phone's sound\" they play the sound your phone uses for Zola, even while Zola is open." + own;
        };
        hint();
        sel.onchange = () => {
            if (sel.value === "custom") { $("ringtone-file").click(); return; }
            try { localStorage.setItem("zola_ringtone", sel.value); } catch { /* ignore */ }
        };
        $("ringtone-file").onchange = async () => {
            const f = $("ringtone-file").files[0];
            $("ringtone-file").value = "";
            if (!f) { sel.value = ringChoice(); return; }
            if (f.size > 15 * 1024 * 1024) { toast("That sound is too big", "Pick a sound under 15 MB.", "error"); sel.value = ringChoice(); return; }
            const url = URL.createObjectURL(f);
            const ok = await new Promise((resolve) => { // make sure this phone can actually play it
                const a = new Audio();
                a.oncanplay = () => resolve(true);
                a.onerror = () => resolve(false);
                setTimeout(() => resolve(false), 5000);
                a.src = url;
            });
            if (!ok) { URL.revokeObjectURL(url); toast("Can't play that file", "Pick an MP3, M4A, OGG or WAV sound.", "error"); sel.value = ringChoice(); return; }
            try {
                await soundStore("readwrite", (s) => s.put(f, "ringtone"));
                try { localStorage.removeItem("zola_ringtone_file"); localStorage.setItem("zola_ringtone", "custom"); } catch { /* ignore */ }
                ownSoundUrl = url;
                sel.value = "custom";
                toast("Ringtone set", f.name);
            } catch {
                URL.revokeObjectURL(url);
                toast("Couldn't save that sound", "This browser has no room for it. Try a shorter clip.", "error");
                sel.value = ringChoice();
            }
            hint();
        };
        $("ringtone-play").onclick = () => {
            const btn = $("ringtone-play");
            if (ringer) { stopRingtone(); btn.textContent = "Play"; return; }
            startRingtone(sel.value, false);
            btn.textContent = "Stop";
            setTimeout(() => { if (btn.textContent === "Stop") { stopRingtone(); btn.textContent = "Play"; } }, 6000);
        };
    }

    // A call push while Zola is open on this device: ring on screen instead of a second notification sound.
    if ("serviceWorker" in navigator) {
        navigator.serviceWorker.addEventListener("message", (e) => {
            const d = e.data || {};
            if (d.type === "ring" && d.url) {
                const id = new URL(d.url, location.origin).searchParams.get("call");
                // sound:false = the phone is already ringing with its own sound; just show the call on screen
                if (id && ringsHere()) ringInApp(id, { sound: d.sound !== false });
            } else if (d.type === "open" && d.url && state.me) {
                // a notification was tapped while Zola was already open: go there without reloading
                openFromUrl(new URL(d.url, location.origin).searchParams);
            }
        });
    }

    async function ringInApp(callId, { sound = true } = {}) {
        let call;
        try { call = await api(`/api/calls/app/${callId}`); } catch (e) { toast("Missed call", e.message, "error"); return; }
        const box = $("call-ring");
        $("call-ring-reason").textContent = call.reason || "Call";
        box.hidden = false;
        if (sound) startRingtone(); // may stay silent until the page has been tapped (browser rule); the screen still shows the call
        else if (navigator.vibrate) navigator.vibrate(0);
        const done = () => {
            stopRingtone();
            box.hidden = true;
            // stop the phone's own ring too (the call notification)
            navigator.serviceWorker?.ready.then((r) => r.getNotifications({ tag: `call-${callId}` }))
                .then((ns) => (ns || []).forEach((n) => n.close())).catch(() => {});
        };
        $("call-decline").onclick = () => { done(); openChat(call.chat_id); };
        $("call-answer").onclick = () => { done(); answerCall(callId, call); };
        $("call-answer").focus();
    }

    // Pick up: open the call's chat, turn on live voice and say what Zola called about
    async function answerCall(callId, call) {
        if (!call) {
            try { call = await api(`/api/calls/app/${callId}`); } catch (e) { toast("Missed call", e.message, "error"); return; }
        }
        try { await api(`/api/calls/app/${callId}`, { method: "POST" }); } catch { /* still answer */ }
        await openChat(call.chat_id);
        if (!state.live) toggleLive();
        speak(call.message);
    }


    function showAuth(message) {
        stopEverything();
        const el = $("auth-error");
        el.hidden = !message;
        el.textContent = message || "";
        showScreen("auth-screen");
    }

    function showApp() {
        const me = state.me;
        $("user-name").textContent = me.name;
        $("user-email").textContent = me.email;
        const av = $("user-avatar");
        av.textContent = (me.first_name || "?").charAt(0).toUpperCase();
        if (me.picture) {
            const img = new Image();
            img.alt = "";
            img.referrerPolicy = "no-referrer";
            img.onload = () => { av.textContent = ""; av.appendChild(img); };
            img.src = me.picture;
        }
        $("welcome-name").textContent = me.first_name || "there";
        const h = new Date().getHours();
        $("greeting").textContent = h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening";
        showScreen("app-screen");
        loadChats();
        pollNotifications();
        state.notifTimer = setInterval(pollNotifications, 30000);
        if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
        maybeShowPushNudge();
        labelPushDevice();
        if (!isTouch) $("message-input").focus();
    }

    // ------------------------------------------------------------ chats sidebar
    // One continuous chat with Zola (like messaging a contact). Older, separate chats fold away in the menu.
    const mainId = () => state.me?.main_chat_id || "";
    const isMain = (id) => !!id && id === mainId();

    async function loadChats() {
        try {
            const data = await api("/api/chats");
            state.chats = data.chats || [];
        } catch { state.chats = []; }
        renderChatList();
    }

    function renderChatList() {
        const main = state.chats.find((c) => isMain(c.id));
        const onMain = isMain(state.chatId) || (!state.chatId && !state.separate);
        $("main-chat-btn").setAttribute("aria-current", String(onMain));
        $("main-chat-when").textContent = main && main.updated_at ? `Last message ${relTime(main.updated_at)}` : "Everything in one conversation";
        const older = state.chats.filter((c) => !isMain(c.id));
        $("older-count").textContent = older.length ? `(${older.length})` : "";
        const list = $("chat-list");
        if (!older.length) {
            list.innerHTML = `<div class="chat-empty">Nothing here. Everything goes in your chat with Zola.</div>`;
            return;
        }
        if (state.chatId && !isMain(state.chatId)) $("older-chats").open = true;
        list.innerHTML = older.map((c) => `
            <div class="chat-item${c.id === state.chatId ? " active" : ""}" data-id="${escapeHtml(c.id)}">
                <button class="chat-open" data-open="${escapeHtml(c.id)}">
                    <span class="t">${escapeHtml(c.title)}</span><span class="d">${relTime(c.updated_at)}</span>
                </button>
                <button class="chat-del" data-del="${escapeHtml(c.id)}" aria-label="Delete chat">${icon("trash")}</button>
            </div>`).join("");
    }

    function upsertChat(chat) {
        state.chats = [chat, ...state.chats.filter((c) => c.id !== chat.id)];
        renderChatList();
    }

    function showWelcome(title) {
        $("messages").innerHTML = "";
        $("messages").hidden = true;
        $("welcome").hidden = false;
        $("chat-title").textContent = title;
    }

    // "Start a separate chat": for the rare thing that shouldn't sit in the main conversation.
    function newChat() {
        if (state.busy) cancelWaiting();
        state.chatId = null;
        state.separate = true;
        clearReply();
        showWelcome("Separate chat");
        renderChatList();
        closeSidebar();
        if (!isTouch) $("message-input").focus();
    }

    function openMain() {
        state.separate = false;
        return openChat(mainId());
    }

    // Day lines between messages ("Today", "Yesterday", "Fri 27 Nov"), like a messaging app
    function dayLabel(ts) {
        const d = new Date(ts * 1000), now = new Date();
        const day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
        const diff = Math.round((day(now) - day(d)) / 86400000);
        if (diff === 0) return "Today";
        if (diff === 1) return "Yesterday";
        return d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short", ...(d.getFullYear() !== now.getFullYear() ? { year: "numeric" } : {}) });
    }

    // A message's time, like WhatsApp: "10:52 AM" (or "10:52" where the phone uses a 24-hour clock)
    function timeLabel(ts) {
        return new Date((ts || Date.now() / 1000) * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    }

    function stampTime(bubble, at) {
        if (at === false) return; // an old message saved before times were kept
        const t = document.createElement("span");
        t.className = "msg-time";
        t.textContent = timeLabel(at);
        const tools = bubble.querySelector(".msg-tools");
        if (tools) bubble.insertBefore(t, tools); else bubble.appendChild(t);
    }

    function addDayLine(label) {
        const el = document.createElement("div");
        el.className = "day-line";
        el.textContent = label;
        $("messages").appendChild(el);
    }

    function lastDayLine() {
        const lines = $("messages").querySelectorAll(".day-line");
        return lines.length ? lines[lines.length - 1].textContent : "";
    }

    function tidyDayLines() { // after joining an older page on top: drop repeats of the same day
        let prev = "";
        $("messages").querySelectorAll(".day-line").forEach((el) => {
            if (el.textContent === prev) el.remove(); else prev = el.textContent;
        });
    }

    // While scrolling, the date of the messages at the top floats in a pill (like WhatsApp), then fades away
    let dateFloatTimer = null, scrolledByHand = 0;
    function updateDateFloat() {
        const msgs = $("messages"), pill = $("date-float");
        if (!pill || msgs.hidden) return;
        if (Date.now() - scrolledByHand > 1000) return; // only when she scrolls, not when a new message arrives
        const top = msgs.scrollTop + 8;
        let label = "";
        for (const line of msgs.querySelectorAll(".day-line")) {
            if (line.offsetTop - msgs.offsetTop <= top) label = line.textContent; else break;
        }
        if (!label) { pill.classList.remove("show"); return; }
        pill.textContent = label;
        pill.style.top = `${msgs.offsetTop + 10}px`;
        pill.hidden = false;
        pill.classList.add("show");
        clearTimeout(dateFloatTimer);
        dateFloatTimer = setTimeout(() => pill.classList.remove("show"), 1500);
    }
    ["wheel", "touchmove", "pointerdown", "keydown"].forEach((ev) =>
        $("messages").addEventListener(ev, () => { scrolledByHand = Date.now(); }, { passive: true }));
    $("messages").addEventListener("scroll", updateDateFloat, { passive: true });

    function ensureToday() {
        if (lastDayLine() !== "Today" && $("messages").querySelector(".msg")) addDayLine("Today");
    }

    function renderMessage(m) {
        if (m.at) {
            const label = dayLabel(m.at);
            if (label !== lastDayLine()) addDayLine(label);
        }
        if (m.role === "user") addUserMessage(m.content, m.attachments || [], false, m.reply_to || null, m.at || false);
        else if (m.role === "event") addEvent(m.content);
        else addZolaMessage(m.content, { animate: false, at: m.at || false });
    }

    async function openChat(id, { quiet = false } = {}) {
        if (!id) return;
        if (state.busy && !quiet) cancelWaiting();
        state.chatId = id;
        state.separate = !isMain(id);
        renderChatList();
        if (!quiet) closeSidebar();
        const msgs = $("messages");
        const keepScroll = quiet && msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight > 80;
        const loading = quiet ? null : (msgs.innerHTML = "", showMessages(), addTyping("Loading"));
        try {
            const data = await api(`/api/chats/${encodeURIComponent(id)}`);
            if (state.chatId !== id) return;
            loading?.remove();
            state.loaded = { id, total: data.start + data.messages.length, start: data.start };
            if (!data.messages.length && !(data.actions || []).length) {
                showWelcome(data.chat.main ? "Zola" : data.chat.title);
                return;
            }
            const top = msgs.scrollTop;
            msgs.innerHTML = "";
            showMessages();
            $("chat-title").textContent = data.chat.main ? "Zola" : data.chat.title;
            if (data.more) addLoadEarlier(id, data.start);
            data.messages.forEach(renderMessage);
            (data.actions || []).forEach(addActionCard);
            if (keepScroll) msgs.scrollTop = top; else scrollDown();
        } catch (e) {
            loading?.remove();
            if (!quiet) addZolaMessage(`Couldn't open this chat: ${e.message}`, { kind: "error" });
        }
    }

    function addLoadEarlier(id, before) {
        const btn = document.createElement("button");
        btn.className = "load-earlier";
        btn.textContent = "Show earlier messages";
        btn.addEventListener("click", async () => {
            btn.disabled = true;
            btn.textContent = "Loading…";
            try {
                const data = await api(`/api/chats/${encodeURIComponent(id)}?before=${before}`);
                const msgs = $("messages");
                const fromBottom = msgs.scrollHeight - msgs.scrollTop;
                const existing = [...msgs.childNodes].filter((n) => n !== btn);
                msgs.innerHTML = "";
                if (data.more) addLoadEarlier(id, data.start);
                data.messages.forEach(renderMessage);
                existing.forEach((n) => msgs.appendChild(n));
                tidyDayLines();
                if (state.loaded && state.loaded.id === id) state.loaded.start = data.start;
                msgs.scrollTop = msgs.scrollHeight - fromBottom;
            } catch (e) {
                btn.disabled = false;
                btn.textContent = "Couldn't load. Try again";
            }
        });
        $("messages").appendChild(btn);
    }

    // New notes from Zola (a request came in, a job finished) show up in the open chat without a reload.
    async function refreshOpenChat() {
        const id = state.chatId || (!state.separate ? mainId() : "");
        if (!id || state.busy || !$("app-screen").classList.contains("active")) return;
        try {
            const data = await api(`/api/chats/${encodeURIComponent(id)}?limit=1`);
            if (state.busy || (state.chatId || mainId()) !== id) return;
            const total = data.start + data.messages.length;
            if (!state.loaded || state.loaded.id !== id || total !== state.loaded.total) openChat(id, { quiet: true });
        } catch { /* try again next poll */ }
    }

    async function deleteChat(id) {
        const chat = state.chats.find((c) => c.id === id);
        if (!confirm(`Delete "${chat ? chat.title : "this chat"}"? This can't be undone.`)) return;
        try {
            await api(`/api/chats/${encodeURIComponent(id)}`, { method: "DELETE" });
            state.chats = state.chats.filter((c) => c.id !== id);
            if (state.chatId === id) openMain(); else renderChatList();
        } catch (e) { toast("Couldn't delete", e.message, "error"); }
    }

    // ------------------------------------------------------------ replying to an alert or a message
    function setReply(reply) {
        state.replyTo = reply;
        $("reply-title").textContent = reply.kind === "alert" ? `Replying to: ${reply.title}` : "Replying to Zola";
        $("reply-body").textContent = reply.body || "";
        const link = $("reply-link");
        link.hidden = !reply.link;
        if (reply.link) link.href = reply.link;
        $("reply-chip").hidden = false;
        const input = $("message-input");
        input.placeholder = "Tell Zola what to do…";
        if (!isTouch) input.focus();
    }

    function clearReply() {
        state.replyTo = null;
        $("reply-chip").hidden = true;
        $("message-input").placeholder = "Ask Zola anything…";
    }

    async function replyToAlert(n) {
        const other = n.link && n.link.match(/^\/\?chat=(c[a-f0-9]+)$/);
        toggleNotifPanel(false);
        state.shownNotifIds.add(n.id); // already on screen: no toast for it
        $("toasts").innerHTML = "";     // and clear any that would cover the reply box
        markRead([n.id]);
        if (other && !isMain(other[1])) { await openChat(other[1]); return; } // an old separate chat
        if (state.chatId !== mainId() || state.separate) await openMain();
        else closeSidebar();
        setReply({ kind: "alert", id: n.id, title: n.title, body: n.body, link: /^https:\/\//.test(n.link || "") ? n.link : "" });
    }

    async function openAlert(id) {
        try {
            const data = await api(`/api/notifications/${encodeURIComponent(id)}`);
            await replyToAlert(data.notification);
        } catch (e) {
            await openMain();
            toast("Alert not found", e.message, "error");
        }
    }

    function openSidebar() { $("sidebar").classList.add("open"); $("backdrop").hidden = false; }
    function closeSidebar() { $("sidebar").classList.remove("open"); $("backdrop").hidden = true; }

    // ------------------------------------------------------------ messages
    function showMessages() { $("welcome").hidden = true; $("messages").hidden = false; }
    function scrollDown() { const m = $("messages"); m.scrollTop = m.scrollHeight; }

    function addUserMessage(text, files, animate = true, reply = null, at = null) {
        showMessages();
        const el = document.createElement("div");
        el.className = "msg user";
        if (!animate) el.style.animation = "none";
        const pills = files.length ? `<div class="bubble-files">${files.map((f) => `<span class="file-pill">📎 ${escapeHtml(f)}</span>`).join("")}</div>` : "";
        const quote = reply ? `<span class="quote"><strong>${escapeHtml(reply.kind === "alert" ? reply.title || "Alert" : "Zola")}</strong><span>${escapeHtml(reply.body || "")}</span></span>` : "";
        el.innerHTML = `<div class="bubble">${quote}${escapeHtml(text)}${pills}</div>`;
        stampTime(el.querySelector(".bubble"), at);
        $("messages").appendChild(el);
        scrollDown();
    }

    function addEvent(text) {
        showMessages();
        const el = document.createElement("div");
        el.className = "msg-event";
        el.textContent = text;
        $("messages").appendChild(el);
    }

    function addZolaMessage(text, { kind = "", animate = true, at = null } = {}) {
        showMessages();
        const isNote = /^\(.*\)$/s.test(text.trim());
        const el = document.createElement("div");
        el.className = `msg zola${isNote ? " note" : ""}${kind ? " " + kind : ""}`;
        if (!animate) el.style.animation = "none";
        el.innerHTML = `<div class="avatar"><svg><use href="#zola-logo"/></svg></div><div class="bubble"></div>`;
        const bubble = el.querySelector(".bubble");
        bubble.innerHTML = isNote ? escapeHtml(text.trim().slice(1, -1)) : renderMarkdown(text);
        bubble.querySelectorAll("a[href]").forEach((a) => { a.target = "_blank"; a.rel = "noopener noreferrer"; });
        if (!isNote && kind !== "error") {
            const tools = document.createElement("div");
            tools.className = "msg-tools";
            tools.innerHTML = `<button data-act="reply">${icon("reply")}Reply</button><button data-act="copy">${icon("copy")}Copy</button><button data-act="speak">${icon("speaker")}<span>Listen</span></button>`;
            tools.querySelector('[data-act="reply"]').addEventListener("click", () => {
                const plain = text.replace(/[*_#`>\[\]]/g, "").replace(/\s+/g, " ").trim();
                setReply({ kind: "message", body: plain.length > 600 ? plain.slice(0, 600) + "…" : plain });
            });
            tools.querySelector('[data-act="copy"]').addEventListener("click", async (ev) => {
                try { await navigator.clipboard.writeText(text); ev.currentTarget.lastChild.textContent = "Copied"; } catch { /* ignore */ }
            });
            const speakBtn = tools.querySelector('[data-act="speak"]');
            speakBtn.addEventListener("click", () => speak(text, speakBtn));
            bubble.appendChild(tools);
        }
        stampTime(bubble, at);
        $("messages").appendChild(el);
        scrollDown();
        return el;
    }

    function addTyping(label = "Zola is thinking") {
        showMessages();
        const el = document.createElement("div");
        el.className = "msg zola";
        el.innerHTML = `<div class="avatar"><svg><use href="#zola-logo"/></svg></div><div class="bubble typing">${escapeHtml(label)}<span class="typing-dots"><span></span><span></span><span></span></span></div>`;
        $("messages").appendChild(el);
        scrollDown();
        return el;
    }

    // ------------------------------------------------------------ confirmation cards
    const ACTION_LABELS = {
        send_email: { title: "Email ready to send", icon: "mail", button: "Send email" },
        share_file: { title: "Ready to share", icon: "folder", button: "Share" },
        calendar_invite: { title: "Invitations ready", icon: "calendar", button: "Send invites" },
        triage_request: { title: "Is this important and urgent?", icon: "bell", button: "Yes, urgent", cancel: "Not urgent" },
    };

    function addActionCard(action) {
        const meta = ACTION_LABELS[action.kind] || { title: "Waiting for your OK", icon: "check", button: "Confirm" };
        const el = document.createElement("div");
        el.className = "action-card";
        const pairs = Array.isArray(action.details) ? action.details : Object.entries(action.details || {});
        const rows = pairs.map(([k, v]) =>
            `<dt>${escapeHtml(k)}</dt><dd class="${k === "Message" ? "body" : ""}">${escapeHtml(v)}</dd>`).join("");
        el.innerHTML = `
            <div class="action-head">${icon(meta.icon)}${escapeHtml(meta.title)}</div>
            <dl class="action-details">${rows}</dl>
            <div class="action-buttons">
                <button class="btn-primary" data-d="confirm">${escapeHtml(meta.button)}</button>
                <button class="btn-ghost" data-d="cancel">${escapeHtml(meta.cancel || "Cancel")}</button>
            </div>`;
        el.querySelectorAll("[data-d]").forEach((btn) => btn.addEventListener("click", async () => {
            const decision = btn.dataset.d;
            el.querySelectorAll("button").forEach((b) => (b.disabled = true));
            btn.textContent = decision === "confirm" ? "Working…" : (meta.cancel ? "Saving…" : "Cancelling…");
            try {
                const res = await api(`/api/actions/${encodeURIComponent(action.id)}`, { method: "POST", body: { decision } });
                setActionStatus(el, res.status, res.message);
            } catch (e) {
                setActionStatus(el, "failed", e.message);
            }
        }));
        $("messages").appendChild(el);
        scrollDown();
    }

    function setActionStatus(card, status, message) {
        const box = card.querySelector(".action-buttons");
        const sym = status === "done" ? icon("check") : status === "failed" ? icon("x") : "";
        box.outerHTML = `<div class="action-status ${escapeHtml(status)}">${sym}${escapeHtml(message)}</div>`;
    }

    // ------------------------------------------------------------ sending
    function setBusy(busy) {
        state.busy = busy;
        const btn = $("send-btn");
        btn.classList.toggle("stop", busy);
        btn.setAttribute("aria-label", busy ? "Stop waiting" : "Send");
        btn.innerHTML = icon(busy ? "stop" : "send");
    }

    function cancelWaiting() {
        if (state.abort) state.abort.abort();
    }

    async function send(textOverride) {
        if (state.busy) return;
        const input = $("message-input");
        const text = (textOverride ?? input.value).trim();
        const attachment = state.attachment;
        if (!text && !attachment) return;

        stopListening();
        markTiming("sent");
        const reply = state.replyTo;
        ensureToday();
        addUserMessage(text, attachment ? [attachment.name] : [], true, reply);
        input.value = "";
        autosize();
        clearAttachment();
        clearReply();

        const typing = addTyping();
        setBusy(true);
        hudState("thinking");
        if (state.live && hud()) { hud().setYou(text); hud().setZola(""); }
        state.abort = new AbortController();
        let streamed = false;
        try {
            const body = { message: text, chat_id: state.chatId || (state.separate ? null : mainId()), new_chat: !state.chatId && state.separate,
                attachment, timezone: tz(), live: state.live };
            if (reply) body.reply_to = reply.kind === "alert" ? { alert: reply.id } : { quote: reply.body };
            let data, liveBubble = null;
            if (window.ReadableStream && window.TextDecoder) {
                // words appear (or are spoken, in live voice) as Zola writes them, not all at the end
                const sink = state.live ? speakStream({ captions: true }) : textStream(typing, (b) => { liveBubble = b; });
                data = await streamChat(body, state.abort.signal, sink);
                streamed = true;
            } else {
                data = await api("/api/chat", { method: "POST", signal: state.abort.signal, body });
            }
            typing.remove();
            liveBubble?.remove(); // replaced by the finished message below
            const firstMessage = state.chatId !== data.chat_id;
            state.chatId = data.chat_id;
            state.separate = !isMain(data.chat_id);
            upsertChat(data.chat);
            if (firstMessage) $("chat-title").textContent = isMain(data.chat_id) ? "Zola" : data.chat.title;
            if (state.loaded && state.loaded.id === data.chat_id) state.loaded.total += 2;
            else state.loaded = { id: data.chat_id, total: 2, start: 0 };
            addZolaMessage(data.response, { animate: !liveBubble });
            (data.actions || []).forEach(addActionCard);
            if (state.live && !streamed) speak(data.response, null, { captions: true }); // captions appear as each part is spoken
        } catch (e) {
            typing.remove();
            if (e.name === "AbortError") {
                addZolaMessage("(Stopped waiting. If Zola was halfway through something, the result will appear when you reopen this chat.)");
            } else {
                addZolaMessage(e.message, { kind: "error" });
                if (state.live) { hudState("error"); hud()?.setZola(e.message); speak("Sorry, something went wrong."); }
            }
        } finally {
            state.abort = null;
            setBusy(false);
            if (state.live && !speech && !keepListening) startListening(); // nothing left to say: listen again
            else if (state.live && keepListening && $("message-input").value.trim()) {
                // they talked over Zola while her reply was still arriving: send once they pause
                clearTimeout(silenceTimer);
                silenceTimer = setTimeout(() => { if ($("message-input").value.trim()) send(); }, turnPause());
            }
        }
    }

    // Typed chat: show the reply as it's written. The finished message replaces this bubble at the end.
    function textStream(typing, onBubble) {
        let el = null, text = "", timer = null;
        const draw = () => {
            timer = null;
            if (!el) return;
            const body = el.querySelector(".bubble");
            body.innerHTML = renderMarkdown(text);
            scrollDown();
        };
        return {
            push(t) {
                if (!t) return;
                if (!el) {
                    typing.remove();
                    el = document.createElement("div");
                    el.className = "msg zola streaming";
                    el.innerHTML = `<div class="avatar">${typing.querySelector(".avatar")?.innerHTML || ""}</div><div class="bubble"></div>`;
                    $("messages").appendChild(el);
                    onBubble(el);
                }
                text += t;
                if (!timer) timer = setTimeout(draw, 60); // redraw at most ~16 times a second
            },
            reset() { text = ""; if (el) el.querySelector(".bubble").innerHTML = ""; },
            cancel() { clearTimeout(timer); },
            end() { clearTimeout(timer); },
        };
    }

    // Read the reply as it's written: live voice speaks each sentence as soon as it's complete;
    // typed chat shows the words as they arrive.
    async function streamChat(body, signal, speaker) {
        const res = await fetch("/api/chat", {
            method: "POST", signal, credentials: "same-origin",
            headers: { "X-Requested-With": "zola", "Content-Type": "application/json" },
            body: JSON.stringify({ ...body, stream: true }),
        });
        if (!(res.headers.get("content-type") || "").includes("text/event-stream")) {
            let data = {};
            try { data = await res.json(); } catch { data = { message: `Server error (${res.status}).` }; }
            if (res.status === 401) showAuth(data.code === "reauth" ? (data.message || "") : "");
            throw new Error(data.message || "Something went wrong.");
        }
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = "", result = null;
        try {
            for (;;) {
                const { value, done } = await reader.read();
                if (done) break;
                buf += decoder.decode(value, { stream: true });
                let cut;
                while ((cut = buf.indexOf("\n\n")) >= 0) {
                    const block = buf.slice(0, cut);
                    buf = buf.slice(cut + 2);
                    let ev = "message", payload = "";
                    for (const line of block.split("\n")) {
                        if (line.startsWith("event:")) ev = line.slice(6).trim();
                        else if (line.startsWith("data:")) payload += line.slice(5).trim();
                    }
                    if (!payload) continue;
                    const d = JSON.parse(payload);
                    if (ev === "text") { markTiming("text"); speaker.push(d.t); }
                    else if (ev === "reset") speaker.reset();
                    else if (ev === "done") result = d;
                    else if (ev === "error") {
                        speaker.cancel();
                        if (d.code === "reauth") showAuth(d.message || "");
                        throw new Error(d.message || "Something went wrong.");
                    }
                }
            }
        } catch (e) {
            speaker.cancel();
            throw e;
        }
        if (!result) { speaker.cancel(); throw new Error("The reply was cut off. Please try again."); }
        speaker.end();
        return result;
    }

    function autosize() {
        const t = $("message-input");
        t.style.height = "auto";
        t.style.height = Math.min(t.scrollHeight, 180) + "px";
    }

    // ------------------------------------------------------------ attachments
    function setAttachment(file) {
        if (!file) return;
        if (file.size > MAX_UPLOAD_MB * 1024 * 1024) {
            toast("File too big", `The limit is ${MAX_UPLOAD_MB} MB.`, "error");
            return;
        }
        const reader = new FileReader();
        reader.onload = (e) => {
            state.attachment = { name: file.name || "file", type: file.type || "application/octet-stream", base64: String(e.target.result).split(",")[1] };
            $("attachment-name").textContent = state.attachment.name;
            $("attachment-chip").hidden = false;
            if (!isTouch) $("message-input").focus();
        };
        reader.readAsDataURL(file);
    }

    function clearAttachment() {
        state.attachment = null;
        $("attachment-chip").hidden = true;
        $("file-input").value = "";
    }

    let videoStream = null;
    async function openCamera() {
        $("camera-modal").hidden = false;
        try {
            videoStream = await navigator.mediaDevices.getUserMedia({ video: true });
            $("webcam-video").srcObject = videoStream;
        } catch (err) {
            toast("Camera unavailable", err.message, "error");
            closeCamera();
        }
    }
    function closeCamera() {
        $("camera-modal").hidden = true;
        if (videoStream) { videoStream.getTracks().forEach((t) => t.stop()); videoStream = null; }
    }
    function capturePhoto() {
        const video = $("webcam-video"), canvas = $("webcam-canvas");
        canvas.width = video.videoWidth; canvas.height = video.videoHeight;
        const ctx = canvas.getContext("2d");
        ctx.translate(canvas.width, 0); ctx.scale(-1, 1);
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        state.attachment = { name: "camera-photo.jpg", type: "image/jpeg", base64: canvas.toDataURL("image/jpeg", 0.85).split(",")[1] };
        $("attachment-name").textContent = "camera-photo.jpg";
        $("attachment-chip").hidden = false;
        closeCamera();
    }

    // ------------------------------------------------------------ voice in
    // Two engines with the same behaviour. Deepgram (when the server has a key) streams
    // the microphone straight to Deepgram and is far more accurate with accents. The
    // browser's own recognition is the fallback, and is used whenever Deepgram fails.
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    let recognition = null, listening = false, keepListening = false, baseText = "", silenceTimer = null;

    // How long a pause ends your turn in live voice (Settings > Voice).
    function turnPause() {
        return { fast: 450, balanced: 700, patient: 1200 }[state.me?.settings?.turn_pause] || 700;
    }

    // ---- response timing: from the end of your words to Zola's first sound
    const timing = { heard: 0, sent: 0, text: 0, audio: 0 };
    function markTiming(step) {
        if (!state.live) return;
        const now = performance.now();
        if (step === "sent") { timing.sent = now; timing.text = 0; timing.audio = 0; if (!timing.heard || now - timing.heard > 5000) timing.heard = now; return; }
        if (timing[step] || !timing.sent) return;
        timing[step] = now;
        if (step === "audio") {
            const s = (ms) => (ms / 1000).toFixed(1) + "s";
            const total = now - timing.heard;
            const parts = `pause ${s(timing.sent - timing.heard)} · thinking ${s((timing.text || now) - timing.sent)} · voice ${s(now - (timing.text || now))}`;
            const el = $("hud-timing");
            if (el) { el.hidden = false; $("hud-timing-val").textContent = s(total); el.title = parts; }
            console.info(`[Zola timing] ${s(total)} from your last word to Zola's voice (${parts})`);
        }
    }

    function showHeard(text, settledSoon) {
        if (settledSoon > 1000) timing.heard = performance.now(); // words still coming in (not the final settle)
        // shared by both engines: fill the box, update the HUD, and in live mode send after a pause
        $("message-input").value = (baseText ? baseText + " " : "") + text.trim();
        autosize();
        if (state.live && hud()) { hud().setYou(text.trim()); hud().bump(); }
        if (state.live) {
            clearTimeout(silenceTimer);
            silenceTimer = setTimeout(() => { if ($("message-input").value.trim()) send(); }, settledSoon);
        }
    }

    function micOn() { listening = true; $("mic-btn").classList.add("recording"); hudState("listening"); }

    function startListening() {
        baseText = $("message-input").value.trim();
        keepListening = true;
        hudState("listening");
        startFace();
        if (deepgramWanted()) { dgListen(); return true; }
        return startBrowserListening();
    }

    function startBrowserListening() {
        if (!SR) {
            keepListening = false;
            toast("Voice not supported", "Try Chrome or Edge for voice input.", "error");
            return false;
        }
        if (!recognition) {
            recognition = new SR();
            recognition.continuous = true;
            recognition.interimResults = true;
            recognition.lang = listenLang();
            recognition.onstart = micOn;
            recognition.onresult = (e) => {
                let transcript = "";
                for (let i = 0; i < e.results.length; i++) transcript += e.results[i][0].transcript;
                showHeard(transcript, e.results[e.results.length - 1].isFinal ? turnPause() : Math.max(1500, turnPause() + 600));
            };
            recognition.onerror = (e) => {
                if (e.error === "not-allowed") { keepListening = false; toast("Microphone blocked", "Allow microphone access in your browser to talk to Zola.", "error"); }
            };
            recognition.onend = () => {
                if (keepListening && !dg.active) { try { recognition.start(); } catch { /* already started */ } }
                else { listening = false; $("mic-btn").classList.remove("recording"); }
            };
        }
        try { recognition.start(); } catch { /* already running */ }
        return true;
    }

    function listenLang() {
        // The accent the browser listens for. Nigerian English by default in Nigeria: far fewer mix-ups.
        const chosen = state.me?.settings?.listen_lang;
        if (chosen) return chosen;
        const nav = navigator.language || "en-US";
        if (nav.toLowerCase().startsWith("en") && tz() === "Africa/Lagos") return "en-NG";
        return nav;
    }

    // ---- loudspeaker (phones). While the microphone is open, Android treats the page like a phone call and
    // plays sound through the earpiece. With Speaker on, Zola lets go of the microphone while she talks (so
    // her voice comes out of the loudspeaker) and opens it again to listen. Tap the core to interrupt her.
    const speakerOn = () => { try { return localStorage.getItem("zola_speaker") !== "off"; } catch { return true; } };
    function setupSpeakerButton() {
        const btn = $("hud-speaker");
        if (!isMobileDevice()) return; // computers already use their speakers
        btn.hidden = false;
        const show = () => {
            btn.setAttribute("aria-pressed", String(speakerOn()));
            btn.setAttribute("aria-label", speakerOn() ? "Loudspeaker on. Tap for the earpiece" : "Earpiece. Tap for the loudspeaker");
            btn.title = speakerOn() ? "Loudspeaker" : "Earpiece";
        };
        show();
        if (IN_APP) window.ZolaApp.setSpeaker(speakerOn());
        btn.addEventListener("click", () => {
            try { localStorage.setItem("zola_speaker", speakerOn() ? "off" : "on"); } catch { /* ignore */ }
            show();
            if (IN_APP) window.ZolaApp.setSpeaker(speakerOn());
            if (speakerOn() && speech) releaseMic(); // switch now if she's talking
            toast(speakerOn() ? "Loudspeaker" : "Earpiece", speakerOn() ? "Zola talks through the loudspeaker. Tap the circle to interrupt her." : "Zola talks through the earpiece, and you can talk over her.");
        });
    }
    // In the Android app the loudspeaker is switched natively, so the microphone never has to let go
    const usesSpeaker = () => state.live && isMobileDevice() && speakerOn() && !IN_APP;

    function releaseMic() {
        try { dg.src?.disconnect(); dg.proc?.disconnect(); } catch { /* ignore */ }
        dg.src = dg.proc = null;
        dg.stream?.getTracks().forEach((t) => t.stop());
        dg.stream = null;
    }

    async function reopenMic() {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
        if (dg.stream) { stream.getTracks().forEach((t) => t.stop()); return; }
        dg.stream = stream;
        dgWireAudio();
    }

    // ---- talking over Zola (cloud speech only): keep hearing while she speaks, ignore her own voice
    function listenForInterrupt() {
        keepListening = false;
        clearTimeout(silenceTimer);
        if (recognition && listening) { try { recognition.stop(); } catch { /* ignore */ } }
        if (usesSpeaker()) { // let go of the microphone so the phone uses the loudspeaker
            dgPause();
            releaseMic();
            listening = false;
            $("mic-btn").classList.remove("recording");
            return;
        }
        const can = state.live && state.me?.settings?.voice_interrupt !== false && dg.active && dg.ws && dg.ws.readyState === WebSocket.OPEN;
        if (!can) { stopListening(); return; }
        dg.guard = true;
        dg.finals = [];
        dg.interim = "";
        dg.sending = true;
        listening = false;
        $("mic-btn").classList.remove("recording");
    }

    const speechWords = (t) => (t || "").toLowerCase().replace(/[^a-z0-9' ]+/g, " ").split(/\s+/).filter(Boolean);
    function isEcho(text) {
        // speech recognition picking up Zola's own voice from the speakers: the words match what she's saying
        const said = new Set(speechWords(speech?.spoken));
        const words = speechWords(text);
        if (!said.size || !words.length) return false;
        return words.filter((w) => said.has(w)).length / words.length >= 0.6;
    }

    function guardHeard(text, final) {
        const words = speechWords(text);
        if (words.length < (final ? 2 : 3)) return;
        if (isEcho(text)) { dg.finals = []; dg.interim = ""; return; }
        console.info("[Voice] you talked over Zola: stopping to listen");
        dg.guard = false;
        stopSpeaking();
        keepListening = true;
        baseText = "";
        micOn();
        showHeard(text, final ? turnPause() : Math.max(1600, turnPause() + 600));
    }

    function stopListening() {
        dg.guard = false;
        keepListening = false;
        clearTimeout(silenceTimer);
        if (dg.active) {
            // in live voice, keep the connection open between turns (no re-connect delay); otherwise close it
            if (state.live) dgPause(); else dgClose();
        }
        if (recognition && listening) { try { recognition.stop(); } catch { /* ignore */ } }
        listening = false;
        $("mic-btn").classList.remove("recording");
    }

    function endVoiceSession() {
        stopListening();
        dgClose();
    }

    // ---- Deepgram streaming
    const dg = {
        active: false, sending: false, ws: null, ctx: null, stream: null, src: null, proc: null,
        keepAlive: null, finals: [], interim: "", disabled: false, failures: 0,
        provider: "", avoid: [], first: false, context: "",
    };
    const SCRIBE_ERRORS = new Set(["error", "auth_error", "quota_exceeded", "unaccepted_terms", "rate_limited", "resource_exhausted",
        "session_time_limit_exceeded", "input_error", "invalid_request", "chunk_size_exceeded", "transcriber_error", "queue_overflow"]);

    function deepgramWanted() {
        return ["cloud", "deepgram"].includes(state.me?.voice_input) && !dg.disabled
            && "WebSocket" in window && navigator.mediaDevices?.getUserMedia;
    }

    function dgFallback(why) {
        console.warn(`[Voice] ${dg.provider || "cloud speech"} unavailable:`, why);
        if (dg.provider === "elevenlabs" && !dg.avoid.includes("elevenlabs")) {
            dg.avoid.push("elevenlabs"); // try Deepgram (if set up) before giving up on cloud speech
            dgClose();
            if (keepListening) dgListen();
            return;
        }
        dgClose();
        if (++dg.failures >= 2) dg.disabled = true; // stop retrying for this session
        if (keepListening) startBrowserListening();
    }

    async function dgListen() {
        dg.guard = false;
        dg.finals = [];
        dg.interim = "";
        if (dg.active && dg.ws && dg.ws.readyState === WebSocket.OPEN) {
            if (!dg.stream) { // let go of while Zola was talking on the loudspeaker
                try { await reopenMic(); } catch (e) { dgFallback(e && e.message); return; }
                if (!keepListening) return;
            }
            dg.sending = true; micOn(); return;
        }
        dg.active = true;
        // the audio context must start inside the tap, before any waiting
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!dg.ctx) dg.ctx = new AC();
        if (dg.ctx.state === "suspended") dg.ctx.resume().catch(() => {});
        try {
            const [grant, stream] = await Promise.all([
                api("/api/stt/token", { method: "POST", body: { avoid: dg.avoid } }),
                navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } }),
            ]);
            if (!keepListening) { stream.getTracks().forEach((t) => t.stop()); dg.active = false; return; }
            dg.stream = stream;
            dg.provider = grant.provider || "deepgram";
            let ws;
            if (dg.provider === "elevenlabs") {
                const q = new URLSearchParams({
                    model_id: grant.model || "scribe_v2_realtime", token: grant.token, audio_format: "pcm_16000",
                    language_code: grant.language || "en", commit_strategy: "vad", vad_silence_threshold_secs: String(turnPause() / 1000),
                });
                (grant.keyterms || []).forEach((k) => q.append("keyterms", k));
                ws = new WebSocket(`${grant.url}?${q}`);
                dg.first = true;
                // what Zola last said helps Scribe understand short answers like "yes, send it"
                dg.context = [...document.querySelectorAll(".msg.zola .bubble:not(.typing)")].pop()?.textContent?.slice(-300) || "";
            } else {
                const q = new URLSearchParams({
                    model: grant.model || "nova-3", language: grant.language || "en", encoding: "linear16",
                    sample_rate: "16000", channels: "1", interim_results: "true", smart_format: "true",
                    endpointing: "300", utterance_end_ms: "1000", vad_events: "true",
                });
                (grant.keyterms || []).forEach((k) => q.append("keyterm", k));
                ws = new WebSocket(`${grant.url}?${q}`, ["bearer", grant.token]);
            }
            ws.binaryType = "arraybuffer";
            dg.ws = ws;
            ws.onopen = () => {
                dg.failures = 0;
                dg.sending = keepListening;
                if (keepListening) micOn();
                if (dg.provider === "deepgram") {
                    dg.keepAlive = setInterval(() => {
                        if (ws.readyState === WebSocket.OPEN && !dg.sending) ws.send(JSON.stringify({ type: "KeepAlive" }));
                    }, 4000);
                }
                dgWireAudio();
            };
            ws.onmessage = (ev) => dgMessage(ev.data);
            ws.onerror = () => { if (dg.ws === ws) dgFallback("connection error"); };
            ws.onclose = (ev) => {
                if (dg.ws !== ws) return;
                const wasListening = keepListening && dg.sending;
                dgClose();
                if (wasListening) dgFallback(`connection closed (${ev.code}${ev.reason ? " " + ev.reason : ""})`);
            };
        } catch (e) {
            if (e && e.name === "NotAllowedError") {
                keepListening = false;
                dgClose();
                toast("Microphone blocked", "Allow microphone access in your browser to talk to Zola.", "error");
                return;
            }
            dgFallback(e && e.message);
        }
    }

    function dgWireAudio() {
        const ctx = dg.ctx;
        dg.src = ctx.createMediaStreamSource(dg.stream);
        dg.proc = ctx.createScriptProcessor(4096, 1, 1);
        const ratio = ctx.sampleRate / 16000;
        dg.proc.onaudioprocess = (e) => {
            if (!dg.sending || !dg.ws || dg.ws.readyState !== WebSocket.OPEN) return;
            const input = e.inputBuffer.getChannelData(0);
            const out = new Int16Array(Math.floor(input.length / ratio));
            for (let i = 0; i < out.length; i++) {
                // average the samples that fall into each 16 kHz slot, then convert to 16-bit
                const a = Math.floor(i * ratio), b = Math.min(input.length, Math.floor((i + 1) * ratio));
                let sum = 0;
                for (let j = a; j < b; j++) sum += input[j];
                const v = Math.max(-1, Math.min(1, sum / Math.max(1, b - a)));
                out[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
            }
            if (dg.provider === "elevenlabs") {
                const bytes = new Uint8Array(out.buffer);
                let bin = "";
                for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
                const msg = { message_type: "input_audio_chunk", audio_base_64: btoa(bin), commit: false, sample_rate: 16000 };
                if (dg.first && dg.context) msg.previous_text = dg.context; // only allowed on the first chunk
                dg.first = false;
                dg.ws.send(JSON.stringify(msg));
            } else {
                dg.ws.send(out.buffer);
            }
        };
        const mute = ctx.createGain();
        mute.gain.value = 0; // keeps the processor running without playing the mic back
        dg.src.connect(dg.proc);
        dg.proc.connect(mute);
        mute.connect(ctx.destination);
    }

    function dgMessage(raw) {
        let m;
        try { m = JSON.parse(raw); } catch { return; }
        if (dg.provider === "elevenlabs") {
            const kind = m.message_type;
            if (SCRIBE_ERRORS.has(kind)) {
                if (kind === "insufficient_audio_activity") return;
                if (kind === "session_time_limit_exceeded") { dgClose(); if (keepListening) dgListen(); return; } // just start a new session
                return dgFallback(`${kind}: ${m.error || ""}`);
            }
            if (!dg.sending) return;
            if (kind === "partial_transcript") {
                dg.interim = (m.text || "").trim();
            } else if (kind === "committed_transcript") {
                const text = (m.text || "").trim();
                if (text) dg.finals.push(text);
                dg.interim = "";
            } else return;
            const heard = [...dg.finals, dg.interim].filter(Boolean).join(" ");
            if (dg.guard) return guardHeard(heard, kind === "committed_transcript");
            if (heard) showHeard(heard, kind === "committed_transcript" ? 120 : Math.max(1600, turnPause() + 600));
            return;
        }
        if (!dg.sending) return;
        if (m.type === "Results") {
            const text = (m.channel?.alternatives?.[0]?.transcript || "").trim();
            if (m.is_final) { if (text) dg.finals.push(text); dg.interim = ""; }
            else dg.interim = text;
            const heard = [...dg.finals, dg.interim].filter(Boolean).join(" ");
            if (dg.guard) return guardHeard(heard, Boolean(m.is_final));
            if (heard) showHeard(heard, m.speech_final ? Math.max(120, turnPause() - 300) : Math.max(1600, turnPause() + 600));
        } else if (m.type === "UtteranceEnd" && dg.finals.length && state.live && !dg.guard) {
            clearTimeout(silenceTimer);
            if ($("message-input").value.trim()) send();
        }
    }

    function dgPause() {
        dg.guard = false;
        dg.sending = false;
        dg.finals = [];
        dg.interim = "";
    }

    function dgClose() {
        dg.sending = false;
        dg.active = false;
        clearInterval(dg.keepAlive);
        const ws = dg.ws;
        dg.ws = null;
        if (ws) {
            try { if (ws.readyState === WebSocket.OPEN && dg.provider !== "elevenlabs") ws.send(JSON.stringify({ type: "CloseStream" })); } catch { /* ignore */ }
            try { ws.close(); } catch { /* ignore */ }
        }
        try { dg.src?.disconnect(); dg.proc?.disconnect(); } catch { /* ignore */ }
        dg.src = dg.proc = null;
        dg.stream?.getTracks().forEach((t) => t.stop()); // turns the microphone light off
        dg.stream = null;
    }

    const hud = () => window.ZolaHUD;
    const hudState = (s) => { if (state.live && hud()) hud().setState(s); };

    function voiceLabel() {
        const opt = $("voice-select").selectedOptions?.[0];
        const v = state.me?.settings?.voice || "";
        return opt?.textContent?.split("·")[0].trim() || (v.match(/-([A-Z][a-z]+)(?:Multilingual)?Neural/) || [])[1] || "Zola";
    }

    function toggleLive() {
        state.live = !state.live;
        const btn = $("live-toggle");
        btn.classList.toggle("on", state.live);
        btn.setAttribute("aria-pressed", String(state.live));
        if (state.live) {
            unlockAudio();
            if (faceWanted()) { // a tap is needed for phones to let the face's voice play later
                const fa = $("hud-face-audio");
                fa.src = SILENT_WAV;
                fa.play().catch(() => {});
            }
            const s = state.me?.settings || {};
            hud()?.open({
                player,
                voice: voiceLabel(),
                systems: [[String(state.me?.ai_model || "").startsWith("claude") ? "CLAUDE" : "AI", true],
                    ["GMAIL", true], ["CALENDAR", true], ["DRIVE", true], ["MONEY", Boolean(state.me?.money_tracking)],
                    ["ALERTS", s.email_alerts !== "off"], ["PUSH", Boolean(state.pushOn)], ["PHONE", Boolean(s.phone)]],
            });
            showFace(false);
            if (!startListening()) {
                state.live = false;
                btn.classList.remove("on");
                hud()?.close();
                closeFace();
            }
        } else {
            endVoiceSession();
            stopSpeaking();
            hud()?.close();
            closeFace();
        }
    }

    function hudCoreTap() {
        if (!state.live) return;
        const s = hud()?.getState();
        if (s === "speaking") { stopSpeaking(); startListening(); }
        else if (s === "muted" || s === "standby" || s === "error") startListening();
    }

    function hudMute() {
        if (!state.live) return;
        if (hud()?.getState() === "muted") startListening();
        else { stopListening(); stopSpeaking(); hudState("muted"); }
    }

    // ------------------------------------------------------------ theme
    const THEME_LABELS = { system: "Matches your device", light: "Day", dark: "Night" };
    const THEME_ICONS = { system: "i-monitor", light: "i-sun", dark: "i-moon" };

    function showThemeButton() {
        const pref = window.ZolaTheme ? window.ZolaTheme.get() : "system";
        const btn = $("theme-btn");
        if (!btn) return;
        btn.querySelector("use").setAttribute("href", "#" + THEME_ICONS[pref]);
        const label = `Theme: ${THEME_LABELS[pref].toLowerCase()} (tap to change)`;
        btn.setAttribute("aria-label", label);
        btn.title = label;
    }

    // ------------------------------------------------------------ talking face (Simli)
    const faceWanted = () => Boolean(window.ZolaFace && state.me?.live_face && state.me?.settings?.live_look === "video");
    const baseLook = () => (state.me?.settings?.live_look === "orb" ? "orb" : "holo"); // what shows when there's no video
    const faceReady = () => Boolean(window.ZolaFace && ZolaFace.ready() && state.live);
    let faceWarned = false;

    function showFace(on, note = "") {
        const box = $("hud-face");
        if (!box) return;
        box.hidden = !on;
        $("hud")?.classList.toggle("has-face", on);
        hud()?.setLook?.(on ? "video" : baseLook());
        $("hud-face-note").textContent = note;
        $("hud-face-note").hidden = !note;
        const hint = document.querySelector(".hud-hint");
        if (hint) hint.textContent = `Tap the ${on || baseLook() === "holo" ? "face" : "core"} to talk or to interrupt · Esc to close`;
    }

    const LOOK_HINTS = {
        holo: "A glowing wireframe face drawn on your device. It blinks, looks around and moves its lips with Zola's voice. Free.",
        orb: "The original glowing orb that pulses with the voice.",
        video: "A realistic face streamed from Simli, lip-synced to Zola's voice. Simli charges per minute it's on screen; it closes after 2 quiet minutes.",
    };

    function showLookHint() {
        const v = $("live-look").value;
        $("look-hint").textContent = LOOK_HINTS[v] || "";
        $("simli-settings").hidden = v !== "video";
    }

    async function faceToken() {
        const d = await api("/api/face/token", { method: "POST" });
        return d.session_token;
    }

    function startFace() {
        if (!state.live || !faceWanted() || ZolaFace.ready() || ZolaFace.opening()) return;
        showFace(true, "Connecting face…");
        ZolaFace.open({ video: $("hud-face-video"), audio: $("hud-face-audio") }, faceToken).then((ok) => {
            if (!state.live) { ZolaFace.close(); return; }
            showFace(ok, "");
        });
    }

    function closeFace() {
        if (window.ZolaFace) ZolaFace.close();
        showFace(false);
    }

    if (window.ZolaFace) {
        ZolaFace.onStatus((s, detail) => {
            if (s === "failed" && state.live) {
                showFace(false);
                if (!faceWarned) {
                    faceWarned = true;
                    toast("Face unavailable", `${detail || "It couldn't start"}. Live voice carries on with the voice only.`, "error");
                }
            }
            if (s === "closed" && state.live) showFace(false); // closed after quiet minutes; reopens when you talk
        });
    }

    // Speak through the face: Simli plays the voice in sync with the lips.
    async function speakWithFace(chunks, id, caption, opts) {
        const pending = [];
        const get = (i) => (pending[i] = pending[i] || fetchSpeech(chunks[i], opts, true));
        chunks.slice(0, 4).forEach((_, k) => get(k).catch(() => {}));
        let playhead = 0;
        let said = "";
        for (let i = 0; i < chunks.length; i++) {
            const buf = await get(i);
            if (id !== speechSeq) return;
            if (i + 4 < chunks.length) get(i + 4).catch(() => {});
            const seconds = await ZolaFace.push(buf);
            const now = performance.now() / 1000;
            const start = Math.max(playhead, now + ZolaFace.latency);
            playhead = start + seconds;
            const text = chunks[i];
            setTimeout(() => {
                if (id !== speechSeq) return;
                hudState("speaking");
                said = (said ? said + " " : "") + text;
                caption(said);
            }, Math.max(0, (start - now) * 1000));
        }
        while (performance.now() / 1000 < playhead + 0.2) {
            if (id !== speechSeq) return;
            await new Promise((r) => setTimeout(r, 100));
        }
    }

    // ------------------------------------------------------------ voice out
    // Natural AI voice from the server, fetched sentence by sentence so it starts quickly.
    // If the server voice isn't available, the browser's built-in voice takes over.
    const player = new Audio();
    player.preload = "auto";
    const SILENT_WAV = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=";
    let audioUnlocked = false;
    let speech = null;
    let speechSeq = 0;
    let warnedFallback = false;

    function unlockAudio() {
        // iPhones only allow audio after a tap: prime the player on the first one
        if (audioUnlocked) return;
        audioUnlocked = true;
        player.src = SILENT_WAV;
        player.play().catch(() => {});
    }

    function plainForSpeech(text) {
        return String(text || "")
            .replace(/```[\s\S]*?```/g, " ")
            .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
            .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
            .replace(/https?:\/\/\S+/g, "")
            .replace(/<[^>]*>/g, "")
            .replace(/^\s*[-*+•]\s+/gm, "")
            .replace(/^\s*\d+[.)]\s+/gm, "")
            .replace(/[*_#`~>|]/g, "")
            .replace(/([^\s.!?:;,])\n/g, "$1.\n")
            .replace(/\s+/g, " ")
            .trim();
    }

    function chunkSpeech(text) {
        // a short first chunk so Zola starts talking fast, bigger ones after
        const sentences = text.match(/[^.!?]+[.!?]+["')\]]*\s*|[^.!?]+$/g) || [text];
        const chunks = [];
        let cur = "";
        for (const s of sentences) {
            const limit = chunks.length === 0 ? 110 : 320;
            if (cur && (cur + s).length > limit) { chunks.push(cur.trim()); cur = ""; }
            cur += s;
        }
        if (cur.trim()) chunks.push(cur.trim());
        return chunks.slice(0, 15);
    }

    async function fetchSpeech(text, opts, asBuffer = false) {
        const res = await fetch("/api/tts", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", "X-Requested-With": "zola" },
            body: JSON.stringify({ text, voice: opts.voice, rate: opts.rate }),
        });
        if (!res.ok) throw new Error(`voice ${res.status}`);
        if (asBuffer) return res.arrayBuffer();
        return URL.createObjectURL(await res.blob());
    }

    function playUrl(url, id) {
        return new Promise((resolve, reject) => {
            const done = () => { player.onended = player.onerror = player.onpause = null; };
            player.onended = () => { done(); resolve(); };
            player.onerror = () => { done(); reject(new Error("playback failed")); };
            player.onpause = () => { if (id !== speechSeq) { done(); resolve(); } };
            player.src = url;
            player.play().catch((e) => { done(); reject(e); });
        });
    }

    // Play speech while it's still being made (first sentence of a live reply), where the browser can.
    function canStreamAudio() {
        const MS = window.MediaSource || window.ManagedMediaSource;
        try { return Boolean(MS && MS.isTypeSupported && MS.isTypeSupported("audio/mpeg") && window.ReadableStream); } catch { return false; }
    }

    async function playStreamed(text, opts, id, onStart) {
        const MS = window.MediaSource || window.ManagedMediaSource;
        const res = await fetch("/api/tts", {
            method: "POST", credentials: "same-origin",
            headers: { "Content-Type": "application/json", "X-Requested-With": "zola" },
            body: JSON.stringify({ text, voice: opts.voice, rate: opts.rate, stream: true }),
        });
        if (!res.ok || !res.body) throw new Error(`voice ${res.status}`);
        const ms = new MS();
        const url = URL.createObjectURL(ms);
        let started = false;
        try {
            player.disableRemotePlayback = true; // needed for Safari's ManagedMediaSource
            await new Promise((resolve) => { ms.addEventListener("sourceopen", resolve, { once: true }); player.src = url; });
            const sb = ms.addSourceBuffer("audio/mpeg");
            const append = (chunk) => new Promise((resolve, reject) => {
                sb.addEventListener("updateend", resolve, { once: true });
                sb.addEventListener("error", () => reject(new Error("audio append failed")), { once: true });
                sb.appendBuffer(chunk);
            });
            const finished = new Promise((resolve, reject) => {
                const done = () => { player.onended = player.onerror = player.onpause = null; };
                player.onended = () => { done(); resolve(); };
                player.onerror = () => { done(); reject(new Error("playback failed")); };
                player.onpause = () => { if (id !== speechSeq) { done(); resolve(); } };
            });
            const reader = res.body.getReader();
            for (;;) {
                const { value, done } = await reader.read();
                if (id !== speechSeq) { reader.cancel().catch(() => {}); return; }
                if (done) break;
                if (!value || !value.byteLength) continue;
                await append(value);
                if (!started) {
                    started = true;
                    onStart();
                    await player.play();
                }
            }
            if (ms.readyState === "open") ms.endOfStream();
            if (!started) throw new Error("no audio");
            await finished;
        } catch (e) {
            if (!started) throw e; // nothing played yet: caller falls back to the normal way
        } finally {
            URL.revokeObjectURL(url);
        }
    }

    function setSpeakBtn(btn, on) {
        const label = btn && btn.querySelector("span");
        if (label) label.textContent = on ? "Stop" : "Listen";
    }

    function stopSpeaking() {
        speechSeq++;
        if (speech) setSpeakBtn(speech.btn, false);
        speech = null;
        try { player.pause(); } catch { /* ignore */ }
        if (window.ZolaFace) ZolaFace.clear();
        if ("speechSynthesis" in window) speechSynthesis.cancel();
    }

    function finishSpeaking() {
        if (speech) setSpeakBtn(speech.btn, false);
        speech = null;
        if (state.live && !state.busy) startListening();
    }

    // Speak text that is still arriving: push() pieces as they come, end() when it's complete.
    function speakStream(opts = {}) {
        stopSpeaking();
        if (state.live) listenForInterrupt(); // hear the user talk over Zola, but not Zola herself
        const id = ++speechSeq;
        speech = { id, btn: null, spoken: "" };
        const caption = (t) => { if (opts.captions && state.live) hud()?.setZola(t); };
        let raw = "", ended = false, cancelled = false;
        const chunks = [];
        let waiters = [];
        const wake = () => { const w = waiters; waiters = []; w.forEach((r) => r()); };
        function cut(final) {
            // whole sentences only; a short first one so speech starts fast
            for (;;) {
                const min = chunks.length ? 60 : 8, max = chunks.length ? 320 : 140;
                const re = /[.!?\n]["')\]]*(\s|$)/g;
                let m, end = -1;
                while ((m = re.exec(raw))) {
                    const e = m.index + m[0].length;
                    if (e >= min) { end = e; break; }
                }
                if (end < 0 && raw.length > max) { const sp = raw.lastIndexOf(" ", max); end = sp > min ? sp + 1 : max; }
                if (end < 0) break;
                const piece = plainForSpeech(raw.slice(0, end));
                raw = raw.slice(end);
                if (piece) chunks.push(piece);
            }
            if (final) { const rest = plainForSpeech(raw); raw = ""; if (rest) chunks.push(rest); }
        }
        const next = async (i) => {
            while (i >= chunks.length && !ended && !cancelled) await new Promise((r) => waiters.push(r));
            return !cancelled && i < chunks.length ? chunks[i] : null;
        };
        (async () => {
            const useFace = faceReady();
            const pending = [];
            const get = (i) => (pending[i] = pending[i] || fetchSpeech(chunks[i], opts, useFace));
            let said = "", playhead = 0;
            for (let i = 0; ; i++) {
                const text = await next(i);
                if (text === null || id !== speechSeq) break;
                speech.spoken = (speech.spoken ? speech.spoken + " " : "") + text;
                if (i === 0 && !useFace && opts.stream !== false && canStreamAudio()) {
                    // the first sentence plays while it's still being made; the next ones are fetched meanwhile
                    const later = () => { for (let k = 1; k < Math.min(chunks.length, 4); k++) get(k).catch(() => {}); };
                    try {
                        await playStreamed(text, opts, id, () => {
                            markTiming("audio");
                            hudState("speaking");
                            said = text;
                            caption(said);
                            later();
                        });
                        if (id !== speechSeq) return;
                        continue;
                    } catch (e) {
                        if (id !== speechSeq) return;
                        console.warn("[Voice] streamed audio unavailable, using the normal way:", e && e.message);
                    }
                }
                for (let k = i; k < Math.min(chunks.length, i + 3); k++) get(k).catch(() => {});
                try {
                    const audio = await get(i);
                    if (id !== speechSeq) return;
                    if (useFace) {
                        const seconds = await ZolaFace.push(audio);
                        const now = performance.now() / 1000;
                        const start = Math.max(playhead, now + ZolaFace.latency);
                        playhead = start + seconds;
                        setTimeout(() => { if (id === speechSeq) { markTiming("audio"); hudState("speaking"); said = (said ? said + " " : "") + text; caption(said); } }, Math.max(0, (start - now) * 1000));
                        continue;
                    }
                    hudState("speaking");
                    said = (said ? said + " " : "") + text;
                    caption(said);
                    markTiming("audio");
                    try { await playUrl(audio, id); } finally { URL.revokeObjectURL(audio); }
                } catch (e) {
                    if (id !== speechSeq) return;
                    if (!warnedFallback) { warnedFallback = true; toast("Using the basic voice", "The AI voice isn't reachable right now, so Zola is using your browser's voice."); }
                    hudState("speaking");
                    said = (said ? said + " " : "") + text;
                    caption(said);
                    await browserSpeak(text);
                }
                if (id !== speechSeq) return;
            }
            while (playhead && performance.now() / 1000 < playhead + 0.2) {
                if (id !== speechSeq) return;
                await new Promise((r) => setTimeout(r, 100));
            }
            if (id === speechSeq && !cancelled) finishSpeaking();
        })();
        return {
            push(t) { if (cancelled || ended) return; raw += t; cut(false); wake(); },
            reset() { raw = ""; },
            end() { if (ended) return; cut(true); ended = true; wake(); },
            cancel() { cancelled = true; ended = true; wake(); if (id === speechSeq) stopSpeaking(); },
        };
    }

    async function speak(text, btn, opts = {}) {
        const togglingOff = btn && speech && speech.btn === btn;
        stopSpeaking();
        if (togglingOff) return;
        const clean = plainForSpeech(text);
        if (!clean) return;
        if (state.live) listenForInterrupt();
        const id = ++speechSeq;
        speech = { id, btn, spoken: clean };
        setSpeakBtn(btn, true);

        const chunks = chunkSpeech(clean);
        const caption = (t) => { if (opts.captions && state.live) hud()?.setZola(t); };
        if (faceReady()) {
            try {
                await speakWithFace(chunks, id, caption, opts);
                if (id === speechSeq) finishSpeaking();
                return;
            } catch (e) {
                if (id !== speechSeq) return;
                ZolaFace.clear(); // the face failed mid-reply: say it with the voice only
            }
        }
        const pending = [];
        const get = (i) => (pending[i] = pending[i] || fetchSpeech(chunks[i], opts));
        // ask for every part at once (a few at a time) so there are no gaps between sentences
        chunks.slice(0, 4).forEach((_, k) => get(k).catch(() => {}));
        let i = 0;
        let said = "";
        try {
            for (; i < chunks.length; i++) {
                const url = await get(i);
                if (id !== speechSeq) return;
                if (i + 4 < chunks.length) get(i + 4).catch(() => {});
                hudState("speaking");
                said = (said ? said + " " : "") + chunks[i];
                caption(said); // show the words as they're heard, not before
                try { await playUrl(url, id); } finally { URL.revokeObjectURL(url); }
                if (id !== speechSeq) return;
            }
        } catch (e) {
            if (id !== speechSeq) return;
            if (!warnedFallback) {
                warnedFallback = true;
                toast("Using the basic voice", "The AI voice isn't reachable right now, so Zola is using your browser's voice.");
            }
            hudState("speaking");
            caption(chunks.join(" "));
            await browserSpeak(chunks.slice(i).join(" "));
            if (id !== speechSeq) return;
        }
        finishSpeaking();
    }

    function bestVoice() {
        const voices = speechSynthesis.getVoices();
        if (!voices.length) return null;
        const preferred = ["Google UK English Female", "Google US English", "Microsoft Jenny Online (Natural)", "Microsoft Aria Online (Natural)", "Samantha", "Karen", "Daniel"];
        for (const n of preferred) { const v = voices.find((x) => x.name.includes(n)); if (v) return v; }
        return voices.find((v) => v.lang.startsWith("en") && /Natural|Neural|Google/.test(v.name))
            || voices.find((v) => v.lang.startsWith("en")) || voices[0];
    }

    function browserSpeak(text) {
        return new Promise((resolve) => {
            if (!("speechSynthesis" in window) || !text) return resolve();
            const u = new SpeechSynthesisUtterance(text);
            const v = bestVoice();
            if (v) u.voice = v;
            u.onend = u.onerror = () => resolve();
            speechSynthesis.speak(u);
        });
    }

    function stopEverything() {
        endVoiceSession();
        stopSpeaking();
        clearInterval(state.notifTimer);
    }

    // ------------------------------------------------------------ settings
    function showTab(name) {
        document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
        document.querySelector(`.tab[data-tab="${name}"]`)?.scrollIntoView({ inline: "nearest", block: "nearest" });
        document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.dataset.panel !== name; });
        if (name === "routines") loadRoutines();
        if (name === "apps") loadApps();
        if (name === "memory") loadMemory();
        if (name === "booking") loadBooking();
    }

    function drawBooking(data) {
        const b = data.booking;
        state.booking = data;
        $("bk-enabled").checked = Boolean(b.enabled);
        $("bk-status").textContent = b.enabled ? (b.auto ? "On: bookings go straight in" : "On: you confirm each request") : "Off";
        $("bk-link-row").hidden = !(b.enabled && data.link);
        $("bk-link").value = data.link || "";
        $("bk-open").href = data.link || "#";
        $("bk-requests").hidden = !data.waiting;
        $("bk-requests").textContent = `${data.waiting} request${data.waiting === 1 ? "" : "s"} waiting: open`;
        if (!$("bk-slug").value) $("bk-slug").value = b.slug || data.suggested_slug || "";
        if (b.enabled) $("bk-more").open = true;
        document.querySelectorAll("#bk-days button").forEach((x) => x.classList.toggle("on", b.days.includes(x.dataset.day)));
        $("bk-start").value = b.start;
        $("bk-end").value = b.end;
        $("bk-lengths").innerHTML = data.lengths.map((m) =>
            `<label class="check"><input type="checkbox" value="${m}" ${b.lengths.includes(m) ? "checked" : ""}> ${m} min</label>`).join("");
        $("bk-notice").value = b.notice_hours;
        $("bk-ahead").value = b.days_ahead;
        $("bk-buffer").value = b.buffer;
        $("bk-auto").checked = Boolean(b.auto);
        $("bk-title").value = b.title || "";
        $("bk-intro").value = b.intro || "";
    }

    function drawRequests(data) {
        const r = data.settings;
        state.requests = data;
        $("rq-enabled").checked = Boolean(r.enabled);
        $("rq-status").textContent = r.enabled ? "On: share the link below" : "Off";
        $("rq-link-row").hidden = !(r.enabled && data.link);
        $("rq-link").value = data.link || "";
        $("rq-open").href = data.link || "#";
        $("rq-email").checked = r.email_alias !== false;
        $("rq-alias").value = data.alias || "";
        $("rq-alias-text").textContent = data.alias || "your +zola address";
        $("rq-alias-row").hidden = !$("rq-email").checked;
        $("rq-receipts").checked = Boolean(r.receipts);
        $("rq-intro").value = r.intro || "";
        $("bk-slug").value = data.slug || $("bk-slug").value;
        const fmt = (iso) => new Date(iso).toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
        $("rq-list").innerHTML = data.open.length ? data.open.slice().reverse().map((i) =>
            `<div class="request-item"><span><strong>${escapeHtml(i.title)}</strong><small>${escapeHtml(i.name)}${i.due ? " · due " + escapeHtml(fmt(i.due)) : ""}${i.urgent ? " · urgent" : ""}</small></span>`
            + `<button type="button" class="btn-ghost" data-done="${escapeHtml(i.id)}">Done</button></div>`).join("")
            : '<p class="set-hint">None open.</p>';
        $("rq-chat").hidden = !data.open.length;
        $("rq-list").querySelectorAll("[data-done]").forEach((b) => b.addEventListener("click", async () => {
            b.disabled = true;
            try { await api(`/api/requests/${b.dataset.done}/done`, { method: "POST" }); b.closest(".request-item").remove(); toast("Done", "Ticked off, and its reminders are stopped."); }
            catch (e) { b.disabled = false; toast("Couldn't mark it done", e.message, "error"); }
        }));
    }

    async function loadBooking() {
        try { drawRequests(await api("/api/requests")); }
        catch (e) { $("rq-status").textContent = `Couldn't load: ${e.message}`; }
        try { drawBooking(await api("/api/booking")); }
        catch (e) { $("bk-status").textContent = `Couldn't load: ${e.message}`; }
    }

    async function saveRequests() {
        if (!state.requests) return;
        const slug = $("bk-slug").value.trim().toLowerCase();
        drawRequests(await api("/api/requests", {
            method: "POST",
            body: {
                enabled: $("rq-enabled").checked, email_alias: $("rq-email").checked, receipts: $("rq-receipts").checked,
                intro: $("rq-intro").value, ...(slug && slug !== state.requests.slug ? { slug } : {}),
            },
        }));
    }

    async function saveBooking() {
        if (!state.booking) return true; // tab never opened: nothing changed
        const data = await api("/api/booking", {
            method: "POST",
            body: {
                enabled: $("bk-enabled").checked,
                ...($("bk-slug").value.trim() ? { slug: $("bk-slug").value.trim().toLowerCase() } : {}),
                days: [...document.querySelectorAll("#bk-days button.on")].map((x) => x.dataset.day),
                start: $("bk-start").value, end: $("bk-end").value,
                lengths: [...document.querySelectorAll("#bk-lengths input:checked")].map((x) => Number(x.value)),
                notice_hours: Number($("bk-notice").value || 0), days_ahead: Number($("bk-ahead").value || 14),
                buffer: Number($("bk-buffer").value || 0), auto: $("bk-auto").checked,
                title: $("bk-title").value, intro: $("bk-intro").value,
            },
        });
        drawBooking(data);
        return true;
    }

    async function loadMemory() {
        const box = $("memory-list");
        let data;
        try { data = await api("/api/memory"); } catch (e) { box.innerHTML = `<p class="set-hint">Couldn't load memory: ${escapeHtml(e.message)}</p>`; return; }
        if (!data.facts.length) {
            box.innerHTML = `<p class="set-hint">Nothing yet. Tell Zola about yourself, or say "remember that…".</p>`;
            $("memory-clear").hidden = true;
            return;
        }
        $("memory-clear").hidden = false;
        const groups = {};
        data.facts.forEach((f) => (groups[f.cat] = groups[f.cat] || []).push(f));
        box.innerHTML = Object.keys(data.labels).filter((c) => groups[c]).map((c) =>
            `<p class="memory-group">${escapeHtml(data.labels[c])}</p>` + groups[c].map((f) =>
                `<div class="memory-item"><span>${escapeHtml(f.text)}</span><button type="button" data-forget="${escapeHtml(f.id)}" aria-label="Forget: ${escapeHtml(f.text)}">Forget</button></div>`).join("")).join("");
        box.querySelectorAll("[data-forget]").forEach((b) => b.addEventListener("click", async () => {
            b.disabled = true;
            try { await api(`/api/memory/${b.dataset.forget}`, { method: "DELETE" }); b.closest(".memory-item").remove(); }
            catch (e) { toast("Couldn't forget that", e.message, "error"); b.disabled = false; }
        }));
    }

    async function loadClaudeSheet() {
        const state_ = $("claude-sheet-state");
        try {
            const d = await api("/api/claude-sheet");
            state_.innerHTML = d.sheet_id
                ? `Connected · ${d.received} update(s) so far · <button class="link-btn" id="claude-sheet-off">Disconnect</button>`
                : "Not connected.";
            $("claude-sheet-off")?.addEventListener("click", async () => {
                await api("/api/claude-sheet", { method: "DELETE" }).catch(() => {});
                loadClaudeSheet();
            });
        } catch { state_.textContent = ""; }
    }

    async function loadApps() {
        loadClaudeSheet();
        const box = $("app-list");
        let data;
        try { data = await api("/api/connections"); } catch (e) { box.innerHTML = `<p class="set-hint">Couldn't load apps: ${escapeHtml(e.message)}</p>`; return; }
        box.innerHTML = data.apps.map((a) => {
            let btn = "";
            if (a.app === "Google") btn = `<a class="${a.state === "fix" ? "btn-primary" : "btn-ghost"}" href="/login">${a.state === "fix" ? "Reconnect Google" : "Reconnect"}</a>`;
            else if (a.app === "Canva" && a.state === "connect") btn = `<a class="btn-primary" href="/connect/canva">Connect Canva</a>`;
            else if (a.app === "Canva" && a.state === "on") btn = `<button class="btn-ghost" data-disconnect="canva">Disconnect</button>`;
            const label = a.state === "on" ? "Connected" : a.state === "fix" ? "Needs reconnecting" : a.state === "connect" ? "Not connected" : "Not set up";
            return `<div class="app-row ${escapeHtml(a.state)}"><strong><span class="app-dot" aria-hidden="true"></span>${escapeHtml(a.app)}<span class="sr-only">: ${label}</span></strong>`
                + `<small>${escapeHtml(a.note)}</small>${btn}</div>`;
        }).join("");
        box.querySelectorAll("[data-disconnect]").forEach((b) => b.addEventListener("click", async () => {
            b.disabled = true;
            try { await api(`/api/connections/${b.dataset.disconnect}`, { method: "DELETE" }); toast("Disconnected", "Zola can no longer use your Canva account."); }
            catch (e) { toast("Couldn't disconnect", e.message, "error"); }
            loadApps();
        }));
    }

    async function openSettings(tab = "alerts") {
        toggleNotifPanel(false);
        closeSidebar();
        let data;
        try { data = await api("/api/settings"); } catch (e) { toast("Couldn't load settings", e.message, "error"); return; }
        const s = data.settings;
        document.querySelectorAll('input[name="email_alerts"]').forEach((r) => { r.checked = r.value === s.email_alerts; });
        $("alert-criteria").value = s.alert_criteria || "";
        $("voice-select").innerHTML = data.voices.map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.label)}</option>`).join("");
        $("voice-select").value = s.voice;
        if (!$("voice-select").value && data.voices.length) $("voice-select").value = data.voices[0].id;
        $("voice-rate").value = s.voice_rate || 0;
        showRate();
        const langs = data.listen_langs || {};
        $("listen-lang").innerHTML = `<option value="">Automatic (${escapeHtml(langs[listenLang()] || listenLang())})</option>`
            + Object.entries(langs).map(([k, v]) => `<option value="${escapeHtml(k)}">${escapeHtml(v)}</option>`).join("");
        $("listen-lang").value = s.listen_lang || "";
        $("voice-words").value = s.voice_words || "";
        $("turn-pause").value = s.turn_pause || "balanced";
        $("voice-interrupt").checked = s.voice_interrupt !== false;
        $("look-video").hidden = $("look-video").disabled = !state.me?.live_face;
        $("live-look").value = s.live_look === "video" && !state.me?.live_face ? "holo" : (s.live_look || "holo");
        $("face-id").value = s.face_id || "";
        $("learn-memory").checked = s.learn_memory !== false;
        showLookHint();
        $("phone").value = s.phone || "";
        $("call-urgent").checked = Boolean(s.call_urgent);
        $("whatsapp-alerts").checked = Boolean(s.whatsapp_alerts);
        $("quiet-start").value = s.quiet_start || "";
        $("nag-on").checked = s.nag_until_done !== false;
        $("call-ring-on").value = s.call_ring_on || "phone";
        $("alert-sound").value = s.alert_sound || "on";
        $("call-sound").value = s.call_sound || "phone";
        $("zola-ringtone-box").hidden = $("call-sound").value !== "zola";
        $("call-sound").onchange = () => { $("zola-ringtone-box").hidden = $("call-sound").value !== "zola"; };
        setupRingtoneSettings();
        renderAndroidBox();
        $("nag-minutes").value = String(s.nag_minutes || 60);
        $("nag-urgent").value = String(s.nag_urgent_minutes || 30);
        $("quiet-end").value = s.quiet_end || "";
        const caps = data.capabilities || {};
        const missing = [!caps.whatsapp && "WhatsApp"].filter(Boolean);
        const notes = [];
        if (!caps.calls) notes.push("No phone line (Twilio) is set up, so Zola calls you through the app for free: a ringing notification you tap to answer, then you talk in live voice.");
        if (missing.length) notes.push(`Not set up on the server yet: ${missing.join(" and ")}. Add the keys in Render's Environment settings (see the README), then redeploy.`);
        $("contact-unavailable").hidden = !notes.length;
        $("contact-unavailable").textContent = notes.join(" ");
        $("call-urgent").disabled = $("test-call").disabled = false;
        $("whatsapp-alerts").disabled = $("test-whatsapp").disabled = !caps.whatsapp;
        $("routine-form").hidden = true;
        state.booking = null;
        state.requests = null;
        $("bk-slug").value = "";
        $("settings-modal").hidden = false;
        showTab(typeof tab === "string" ? tab : "alerts");
        refreshPushStatus();
        $("settings-close").focus();
    }

    function showRate() {
        const v = Number($("voice-rate").value);
        $("voice-rate-val").textContent = v === 0 ? "· normal" : `· ${v > 0 ? "+" : ""}${v}%`;
    }

    function closeSettings() {
        $("settings-modal").hidden = true;
        stopSpeaking();
    }

    async function saveSettings(silent = false) {
        const btn = $("settings-save");
        btn.disabled = true;
        try {
            const data = await api("/api/settings", {
                method: "POST",
                body: {
                    email_alerts: document.querySelector('input[name="email_alerts"]:checked')?.value,
                    alert_criteria: $("alert-criteria").value,
                    voice: $("voice-select").value,
                    voice_rate: Number($("voice-rate").value),
                    listen_lang: $("listen-lang").value,
                    voice_words: $("voice-words").value,
                    turn_pause: $("turn-pause").value,
                    voice_interrupt: $("voice-interrupt").checked,
                    nag_until_done: $("nag-on").checked,
                    call_ring_on: $("call-ring-on").value,
                    alert_sound: $("alert-sound").value,
                    call_sound: $("call-sound").value,
                    nag_minutes: Number($("nag-minutes").value),
                    nag_urgent_minutes: Number($("nag-urgent").value),
                    live_look: $("live-look").value,
                    learn_memory: $("learn-memory").checked,
                    ...(state.me?.live_face ? { face_id: $("face-id").value.trim() } : {}),
                    phone: $("phone").value.trim(),
                    call_urgent: $("call-urgent").checked,
                    whatsapp_alerts: $("whatsapp-alerts").checked,
                    quiet_start: $("quiet-start").value,
                    quiet_end: $("quiet-end").value,
                },
            });
            state.me.settings = data.settings;
            try { await saveRequests(); await saveBooking(); }
            catch (e) { showTab("booking"); toast("Couldn't save the booking page", e.message, "error"); return false; }
            if (recognition && recognition.lang !== listenLang()) { stopListening(); recognition = null; } // use the new accent next time
            if (dg.active) endVoiceSession();
            if (window.ZolaFace && ZolaFace.ready() && !faceWanted()) closeFace();
            $("phone").value = data.settings.phone || "";
            if (silent !== true) { closeSettings(); toast("Saved", "Your settings are updated."); }
            return true;
        } catch (e) {
            toast("Couldn't save", e.message, "error");
            return false;
        } finally {
            btn.disabled = false;
        }
    }

    async function testContact(channel) {
        if (!(await saveSettings(true))) return;
        try {
            const r = await api("/api/contact/test", { method: "POST", body: { channel } });
            if (r.app_call) {
                if (ringsHere()) {
                    closeSettings();
                    const pushed = !/no phone could ring/i.test(r.message);
                    const phoneSound = (state.me?.settings?.call_sound || "phone") === "phone";
                    // "My phone's sound": the call notification rings with the sound picked in the phone's settings,
                    // so Zola only shows the call. If notifications are off here, Zola rings itself and says why.
                    ringInApp(r.app_call, { sound: !(phoneSound && pushed) });
                    if (phoneSound && !pushed) toast("Using Zola's ringtone", "Turn on notifications for Zola on this phone (Settings > Alerts) to ring with your phone's sound.", "error");
                    return;
                }
                const reached = !/no phone could ring/i.test(r.message);
                toast(reached ? "Ringing your phone" : "Your phone can't ring yet", reached ? "Calls only ring on your phone (change it below)." : r.message, reached ? "" : "error");
                return;
            }
            toast(channel === "call" ? "Calling you" : "Message sent", r.message);
        } catch (e) {
            toast(channel === "call" ? "Call didn't go through" : "WhatsApp didn't send", e.message, "error");
        }
    }

    // ---- routines
    const DAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
    let routineTemplates = [];

    async function loadRoutines() {
        let data;
        try { data = await api("/api/routines"); } catch (e) { toast("Couldn't load routines", e.message, "error"); return; }
        routineTemplates = data.templates || [];
        renderRoutines(data.routines || []);
    }

    function renderRoutines(items) {
        const list = $("routine-list");
        list.innerHTML = items.length ? items.map((r) => `
            <div class="routine${r.enabled ? "" : " paused"}" data-id="${escapeHtml(r.id)}">
                <strong>${escapeHtml(r.title)}</strong>
                <div class="routine-actions">
                    <button class="switch" role="switch" aria-checked="${r.enabled ? "true" : "false"}" data-r="toggle" aria-label="${r.enabled ? "Pause" : "Resume"} ${escapeHtml(r.title)}"></button>
                    <button class="icon-btn" data-r="run" title="Run now" aria-label="Run ${escapeHtml(r.title)} now"><svg class="ic"><use href="#i-play"/></svg></button>
                    <button class="icon-btn" data-r="open" title="Open its chat" aria-label="Open ${escapeHtml(r.title)} results"><svg class="ic"><use href="#i-sparkle"/></svg></button>
                    <button class="icon-btn" data-r="delete" title="Delete" aria-label="Delete ${escapeHtml(r.title)}"><svg class="ic"><use href="#i-trash"/></svg></button>
                </div>
                <small>${escapeHtml(r.schedule)}${r.enabled ? "" : " · paused"}</small>
                <p>${escapeHtml(r.instruction)}</p>
            </div>`).join("")
            : `<div class="chat-empty">No routines yet. Start from an idea below or make your own.</div>`;
        list.querySelectorAll("[data-r]").forEach((b) => b.addEventListener("click", () => routineAction(b.closest(".routine").dataset.id, b.dataset.r, items)));
        const titles = new Set(items.map((r) => r.title));
        $("routine-templates").innerHTML = routineTemplates.filter((t) => !titles.has(t.title))
            .map((t, i) => `<button class="template-btn" data-t="${i}">+ ${escapeHtml(t.title)}</button>`).join("");
        $("routine-templates").querySelectorAll("[data-t]").forEach((b) => b.addEventListener("click", () => {
            const t = routineTemplates.filter((x) => !titles.has(x.title))[Number(b.dataset.t)];
            openRoutineForm(t);
        }));
    }

    async function routineAction(id, action, items) {
        const r = items.find((x) => x.id === id);
        try {
            if (action === "toggle") {
                await api(`/api/routines/${id}`, { method: "POST", body: { enabled: !r.enabled } });
            } else if (action === "run") {
                await api(`/api/routines/${id}/run`, { method: "POST", body: {} });
                toast("Running", `“${r.title}” is running. You'll get a notification when it's done.`);
                return;
            } else if (action === "open") {
                closeSettings();
                upsertChat({ id: r.chat_id, title: `⏰ ${r.title}`, updated_at: Date.now() / 1000 });
                openChat(r.chat_id);
                return;
            } else if (action === "delete") {
                if (!confirm(`Delete the routine “${r.title}”?`)) return;
                await api(`/api/routines/${id}`, { method: "DELETE" });
            }
            loadRoutines();
        } catch (e) { toast("Couldn't update routine", e.message, "error"); }
    }

    function openRoutineForm(t) {
        $("routine-form").hidden = false;
        $("rt-title").value = t?.title || "";
        $("rt-instruction").value = t?.instruction || "";
        $("rt-time").value = t?.time || "07:00";
        const days = t?.days?.length ? t.days : DAY_KEYS;
        document.querySelectorAll("#rt-days button").forEach((b) => b.classList.toggle("on", days.includes(b.dataset.day)));
        $("rt-whatsapp").checked = false;
        $("rt-call").checked = false;
        $("rt-title").focus();
    }

    async function submitRoutine(e) {
        e.preventDefault();
        const days = [...document.querySelectorAll("#rt-days button.on")].map((b) => b.dataset.day);
        if (!days.length) { toast("Pick a day", "Choose at least one day for this routine.", "error"); return; }
        const deliver = ["app", ...($("rt-whatsapp").checked ? ["whatsapp"] : []), ...($("rt-call").checked ? ["call"] : [])];
        try {
            const data = await api("/api/routines", { method: "POST", body: {
                title: $("rt-title").value, instruction: $("rt-instruction").value, time: $("rt-time").value, days, deliver,
            } });
            $("routine-form").hidden = true;
            renderRoutines(data.routines || []);
            toast("Routine created", "Zola will take it from here.");
        } catch (err) { toast("Couldn't create routine", err.message, "error"); }
    }

    function previewVoice() {
        const name = state.me?.first_name || "there";
        speak(`Hi ${name}, it's Zola. This is how I'll sound when I read your messages and alerts to you.`, null,
            { voice: $("voice-select").value, rate: Number($("voice-rate").value) });
    }

    // ------------------------------------------------------------ push notifications
    const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
    const isIOS = () => /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const isStandalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

    async function swRegistration() {
        return (await navigator.serviceWorker.getRegistration("/")) || navigator.serviceWorker.register("/sw.js", { scope: "/" });
    }

    function b64ToBytes(b64) {
        const pad = "=".repeat((4 - (b64.length % 4)) % 4);
        const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
        return Uint8Array.from(raw, (c) => c.charCodeAt(0));
    }

    async function refreshPushStatus() {
        const status = $("push-status"), toggle = $("push-toggle"), test = $("push-test");
        $("push-ios-hint").hidden = !(isIOS() && !isStandalone());
        toggle.hidden = test.hidden = true;
        if (!pushSupported()) {
            status.textContent = isIOS()
                ? "To get alerts on iPhone, add Zola to your Home Screen first."
                : "This browser can't receive push notifications.";
            return;
        }
        if (Notification.permission === "denied") {
            status.textContent = "Notifications are blocked for this site. Allow them in your browser's site settings, then come back here.";
            return;
        }
        let sub = null;
        try { sub = await (await swRegistration()).pushManager.getSubscription(); } catch { /* ignore */ }
        state.pushOn = Boolean(sub) && Notification.permission === "granted";
        status.innerHTML = state.pushOn
            ? '<span class="status-on">On.</span> This device gets alerts even when Zola is closed.'
            : "Off. Turn on to get alerts on this device even when Zola is closed.";
        toggle.hidden = false;
        toggle.textContent = state.pushOn ? "Turn off" : "Turn on";
        toggle.className = state.pushOn ? "btn-ghost" : "btn-primary";
        test.hidden = !state.pushOn;
    }

    async function togglePush() {
        const btn = $("push-toggle");
        btn.disabled = true;
        try {
            const reg = await swRegistration();
            if (state.pushOn) {
                const sub = await reg.pushManager.getSubscription();
                if (sub) {
                    await api("/api/push/unsubscribe", { method: "POST", body: { endpoint: sub.endpoint } });
                    await sub.unsubscribe();
                }
            } else {
                if ((await Notification.requestPermission()) !== "granted") throw new Error("Notifications weren't allowed.");
                const { public_key } = await api("/api/push/key");
                const sub = (await reg.pushManager.getSubscription())
                    || (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(public_key) }));
                await api("/api/push/subscribe", { method: "POST", body: { subscription: sub.toJSON(), device: isMobileDevice() ? "mobile" : "desktop" } });
                toast("Notifications on", "You'll get alerts on this device even when Zola is closed.");
            }
        } catch (e) {
            toast("Couldn't change notifications", e.message, "error");
        } finally {
            btn.disabled = false;
            refreshPushStatus();
        }
    }

    // Tell the server whether this device is a phone, so calls can ring only on phones.
    async function labelPushDevice() {
        try {
            if (!pushSupported() || Notification.permission !== "granted") return;
            const sub = await (await swRegistration()).pushManager.getSubscription();
            if (sub) await api("/api/push/subscribe", { method: "POST", body: { subscription: sub.toJSON(), device: isMobileDevice() ? "mobile" : "desktop" } });
        } catch { /* not important */ }
    }

    function maybeShowPushNudge() {
        let dismissed = false;
        try { dismissed = localStorage.getItem("zola_push_nudge") === "no"; } catch { /* storage blocked */ }
        const iosNeedsInstall = isIOS() && !isStandalone();
        const canAsk = pushSupported() && Notification.permission === "default";
        if (dismissed || !(canAsk || iosNeedsInstall)) return;
        if (iosNeedsInstall && !canAsk) {
            $("push-nudge-sub").textContent = "On iPhone, add Zola to your Home Screen first.";
            $("push-nudge-on").textContent = "Show me how";
        }
        $("push-nudge").hidden = false;
    }

    function dismissPushNudge() {
        $("push-nudge").hidden = true;
        try { localStorage.setItem("zola_push_nudge", "no"); } catch { /* storage blocked */ }
    }

    async function testPush() {
        try {
            const r = await api("/api/push/test", { method: "POST", body: {} });
            if (!r.delivered) toast("Not delivered", "The push service didn't accept the test. Try turning notifications off and on again.", "error");
        } catch (e) {
            toast("Test failed", e.message, "error");
        }
    }

    // ------------------------------------------------------------ notifications
    async function pollNotifications() {
        if (!state.me) return;
        let data;
        try { data = await api("/api/notifications"); } catch { return; }
        state.notifs = data.notifications || [];
        const badge = $("notif-badge");
        badge.hidden = !state.notifs.length;
        badge.textContent = state.notifs.length > 9 ? "9+" : String(state.notifs.length);
        const firstLoad = state.shownNotifIds.size === 0 && !pollNotifications.ran;
        pollNotifications.ran = true;
        let fresh = false;
        for (const n of state.notifs) {
            if (state.shownNotifIds.has(n.id)) continue;
            state.shownNotifIds.add(n.id);
            fresh = true;
            if (firstLoad && Date.now() / 1000 - n.created_at > 120) continue; // don't replay old ones as toasts
            toast(n.title, n.body, "info", () => replyToAlert(n));
        }
        if (!$("notif-panel").hidden) renderNotifPanel();
        if (fresh && !firstLoad) refreshOpenChat();
    }

    // Every alert can be answered: tapping one opens the chat with the alert quoted above the message box.
    function renderNotifPanel() {
        const list = $("notif-list");
        if (!state.notifs.length) { list.innerHTML = `<div class="notif-empty">You're all caught up.</div>`; return; }
        list.innerHTML = state.notifs.slice().reverse().map((n) => {
            const old = n.link && /^\/\?chat=c[a-f0-9]+$/.test(n.link) && !isMain(n.link.slice(7));
            return `<button class="notif-item" data-note="${escapeHtml(n.id)}"><strong>${escapeHtml(n.title)}</strong>${escapeHtml(n.body)}<small>${relTime(n.created_at)}</small><span class="reply-hint">${icon(old ? "chevron" : "reply")}${old ? "Open the chat" : "Reply"}</span></button>`;
        }).join("");
    }

    async function markRead(ids) {
        state.notifs = state.notifs.filter((n) => !ids.includes(n.id));
        const badge = $("notif-badge");
        badge.hidden = !state.notifs.length;
        badge.textContent = state.notifs.length > 9 ? "9+" : String(state.notifs.length);
        try { await api("/api/notifications/read", { method: "POST", body: { ids } }); } catch { /* not important */ }
    }

    function toggleNotifPanel(force) {
        const panel = $("notif-panel");
        const open = force ?? panel.hidden;
        panel.hidden = !open;
        $("notif-btn").setAttribute("aria-expanded", String(open));
        if (open) renderNotifPanel();
    }

    async function markAllRead() {
        try { await api("/api/notifications/read", { method: "POST", body: { ids: [] } }); } catch { return; }
        state.notifs = [];
        $("notif-badge").hidden = true;
        renderNotifPanel();
    }

    // ------------------------------------------------------------ wire up
    function wire() {
        $("new-chat-btn").addEventListener("click", newChat);
        $("main-chat-btn").addEventListener("click", () => { if (state.busy && isMain(state.chatId)) { closeSidebar(); return; } openMain(); });
        $("reply-remove").addEventListener("click", clearReply);
        $("notif-list").addEventListener("click", (e) => {
            const item = e.target.closest("[data-note]");
            const n = item && state.notifs.find((x) => x.id === item.dataset.note);
            if (n) replyToAlert(n);
        });
        document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && state.me) refreshOpenChat(); });
        $("open-sidebar").addEventListener("click", openSidebar);
        $("close-sidebar").addEventListener("click", closeSidebar);
        $("backdrop").addEventListener("click", closeSidebar);
        $("chat-list").addEventListener("click", (e) => {
            const del = e.target.closest("[data-del]");
            if (del) { deleteChat(del.dataset.del); return; }
            const open = e.target.closest("[data-open]");
            if (open) openChat(open.dataset.open);
        });

        document.querySelectorAll(".card[data-prompt]").forEach((card) => card.addEventListener("click", () => {
            if (card.dataset.mode === "send") { send(card.dataset.prompt); return; }
            const input = $("message-input");
            input.value = card.dataset.prompt;
            autosize();
            input.focus();
            input.setSelectionRange(input.value.length, input.value.length);
        }));

        const input = $("message-input");
        input.addEventListener("input", autosize);
        input.addEventListener("keydown", (e) => {
            if (e.key === "Enter" && !e.shiftKey && !isTouch && !e.isComposing) { e.preventDefault(); send(); }
        });
        input.addEventListener("paste", (e) => {
            const file = [...(e.clipboardData?.files || [])][0];
            if (file) { e.preventDefault(); setAttachment(file); }
        });

        $("send-btn").addEventListener("click", () => (state.busy ? cancelWaiting() : send()));
        $("attach-btn").addEventListener("click", () => $("file-input").click());
        $("file-input").addEventListener("change", (e) => setAttachment(e.target.files[0]));
        $("attachment-remove").addEventListener("click", clearAttachment);
        $("camera-btn").addEventListener("click", openCamera);
        $("capture-btn").addEventListener("click", capturePhoto);
        $("camera-cancel").addEventListener("click", closeCamera);
        $("mic-btn").addEventListener("click", () => (keepListening ? stopListening() : startListening()));
        $("live-toggle").addEventListener("click", toggleLive);
        $("theme-btn").addEventListener("click", () => {
            const next = window.ZolaTheme ? window.ZolaTheme.cycle() : "system";
            toast("Theme", THEME_LABELS[next] + ".");
        });
        document.addEventListener("zola-theme", showThemeButton);
        showThemeButton();
        $("hud-end").addEventListener("click", () => { if (state.live) toggleLive(); });
        $("claude-sheet-save").addEventListener("click", async () => {
            const btn = $("claude-sheet-save");
            btn.disabled = true;
            try {
                const r = await api("/api/claude-sheet", { method: "POST", body: { link: $("claude-sheet").value } });
                toast("Claude updates connected", r.message);
                $("claude-sheet").value = "";
            } catch (e) { toast("Couldn't connect the sheet", e.message, "error"); }
            btn.disabled = false;
            loadClaudeSheet();
        });
        setupSpeakerButton();
        $("hud-mute").addEventListener("click", hudMute);
        $("hud-core").addEventListener("click", hudCoreTap);

        $("notif-btn").addEventListener("click", (e) => { e.stopPropagation(); toggleNotifPanel(); });
        $("notif-clear").addEventListener("click", markAllRead);
        $("notif-settings").addEventListener("click", () => openSettings("alerts"));
        $("settings-btn").addEventListener("click", () => openSettings("alerts"));
        $("settings-close").addEventListener("click", closeSettings);
        $("settings-cancel").addEventListener("click", closeSettings);
        $("settings-save").addEventListener("click", () => saveSettings());
        $("live-look").addEventListener("change", showLookHint);
        $("memory-clear").addEventListener("click", async () => {
            if (!confirm("Forget everything Zola has learned about you? This can't be undone.")) return;
            try { await api("/api/memory", { method: "DELETE" }); loadMemory(); toast("Memory cleared", "Zola starts fresh."); }
            catch (e) { toast("Couldn't clear memory", e.message, "error"); }
        });
        document.querySelectorAll(".tab").forEach((t) => t.addEventListener("click", () => showTab(t.dataset.tab)));
        document.querySelectorAll("#bk-days button").forEach((b) => b.addEventListener("click", () => b.classList.toggle("on")));
        $("bk-enabled").addEventListener("change", () => {
            $("bk-status").textContent = $("bk-enabled").checked ? "Turns on when you save" : "Turns off when you save";
        });
        document.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
            const field = $(b.dataset.copy);
            try { await navigator.clipboard.writeText(field.value); toast("Copied", "Share it on WhatsApp, in your bio or in your email signature."); }
            catch { field.select(); }
        }));
        $("rq-enabled").addEventListener("change", () => {
            $("rq-status").textContent = $("rq-enabled").checked ? "Turns on when you save" : "Turns off when you save";
        });
        $("rq-email").addEventListener("change", () => { $("rq-alias-row").hidden = !$("rq-email").checked; });
        $("rq-chat").addEventListener("click", () => { closeSettings(); loadChats(); openChat(state.requests.chat_id); });
        $("bk-requests").addEventListener("click", () => { closeSettings(); loadChats(); openMain(); });
        $("routine-new").addEventListener("click", () => openRoutineForm(null));
        $("rt-cancel").addEventListener("click", () => { $("routine-form").hidden = true; });
        $("routine-form").addEventListener("submit", submitRoutine);
        $("rt-days").addEventListener("click", (e) => { const b = e.target.closest("button[data-day]"); if (b) b.classList.toggle("on"); });
        $("test-call").addEventListener("click", () => testContact("call"));
        $("test-whatsapp").addEventListener("click", () => testContact("whatsapp"));
        $("settings-modal").addEventListener("click", (e) => { if (e.target.id === "settings-modal") closeSettings(); });
        $("voice-rate").addEventListener("input", showRate);
        $("voice-preview").addEventListener("click", previewVoice);
        $("push-toggle").addEventListener("click", togglePush);
        $("push-test").addEventListener("click", testPush);
        $("push-nudge-x").addEventListener("click", dismissPushNudge);
        $("push-nudge-on").addEventListener("click", async () => {
            if (isIOS() && !isStandalone() && !pushSupported()) { openSettings(); return; }
            await togglePush();
            if (state.pushOn || Notification.permission !== "default") $("push-nudge").hidden = true;
        });
        document.addEventListener("pointerdown", unlockAudio, { once: true });
        document.addEventListener("keydown", unlockAudio, { once: true });
        document.addEventListener("click", (e) => {
            if (!$("notif-panel").hidden && !e.target.closest(".notif-wrap")) toggleNotifPanel(false);
        });
        document.addEventListener("keydown", (e) => {
            if (e.key === "Escape" && state.live) { toggleLive(); return; }
            if (e.key === "Escape") { toggleNotifPanel(false); closeSidebar(); if (!$("camera-modal").hidden) closeCamera(); if (!$("settings-modal").hidden) closeSettings(); }
        });
        document.addEventListener("visibilitychange", () => { if (!document.hidden) pollNotifications(); });

        // Drag & drop a file anywhere on the chat
        const main = $("chat-main");
        let dragDepth = 0;
        main.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types?.includes("Files")) { dragDepth++; $("drop-overlay").hidden = false; } });
        main.addEventListener("dragleave", () => { dragDepth = Math.max(0, dragDepth - 1); if (!dragDepth) $("drop-overlay").hidden = true; });
        main.addEventListener("dragover", (e) => e.preventDefault());
        main.addEventListener("drop", (e) => {
            e.preventDefault(); dragDepth = 0; $("drop-overlay").hidden = true;
            const file = e.dataTransfer?.files?.[0];
            if (file) setAttachment(file);
        });

        if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = () => speechSynthesis.getVoices();
    }

    wire();
    boot();
})();
