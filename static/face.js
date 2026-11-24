/* Zola's live talking face (Simli). Zola's voice is turned into 16 kHz audio and streamed to
   Simli, which sends back a lip-synced video of the face plus the same voice, in sync.
   If anything fails, live voice carries on with the voice only. */
(() => {
    "use strict";
    const SDK_URL = "https://esm.sh/simli-client@3.0.2";
    const START_TIMEOUT_MS = 25000;
    const CHUNK_BYTES = 6000;      // Simli's suggested chunk size
    const LATENCY_S = 0.35;        // roughly how long Simli takes to start mouthing what it's sent

    let sdk = null;
    let client = null;
    let ready = false;
    let opening = null;
    let decodeCtx = null;
    let failures = 0;
    let lastFailure = 0;
    let els = null;
    let onStatus = () => {};

    function setStatus(s, detail) {
        try { onStatus(s, detail); } catch { /* ignore */ }
    }

    async function loadSdk() {
        if (!sdk) sdk = await import(SDK_URL);
        return sdk;
    }

    function withTimeout(p, ms, what) {
        return Promise.race([p, new Promise((_, rej) => setTimeout(() => rej(new Error(`${what} took too long`)), ms))]);
    }

    async function open(elements, getToken) {
        if (ready) return true;
        if (opening) return opening;
        if (failures >= 3 || Date.now() - lastFailure < 60000) return false;
        els = elements;
        opening = (async () => {
            setStatus("connecting");
            try {
                const [{ SimliClient, LogLevel }, token] = await Promise.all([loadSdk(), getToken()]);
                client = new SimliClient(token, els.video, els.audio, null, LogLevel ? LogLevel.ERROR : undefined);
                if (client.on) {
                    client.on("stop", () => { ready = false; client = null; setStatus("closed"); });
                    client.on("error", (msg) => { ready = false; setStatus("failed", String(msg || "")); });
                }
                await withTimeout(client.start(), START_TIMEOUT_MS, "Starting the face");
                ready = true;
                failures = 0;
                setStatus("ready");
                return true;
            } catch (e) {
                failures += 1;
                lastFailure = Date.now();
                ready = false;
                try { await client?.stop?.(); } catch { /* ignore */ }
                client = null;
                setStatus("failed", e?.message || String(e));
                return false;
            } finally {
                opening = null;
            }
        })();
        return opening;
    }

    // MP3/OGG from the voice service -> mono 16-bit PCM at 16 kHz, as Simli needs
    async function toPcm16(buffer) {
        decodeCtx = decodeCtx || new (window.AudioContext || window.webkitAudioContext)();
        const decoded = await decodeCtx.decodeAudioData(buffer.slice(0));
        const frames = Math.max(1, Math.ceil(decoded.duration * 16000));
        const off = new OfflineAudioContext(1, frames, 16000);
        const src = off.createBufferSource();
        src.buffer = decoded;
        src.connect(off.destination);
        src.start();
        const f = (await off.startRendering()).getChannelData(0);
        const out = new Int16Array(f.length);
        for (let i = 0; i < f.length; i++) {
            const s = Math.max(-1, Math.min(1, f[i]));
            out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
        }
        return { bytes: new Uint8Array(out.buffer), seconds: decoded.duration };
    }

    // Send one spoken part; returns its length in seconds.
    async function push(buffer) {
        if (!ready || !client) throw new Error("face not ready");
        const { bytes, seconds } = await toPcm16(buffer);
        for (let o = 0; o < bytes.length; o += CHUNK_BYTES) client.sendAudioData(bytes.subarray(o, o + CHUNK_BYTES));
        return seconds;
    }

    function clear() {
        try { client?.ClearBuffer?.(); } catch { /* ignore */ }
    }

    async function close() {
        ready = false;
        const c = client;
        client = null;
        failures = 0;
        lastFailure = 0;
        try { await c?.stop?.(); } catch { /* ignore */ }
        try { await c?.close?.(); } catch { /* ignore */ }
        setStatus("closed");
    }

    // Simli bills by the minute: never leave a face running in a closed tab.
    window.addEventListener("pagehide", () => { if (client) close(); });

    window.ZolaFace = {
        open, push, clear, close,
        ready: () => ready,
        opening: () => Boolean(opening),
        latency: LATENCY_S,
        onStatus: (fn) => { onStatus = fn || (() => {}); },
        _toPcm16: toPcm16,
    };
})();
