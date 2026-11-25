// Public request page: someone asks the owner for something; Zola adds it to the owner's to-do list.
(() => {
    const root = document.getElementById("ask");
    if (!root) return;
    const $ = (id) => document.getElementById(id);
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "";
    $("tz-note").textContent = `Your time zone (${zone.replace(/_/g, " ")}). No time means end of that day (5 pm). Leave both empty if there's no deadline, or just say it in your message.`;
    const today = new Date();
    $("due-date").min = today.toLocaleDateString("en-CA");

    function showError(msg) {
        $("error").textContent = msg;
        $("error").hidden = !msg;
    }

    function dueIso() {
        const d = $("due-date").value;
        if (!d) return "";
        const t = $("due-time").value || "17:00";
        const when = new Date(`${d}T${t}`); // read in the visitor's own time zone
        return isNaN(when) ? "" : when.toISOString();
    }

    $("ask-form").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        showError("");
        const body = {
            text: $("text").value.trim(), name: $("name").value.trim(), contact: $("contact").value.trim(),
            due: dueIso(), website: $("website").value,
        };
        if (body.text.length < 3) { $("text").focus(); return showError("Say what you need."); }
        if (body.name.length < 2) { $("name").focus(); return showError("Please add your name."); }
        if (body.due && new Date(body.due) < new Date()) return showError("That deadline has already passed.");
        const btn = $("submit");
        btn.disabled = true;
        btn.textContent = "Sending…";
        try {
            const r = await fetch(`/api/ask/${encodeURIComponent(root.dataset.slug)}`, {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
            });
            const data = await r.json();
            if (data.status !== "success") return showError(data.message || "Something went wrong. Please try again.");
            $("ask-form").hidden = true;
            $("done-text").textContent = data.message;
            $("done-title").textContent = data.title ? `To-do: ${data.title}` : "";
            $("done-title").hidden = !data.title;
            $("done").hidden = false;
            $("done").focus();
        } catch {
            showError("Couldn't send that. Check your connection and try again.");
        } finally {
            btn.disabled = false;
            btn.textContent = "Send to Zola";
        }
    });

    $("again").addEventListener("click", () => {
        $("text").value = "";
        $("due-date").value = "";
        $("due-time").value = "";
        $("done").hidden = true;
        $("ask-form").hidden = false;
        $("text").focus();
    });
})();
