/* Zola landing page */
(() => {
    "use strict";
    const $ = (s) => document.querySelector(s);
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const APP_URL = (document.body.dataset.appUrl || "").replace(/\/$/, "");

    // ---------------------------------------------------------------- links + wake the app
    document.querySelectorAll(".js-app-link").forEach((a) => { if (APP_URL) a.href = APP_URL; });
    // A free Render server sleeps when idle. Nudge it now so it's awake by the time someone signs up.
    if (APP_URL) fetch(`${APP_URL}/healthz`, { mode: "no-cors", cache: "no-store" }).catch(() => {});

    const nav = $("#nav");
    const onScroll = () => nav.classList.toggle("scrolled", window.scrollY > 10);
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();

    // ---------------------------------------------------------------- the holographic core
    const CYAN = [0, 198, 255], AMBER = [255, 184, 64];

    function makeCore(canvas, opts = {}) {
        const ctx = canvas.getContext("2d");
        const s = { color: [...CYAN], target: [...CYAN], level: 0, spin: 0, speed: 1, last: 0, running: false, raf: 0, levelFn: null };
        const rgba = (a) => `rgba(${s.color[0] | 0},${s.color[1] | 0},${s.color[2] | 0},${a})`;

        function arc(cx, cy, r, a0, a1, width, alpha, glow = 0) {
            ctx.beginPath();
            ctx.arc(cx, cy, r, a0, a1);
            ctx.lineWidth = width;
            ctx.strokeStyle = rgba(alpha);
            ctx.shadowBlur = glow;
            ctx.shadowColor = rgba(0.9);
            ctx.stroke();
            ctx.shadowBlur = 0;
        }

        function draw(ts) {
            if (!s.running) return;
            s.raf = requestAnimationFrame(draw);
            const dt = Math.min(0.05, (ts - (s.last || ts)) / 1000);
            s.last = ts;
            const t = ts / 1000;
            const dpr = Math.min(2, window.devicePixelRatio || 1);
            const w = canvas.clientWidth, h = canvas.clientHeight;
            if (!w || !h) return;
            if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
            ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
            ctx.clearRect(0, 0, w, h);
            for (let i = 0; i < 3; i++) s.color[i] += (s.target[i] - s.color[i]) * Math.min(1, dt * 3);
            const want = s.levelFn ? s.levelFn(t) : 0.08 + 0.05 * Math.sin(t * 1.4);
            s.level += (want - s.level) * Math.min(1, dt * 8);
            s.spin += dt * (reduceMotion ? 0.12 : s.speed);

            const cx = w / 2, cy = h * (opts.cy || 0.46);
            const R = Math.min(w, h) * (opts.r || 0.17);
            const boot = opts.bootAt ? Math.min(1, Math.max(0, (t - opts.bootAt) / 1.4)) : 1; // rings draw in on load
            const sweep = (a0, len) => [a0, a0 + len * boot];

            // fine outer ticks
            ctx.save();
            ctx.translate(cx, cy);
            ctx.rotate(s.spin * 0.05);
            const ticks = Math.floor(180 * boot);
            for (let i = 0; i < ticks; i++) {
                const a = (i / 180) * Math.PI * 2, major = i % 15 === 0;
                const r0 = R * 2.3, r1 = r0 + (major ? R * 0.09 : R * 0.035);
                ctx.beginPath();
                ctx.moveTo(Math.cos(a) * r0, Math.sin(a) * r0);
                ctx.lineTo(Math.cos(a) * r1, Math.sin(a) * r1);
                ctx.lineWidth = major ? 1.5 : 1;
                ctx.strokeStyle = rgba(major ? 0.45 : 0.16);
                ctx.stroke();
            }
            ctx.restore();

            [[0, 0.9], [1.25, 1.1], [2.8, 0.45], [3.7, 1.85]].forEach(([a, l]) => {
                const [b0, b1] = sweep(a + s.spin * 0.22, l);
                arc(cx, cy, R * 1.95, b0, b1, 1.6, 0.5);
            });
            ctx.save();
            ctx.setLineDash([2, 8]);
            arc(cx, cy, R * 1.7, -s.spin * 0.35, -s.spin * 0.35 + Math.PI * 2 * boot, 1.4, 0.32);
            ctx.restore();
            arc(cx, cy, R * 1.48, s.spin * 0.7, s.spin * 0.7 + 0.75 * boot, 5, 0.85, 16);
            arc(cx, cy, R * 1.48, s.spin * 0.7 + Math.PI, s.spin * 0.7 + Math.PI + 0.75 * boot, 5, 0.85, 16);

            // radial bars
            const N = 72;
            for (let i = 0; i < N * boot; i++) {
                const a = (i / N) * Math.PI * 2 - Math.PI / 2;
                const v = 0.05 + 0.03 * Math.sin(t * 2 + i * 0.6) + s.level * (0.55 + 0.45 * Math.sin(i * 1.7 + t * 7));
                const r0 = R * 1.12, r1 = r0 + R * Math.min(0.5, Math.max(0.03, v * 0.6));
                ctx.beginPath();
                ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
                ctx.lineTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
                ctx.lineWidth = 2;
                ctx.strokeStyle = rgba(0.3 + Math.min(0.6, v));
                ctx.stroke();
            }
            for (let k = 0; k < 3; k++) {
                const a = s.spin * (0.9 + k * 0.35) + (k * Math.PI * 2) / 3;
                ctx.beginPath();
                ctx.arc(cx + Math.cos(a) * R * 1.3, cy + Math.sin(a) * R * 1.3, 2.4, 0, Math.PI * 2);
                ctx.fillStyle = rgba(0.9 * boot);
                ctx.fill();
            }
            arc(cx, cy, R, 0, Math.PI * 2 * boot, 1.4, 0.9, 18);
            for (let k = 0; k < 6; k++) {
                const a = -s.spin * 0.8 + (k * Math.PI) / 3;
                arc(cx, cy, R * 0.56, a, a + 0.6 * boot, 3, 0.7);
            }
            const coreR = R * 0.8 * (0.6 + 0.4 * boot) * (1 + s.level * 0.3);
            const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
            g.addColorStop(0, `rgba(255,255,255,${(0.7 + s.level * 0.3) * boot})`);
            g.addColorStop(0.2, rgba(0.7 * boot));
            g.addColorStop(0.6, rgba((0.16 + s.level * 0.25) * boot));
            g.addColorStop(1, rgba(0));
            ctx.beginPath();
            ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
            ctx.fillStyle = g;
            ctx.fill();
        }

        const api = {
            start() { if (!s.running) { s.running = true; s.last = 0; s.raf = requestAnimationFrame(draw); } },
            stop() { s.running = false; cancelAnimationFrame(s.raf); },
            tint(rgb) { s.target = [...rgb]; },
            speed(v) { s.speed = v; },
            level(fn) { s.levelFn = fn; },
        };
        // only animate while visible
        new IntersectionObserver(([e]) => (e.isIntersecting ? api.start() : api.stop()), { threshold: 0.05 }).observe(canvas);
        return api;
    }

    // ---------------------------------------------------------------- hero: the one orchestrated moment
    const heroCore = makeCore($("#core"), { cy: 0.4, r: 0.15, bootAt: reduceMotion ? 0 : performance.now() / 1000 + 0.3 });
    const feed = [...document.querySelectorAll(".feed > [data-step]")];
    const reveal = (el) => el.classList.add("in");
    if (reduceMotion) {
        feed.forEach(reveal);
    } else {
        setTimeout(() => reveal(feed[0]), 1500);
        setTimeout(() => reveal(feed[1]), 2300);
        setTimeout(() => {
            reveal(feed[2]);
            heroCore.tint(AMBER);                        // something needs you
            heroCore.level(() => 0.45);
            setTimeout(() => { heroCore.tint(CYAN); heroCore.level(null); }, 2600);
        }, 3300);
    }

    // ---------------------------------------------------------------- timeline spine follows the day
    const timeline = $("#timeline");
    const callMock = $(".mock-call");
    let ticking = false;
    function updateSpine() {
        ticking = false;
        const r = timeline.getBoundingClientRect();
        const vh = window.innerHeight;
        const p = Math.min(1, Math.max(0, (vh * 0.6 - r.top) / r.height));
        timeline.style.setProperty("--progress", p.toFixed(3));
    }
    window.addEventListener("scroll", () => { if (!ticking) { ticking = true; requestAnimationFrame(updateSpine); } }, { passive: true });
    updateSpine();
    if (callMock && !reduceMotion) {
        new IntersectionObserver(([e]) => callMock.classList.toggle("live", e.isIntersecting), { threshold: 0.4 }).observe(callMock);
    }

    // ---------------------------------------------------------------- voice demo (plays when asked)
    // Zola's real voices come from the app (/demo-voice/N.mp3). If the app is
    // asleep or unreachable, the browser's own voice reads the lines instead.
    const hud = $("#hud");
    const hudCore = makeCore($("#hud-canvas"), { cy: 0.38, r: 0.12 });
    const stateEl = $("#hud-state"), youEl = $("#hud-you"), zolaEl = $("#hud-zola"), playBtn = $("#hud-play");
    const playLabel = playBtn.querySelector("span");
    const SCRIPT = [
        { state: "listening", label: "Listening", you: "What does my afternoon look like?", clip: 0, male: true, ms: 2600 },
        { state: "thinking", label: "Processing", ms: 1300 },
        { state: "speaking", label: "Speaking", zola: "You have a design review at 3, and a call with Ada at 4:30. Two emails need a reply before then.", clip: 1, ms: 5200 },
        { state: "listening", label: "Listening", you: "Remind me about the review at 2:45.", clip: 2, male: true, ms: 2400 },
        { state: "thinking", label: "Processing", ms: 1000 },
        { state: "speaking", label: "Speaking", zola: "Done. I'll remind you at 2:45.", clip: 3, ms: 2800 },
    ];
    const wait = (ms) => new Promise((r) => setTimeout(r, ms));

    let actx = null;
    const buffers = {};
    let loading = null;
    function audioCtx() {
        if (!actx) {
            const AC = window.AudioContext || window.webkitAudioContext;
            if (AC) actx = new AC();
        }
        return actx;
    }
    function loadClips() {
        if (loading) return loading;
        const c = audioCtx();
        if (!c || !APP_URL) return (loading = Promise.resolve());
        loading = Promise.all(SCRIPT.filter((s) => s.clip !== undefined).map((s) =>
            fetch(`${APP_URL}/demo-voice/${s.clip}.mp3`)
                .then((r) => (r.ok ? r.arrayBuffer() : null))
                .then((ab) => ab && new Promise((res, rej) => c.decodeAudioData(ab, res, rej)))
                .then((buf) => { if (buf) buffers[s.clip] = buf; })
                .catch(() => {})
        ));
        return loading;
    }
    // Start fetching the voices a little before the demo scrolls into view.
    new IntersectionObserver(([e], obs) => { if (e.isIntersecting) { loadClips(); obs.disconnect(); } }, { rootMargin: "800px" }).observe(hud);

    let current = null; // what's playing now, so Stop can cut it off
    function playClip(n) {
        const buf = buffers[n];
        if (!buf || !actx) return null;
        return new Promise((resolve) => {
            const src = actx.createBufferSource();
            const an = actx.createAnalyser();
            an.fftSize = 512;
            src.buffer = buf;
            src.connect(an);
            an.connect(actx.destination);
            const data = new Uint8Array(an.fftSize);
            hudCore.level(() => {
                an.getByteTimeDomainData(data);
                let sum = 0;
                for (let i = 0; i < data.length; i++) { const v = (data[i] - 128) / 128; sum += v * v; }
                return Math.min(1, 0.12 + Math.sqrt(sum / data.length) * 3.2);
            });
            current = { stop: () => { try { src.stop(); } catch (_) { /* already stopped */ } } };
            src.onended = () => { current = null; resolve(true); };
            src.start();
        });
    }
    function browserVoice(male) {
        const list = window.speechSynthesis ? speechSynthesis.getVoices() : [];
        const en = list.filter((v) => /^en[-_]/i.test(v.lang));
        const pick = (re) => en.find((v) => re.test(v.lang) && (male ? /male|man|guy|daniel|david|thomas/i.test(v.name) : !/male|man|guy|daniel|david|thomas/i.test(v.name)));
        return pick(/NG/i) || pick(/GB/i) || pick(/US/i) || en[0] || null;
    }
    function speakBrowser(text, male) {
        if (!("speechSynthesis" in window)) return null;
        return new Promise((resolve) => {
            const u = new SpeechSynthesisUtterance(text);
            const v = browserVoice(male);
            if (v) u.voice = v;
            u.rate = 1.02;
            let done = false;
            const finish = () => { if (!done) { done = true; current = null; resolve(true); } };
            u.onend = u.onerror = finish;
            current = { stop: () => { speechSynthesis.cancel(); finish(); } };
            hudCore.level((t) => 0.35 + 0.3 * Math.abs(Math.sin(t * 7) * Math.sin(t * 2.3)));
            speechSynthesis.speak(u);
            setTimeout(finish, 14000);
        });
    }
    function speakStep(step) {
        const text = step.you || step.zola;
        return playClip(step.clip) || speakBrowser(text, step.male) || wait(step.ms);
    }

    function setHud(step) {
        hud.dataset.state = step.state;
        stateEl.textContent = step.label;
        if (step.you !== undefined) youEl.textContent = step.you ? `“${step.you}”` : "";
        if (step.state === "listening") zolaEl.textContent = "";
        if (step.zola !== undefined) typeOut(step.zola, step.clip !== undefined && buffers[step.clip] ? buffers[step.clip].duration * 1000 : step.ms);
        hudCore.tint(step.state === "thinking" ? AMBER : CYAN);
        hudCore.speed(step.state === "thinking" ? 3 : step.state === "speaking" ? 1.5 : 1);
        hudCore.level(step.state === "listening" ? (t) => 0.15 + 0.15 * Math.abs(Math.sin(t * 5)) : null);
    }
    function typeOut(text, duration) {
        clearInterval(typeOut.timer);
        if (reduceMotion || !text) { zolaEl.textContent = text; return; }
        let i = 0;
        zolaEl.textContent = "";
        const every = Math.max(16, Math.min(70, (duration * 0.9) / text.length));
        typeOut.timer = setInterval(() => { zolaEl.textContent = text.slice(0, ++i); if (i >= text.length) clearInterval(typeOut.timer); }, every);
    }

    let run = 0; // bumps on every start/stop so an old run quits quietly
    function stopDemo() {
        run++;
        if (current) current.stop();
        if (window.speechSynthesis) speechSynthesis.cancel();
        clearInterval(typeOut.timer);
        setHud({ state: "standby", label: "Standby" });
        playBtn.classList.remove("playing");
        playLabel.textContent = "Play it again";
    }
    async function playDemo() {
        const me = ++run;
        // Both of these must be unlocked inside the tap, or iPhones stay silent.
        const c = audioCtx();
        if (c && c.state === "suspended") c.resume().catch(() => {});
        if (window.speechSynthesis) speechSynthesis.cancel();
        playBtn.classList.add("playing");
        playLabel.textContent = "Loading voice…";
        await Promise.race([loadClips(), wait(Object.keys(buffers).length ? 0 : 6000)]);
        if (me !== run) return;
        playLabel.textContent = "Stop";
        for (const step of SCRIPT) {
            if (me !== run) return;
            setHud(step);
            if (step.state === "thinking") await wait(step.ms);
            else {
                if (step.state === "listening") await wait(350);
                await speakStep(step);
                await wait(step.state === "listening" ? 250 : 500);
            }
        }
        if (me === run) stopDemo();
    }
    playBtn.addEventListener("click", () => (playBtn.classList.contains("playing") ? stopDemo() : playDemo()));

    // ---------------------------------------------------------------- early-access form
    const form = $("#join-form"), emailInput = $("#join-email"), nameInput = $("#join-name");
    const status = $("#join-status"), submit = $("#join-submit");
    const say = (msg, kind) => { status.textContent = msg; status.className = `join-status ${kind || ""}`; };

    form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const email = emailInput.value.trim();
        if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
            emailInput.setAttribute("aria-invalid", "true");
            emailInput.focus();
            say("Enter an email address like you@example.com.", "err");
            return;
        }
        emailInput.removeAttribute("aria-invalid");
        submit.disabled = true;
        submit.textContent = "Joining…";
        say("");
        const slow = setTimeout(() => say("Still working. Zola's server is waking up, this can take up to a minute."), 6000);
        const ctrl = new AbortController();
        const timeout = setTimeout(() => ctrl.abort(), 75000);
        try {
            const res = await fetch(`${APP_URL}/api/waitlist`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ email, name: nameInput.value.trim(), source: "landing" }),
                signal: ctrl.signal,
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || data.status !== "success") throw new Error(data.message || "not accepted");
            form.reset();
            say(data.already ? "You're already on the list. We'll email you when your invite is ready." : "You're on the list. We'll email you when your invite is ready.", "ok");
        } catch (err) {
            say(err.name === "AbortError"
                ? "Zola's server didn't respond in time. Please try again in a minute."
                : err.message && err.message !== "not accepted" && err.message !== "Failed to fetch"
                    ? err.message
                    : "That didn't go through. Check your connection and try again.", "err");
        } finally {
            clearTimeout(slow);
            clearTimeout(timeout);
            submit.disabled = false;
            submit.textContent = "Join the list";
        }
    });
})();
