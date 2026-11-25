// Public booking page: pick a length, a day and a time, then send a request.
(() => {
    const root = document.getElementById("book");
    if (!root) return;
    const $ = (id) => document.getElementById(id);
    const slug = root.dataset.slug;
    const lengths = root.dataset.lengths.split(",").map(Number);
    const auto = root.dataset.auto === "1";
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || root.dataset.ownerTz;
    const state = { minutes: lengths.includes(30) ? 30 : lengths[0], slots: [], day: "", start: "" };

    const dayKey = (d) => d.toLocaleDateString("en-CA", { timeZone: zone }); // YYYY-MM-DD in the visitor's zone
    const fmtDay = (d) => ({
        dow: d.toLocaleDateString(undefined, { weekday: "short", timeZone: zone }),
        num: d.toLocaleDateString(undefined, { day: "numeric", timeZone: zone }),
        mon: d.toLocaleDateString(undefined, { month: "short", timeZone: zone }),
    });
    const fmtTime = (d) => d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", timeZone: zone });
    const fmtLong = (d) => d.toLocaleString(undefined, { weekday: "long", day: "numeric", month: "long", hour: "numeric", minute: "2-digit", timeZone: zone });

    $("tz-note").textContent = `Times are in your time zone (${zone.replace(/_/g, " ")}).`;

    function el(tag, attrs = {}, text = "") {
        const e = document.createElement(tag);
        Object.entries(attrs).forEach(([k, v]) => (k in e && k !== "role" ? (e[k] = v) : e.setAttribute(k, v)));
        if (text) e.textContent = text;
        return e;
    }

    function drawLengths() {
        const box = $("lengths");
        box.replaceChildren(...lengths.map((m) => {
            const b = el("button", { type: "button", className: "chip", role: "radio" }, m < 60 ? `${m} min` : m === 60 ? "1 hour" : `${m / 60} hours`);
            b.setAttribute("aria-checked", String(m === state.minutes));
            b.addEventListener("click", () => { if (state.minutes !== m) { state.minutes = m; drawLengths(); load(); } });
            return b;
        }));
    }

    async function load() {
        state.start = "";
        pickTime(null);
        $("times").innerHTML = '<p class="quiet">Loading free times…</p>';
        $("days").replaceChildren();
        try {
            const r = await fetch(`/api/book/${encodeURIComponent(slug)}/slots?minutes=${state.minutes}`);
            const data = await r.json();
            if (data.status !== "success") throw new Error(data.message || "Couldn't load free times.");
            state.slots = data.slots.map((s) => new Date(s));
        } catch (e) {
            $("times").innerHTML = "";
            $("times").append(el("p", { className: "quiet" }, e.message || "Couldn't load free times. Please refresh."));
            return;
        }
        drawDays();
    }

    function drawDays() {
        const byDay = new Map();
        state.slots.forEach((s) => { const k = dayKey(s); if (!byDay.has(k)) byDay.set(k, []); byDay.get(k).push(s); });
        state.byDay = byDay;
        if (!byDay.size) {
            $("times").innerHTML = "";
            $("times").append(el("p", { className: "quiet" }, "No free times in the next couple of weeks. Try a shorter meeting, or check back later."));
            return;
        }
        if (!byDay.has(state.day)) state.day = byDay.keys().next().value;
        $("days").replaceChildren(...[...byDay.keys()].map((k) => {
            const f = fmtDay(byDay.get(k)[0]);
            const b = el("button", { type: "button", className: "day", role: "tab" });
            b.setAttribute("aria-selected", String(k === state.day));
            b.append(el("span", { className: "dow" }, f.dow), el("span", { className: "num" }, f.num), el("span", { className: "mon" }, f.mon));
            b.addEventListener("click", () => { state.day = k; drawDays(); });
            return b;
        }));
        $("days").querySelector('[aria-selected="true"]')?.scrollIntoView({ inline: "nearest", block: "nearest" });
        const times = byDay.get(state.day);
        const grid = el("div", { className: "time-grid" });
        times.forEach((t) => {
            const b = el("button", { type: "button", className: "time" }, fmtTime(t));
            b.dataset.iso = t.toISOString();
            b.setAttribute("aria-pressed", String(b.dataset.iso === state.start));
            b.addEventListener("click", () => pickTime(t));
            grid.append(b);
        });
        $("times").replaceChildren(grid);
    }

    function pickTime(t) {
        state.start = t ? t.toISOString() : "";
        document.querySelectorAll(".time").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.iso === state.start)));
        $("details").disabled = !t;
        $("picked").textContent = t ? `${fmtLong(t)} · ${state.minutes} min` : "Pick a time first.";
        if (t && window.matchMedia("(max-width: 760px)").matches) $("details").scrollIntoView({ behavior: "smooth", block: "start" });
    }

    function showError(msg) {
        $("error").textContent = msg;
        $("error").hidden = !msg;
    }

    $("book-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        showError("");
        if (!state.start) return showError("Pick a time first.");
        const body = {
            name: $("name").value.trim(), email: $("email").value.trim(), about: $("about").value.trim(),
            minutes: state.minutes, start: state.start, website: $("website").value,
        };
        if (body.name.length < 2) return showError("Please add your name.");
        if (!/^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/.test(body.email)) return showError("Enter an email address like you@example.com.");
        if (body.about.length < 3) return showError("Say briefly what the meeting is about.");
        const btn = $("submit");
        btn.disabled = true;
        btn.textContent = "Sending…";
        try {
            const r = await fetch(`/api/book/${encodeURIComponent(slug)}`, {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
            });
            const data = await r.json();
            if (data.status !== "success") {
                showError(data.message || "Something went wrong. Please try again.");
                if (/taken/i.test(data.message || "")) load();
                return;
            }
            $("book-form").hidden = true;
            $("done-title").textContent = data.result === "booked" ? "You're booked" : "Request sent";
            $("done-text").textContent = data.message;
            $("done").hidden = false;
            $("done").focus();
        } catch {
            showError("Couldn't send that. Check your connection and try again.");
        } finally {
            btn.disabled = false;
            btn.textContent = auto ? "Book this time" : "Send request";
        }
    });

    drawLengths();
    load();
})();
