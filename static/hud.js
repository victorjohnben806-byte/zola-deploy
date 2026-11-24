/* Zola live-voice HUD: a full-screen holographic display that reacts to your voice and Zola's. */
(() => {
    "use strict";
    const $ = (id) => document.getElementById(id);
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const PALETTE = {
        standby: [0, 198, 255],
        listening: [0, 198, 255],
        thinking: [255, 184, 64],
        speaking: [120, 230, 255],
        muted: [110, 125, 150],
        error: [255, 90, 90],
    };
    const LABELS = {
        standby: "STANDBY", listening: "LISTENING", thinking: "PROCESSING",
        speaking: "SPEAKING", muted: "MIC MUTED", error: "SIGNAL LOST",
    };

    let canvas, ctx, raf = 0, running = false;
    let state = "standby", color = [...PALETTE.standby];
    let level = 0, pulse = 0, spin = 0, lastTs = 0, sessionStart = 0, lastClock = "";
    let audioCtx = null, speakAnalyser = null, micAnalyser = null, micStream = null;
    let timeBuf = null, freqBuf = null;
    let look = "holo"; // holo = holographic face, orb = glowing core, video = realistic face shown on top

    function ensureAudio(player) {
        try {
            audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
            if (audioCtx.state === "suspended") audioCtx.resume();
            if (player && !player.__zolaTapped) {
                const src = audioCtx.createMediaElementSource(player);
                speakAnalyser = audioCtx.createAnalyser();
                speakAnalyser.fftSize = 256;
                src.connect(speakAnalyser);
                speakAnalyser.connect(audioCtx.destination);
                player.__zolaTapped = true;
            }
        } catch (e) { /* visual only - never block audio */ }
    }

    async function startMic() {
        // Phones often can't share the mic between speech recognition and a level meter; animate instead.
        if (window.matchMedia("(pointer: coarse)").matches || !navigator.mediaDevices?.getUserMedia || !audioCtx) return;
        try {
            micStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
            if (!running) { stopMic(); return; }
            micAnalyser = audioCtx.createAnalyser();
            micAnalyser.fftSize = 256;
            audioCtx.createMediaStreamSource(micStream).connect(micAnalyser);
        } catch (e) { micAnalyser = null; }
    }

    function stopMic() {
        if (micStream) micStream.getTracks().forEach((t) => t.stop());
        micStream = null;
        micAnalyser = null;
    }

    function readLevel(analyser) {
        if (!analyser) return 0;
        timeBuf = timeBuf && timeBuf.length === analyser.fftSize ? timeBuf : new Uint8Array(analyser.fftSize);
        analyser.getByteTimeDomainData(timeBuf);
        let sum = 0;
        for (let i = 0; i < timeBuf.length; i++) { const v = (timeBuf[i] - 128) / 128; sum += v * v; }
        return Math.min(1, Math.sqrt(sum / timeBuf.length) * 4);
    }

    function readBands(analyser, count) {
        const out = new Array(count).fill(0);
        if (!analyser) return out;
        freqBuf = freqBuf && freqBuf.length === analyser.frequencyBinCount ? freqBuf : new Uint8Array(analyser.frequencyBinCount);
        analyser.getByteFrequencyData(freqBuf);
        const usable = Math.floor(freqBuf.length * 0.7);
        for (let i = 0; i < count; i++) {
            const half = i < count / 2 ? i : count - 1 - i;           // mirror so the ring is symmetric
            const idx = Math.floor((half / (count / 2)) ** 1.6 * usable);
            out[i] = freqBuf[idx] / 255;
        }
        return out;
    }

    const rgba = (a) => `rgba(${color[0] | 0},${color[1] | 0},${color[2] | 0},${a})`;

    function arc(cx, cy, r, a0, a1, width, alpha, glow = 0) {
        ctx.beginPath();
        ctx.arc(cx, cy, r, a0, a1);
        ctx.lineWidth = width;
        ctx.strokeStyle = rgba(alpha);
        ctx.shadowBlur = glow;
        ctx.shadowColor = rgba(0.8);
        ctx.stroke();
        ctx.shadowBlur = 0;
    }

    function frame(ts) {
        if (!running) return;
        raf = requestAnimationFrame(frame);
        const dt = Math.min(0.05, (ts - (lastTs || ts)) / 1000);
        lastTs = ts;
        const t = ts / 1000;

        // size
        const dpr = Math.min(2, window.devicePixelRatio || 1);
        const w = canvas.clientWidth, h = canvas.clientHeight;
        if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
            canvas.width = Math.round(w * dpr);
            canvas.height = Math.round(h * dpr);
        }
        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, w, h);

        // colour eases toward the current state's colour
        const target = PALETTE[state] || PALETTE.standby;
        for (let i = 0; i < 3; i++) color[i] += (target[i] - color[i]) * Math.min(1, dt * 4);

        // audio level
        let want = 0;
        if (state === "speaking") want = speakAnalyser ? readLevel(speakAnalyser) : 0.35 + 0.25 * Math.sin(t * 9) * Math.sin(t * 3.1);
        else if (state === "listening") want = micAnalyser ? readLevel(micAnalyser) : pulse;
        else if (state === "thinking") want = 0.18 + 0.08 * Math.sin(t * 5);
        pulse *= 0.92;
        level += (want - level) * Math.min(1, dt * 12);

        const speed = reduceMotion ? 0.15 : state === "thinking" ? 3.2 : state === "speaking" ? 1.5 : 1;
        spin += dt * speed;

        const cx = w / 2, cy = h * 0.4;
        // ring (outer ticks reach ~2.2R) must clear the caption block at the bottom
        const R = Math.max(60, Math.min(w * (w < 640 ? 0.2 : 0.15), h * 0.13));

        // outer tick ring
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(spin * 0.06);
        for (let i = 0; i < 180; i++) {
            const a = (i / 180) * Math.PI * 2, major = i % 15 === 0;
            const r0 = R * 2.08, r1 = r0 + (major ? 12 : 5);
            ctx.beginPath();
            ctx.moveTo(Math.cos(a) * r0, Math.sin(a) * r0);
            ctx.lineTo(Math.cos(a) * r1, Math.sin(a) * r1);
            ctx.lineWidth = major ? 1.6 : 1;
            ctx.strokeStyle = rgba(major ? 0.5 : 0.18);
            ctx.stroke();
        }
        ctx.restore();

        if (look !== "orb") {
            // the face (or the video above the canvas) takes the middle: keep only the outer rings
            const segs2 = [[0, 0.9], [1.25, 2.35], [2.8, 3.25], [3.7, 5.55]];
            segs2.forEach(([a, b]) => arc(cx, cy, R * 1.9, a + spin * 0.25, b + spin * 0.25, 2, 0.45));
            if (look === "holo" && window.ZolaHolo) {
                const size = Math.max(R * 1.25, Math.min(w * 0.3, h * 0.2));
                const bands = readBands(state === "speaking" ? speakAnalyser : null, 32);
                window.ZolaHolo.draw(ctx, cx, cy, size, t, dt, { state, level, bands, color, reduceMotion });
            }
            drawText();
            return;
        }

        // segmented arcs
        const segs = [[0, 0.9], [1.25, 2.35], [2.8, 3.25], [3.7, 5.55]];
        segs.forEach(([a, b]) => arc(cx, cy, R * 1.8, a + spin * 0.25, b + spin * 0.25, 2, 0.55));
        // dashed counter-rotating ring
        ctx.save();
        ctx.setLineDash([2, 7]);
        arc(cx, cy, R * 1.6, -spin * 0.4, -spin * 0.4 + Math.PI * 2, 1.5, 0.35);
        ctx.restore();
        // heavy brackets
        arc(cx, cy, R * 1.4, spin * 0.8, spin * 0.8 + 0.7, 6, 0.85, 14);
        arc(cx, cy, R * 1.4, spin * 0.8 + Math.PI, spin * 0.8 + Math.PI + 0.7, 6, 0.85, 14);

        // reactive radial bars
        const N = 72;
        const analyser = state === "speaking" ? speakAnalyser : state === "listening" ? micAnalyser : null;
        const bands = readBands(analyser, N);
        for (let i = 0; i < N; i++) {
            const a = (i / N) * Math.PI * 2 - Math.PI / 2;
            const idle = 0.04 + 0.03 * Math.sin(t * 2 + i * 0.5);
            const v = analyser ? bands[i] * 0.9 + level * 0.2 : idle + level * (0.5 + 0.5 * Math.sin(i * 1.7 + t * 6));
            const r0 = R * 1.1, r1 = r0 + R * (0.05 + Math.min(1, v) * 0.42);
            ctx.beginPath();
            ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
            ctx.lineTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
            ctx.lineWidth = 2.2;
            ctx.strokeStyle = rgba(0.35 + Math.min(0.6, v));
            ctx.stroke();
        }

        // orbiting markers
        for (let k = 0; k < 3; k++) {
            const a = spin * (0.9 + k * 0.35) + (k * Math.PI * 2) / 3;
            const r = R * 1.25;
            ctx.beginPath();
            ctx.arc(cx + Math.cos(a) * r, cy + Math.sin(a) * r, 2.6, 0, Math.PI * 2);
            ctx.fillStyle = rgba(0.9);
            ctx.fill();
        }

        // inner ring + core
        arc(cx, cy, R, 0, Math.PI * 2, 1.5, 0.9, 18);
        for (let k = 0; k < 6; k++) {
            const a = -spin * 0.9 + (k * Math.PI) / 3;
            arc(cx, cy, R * 0.55, a, a + 0.62, 3, 0.7);
        }
        const coreR = R * 0.78 * (1 + level * 0.28);
        const g = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
        g.addColorStop(0, `rgba(255,255,255,${0.75 + level * 0.25})`);
        g.addColorStop(0.18, rgba(0.75));
        g.addColorStop(0.55, rgba(0.18 + level * 0.25));
        g.addColorStop(1, rgba(0));
        ctx.beginPath();
        ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
        ctx.fillStyle = g;
        ctx.fill();

        drawText();
    }

    function drawText() {
        const now = new Date();
        const clock = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
        if (clock !== lastClock) {
            lastClock = clock;
            $("hud-clock").textContent = clock;
            $("hud-date").textContent = now.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" }).toUpperCase();
            const s = Math.floor((Date.now() - sessionStart) / 1000);
            $("hud-session").textContent = `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
        }
        $("hud-meter").style.transform = `scaleX(${Math.max(0.02, Math.min(1, level))})`;
    }

    window.ZolaHUD = {
        open({ player, voice, systems } = {}) {
            canvas = canvas || $("hud-canvas");
            ctx = ctx || canvas.getContext("2d");
            ensureAudio(player);
            $("hud-voice").textContent = (voice || "").toUpperCase();
            $("hud-systems").innerHTML = (systems || []).map(([name, on]) =>
                `<div class="hud-sys"><span class="hud-dot${on ? " on" : ""}"></span>${name}</div>`).join("");
            $("hud-you").textContent = "";
            $("hud-zola").textContent = "";
            $("hud").hidden = false;
            document.body.classList.add("hud-open");
            sessionStart = Date.now();
            running = true;
            lastTs = 0;
            cancelAnimationFrame(raf);
            raf = requestAnimationFrame(frame);
            startMic();
            this.setState("standby");
        },
        close() {
            running = false;
            cancelAnimationFrame(raf);
            stopMic();
            $("hud").hidden = true;
            document.body.classList.remove("hud-open");
        },
        isOpen: () => running,
        setState(s) {
            state = LABELS[s] ? s : "standby";
            $("hud-state").textContent = LABELS[state];
            $("hud").dataset.state = state;
            $("hud-mute").setAttribute("aria-pressed", String(state === "muted"));
        },
        getState: () => state,
        setLook(l) { look = ["holo", "orb", "video"].includes(l) ? l : "holo"; },
        getLook: () => look,
        setYou(text) { $("hud-you").textContent = text || ""; },
        setZola(text) { $("hud-zola").textContent = text || ""; },
        bump() { pulse = Math.min(1, pulse + 0.45); },
    };
})();
