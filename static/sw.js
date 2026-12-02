/* Zola service worker: shows push notifications, even when Zola isn't open. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
    let data = {};
    try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data ? event.data.text() : "" }; }
    const title = data.title || "Zola";
    event.waitUntil(show(title, data));
});

async function show(title, data) {
    if (data.ring) {
        const open = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
        const seen = open.find((c) => c.visibilityState === "visible");
        if (seen) {
            // Zola is on screen: show the call there too. With "Zola's ringtone" the page rings instead of the
            // phone; otherwise the phone's own sound rings (the notification below) and the page stays quiet.
            const own = data.ring_mode === "zola";
            seen.postMessage({ type: "ring", url: data.url || "/", sound: own });
            if (own) return;
        }
    }
    return self.registration.showNotification(title, {
        body: data.body || "",
        icon: "/static/icons/icon-192.png",
        badge: "/static/icons/badge-96.png",
        tag: data.tag || undefined,
        renotify: Boolean(data.tag),
        data: { url: data.url || "/", act: data.act || null },
        actions: Array.isArray(data.actions) ? data.actions.slice(0, 2) : [],
        requireInteraction: Boolean(data.ring),
        silent: Boolean(data.silent) && !data.ring, // "only calls make a sound"
        // calls vibrate like a phone ringing, so they feel different from other alerts
        vibrate: data.ring ? [500, 250, 500, 1200, 500, 250, 500, 1200, 500, 250, 500] : undefined,
    });
}

// Buttons on a notification (Done / Snooze, Urgent / Not urgent) work without opening Zola.
async function runAction(act, choice) {
    const headers = { "Content-Type": "application/json", "X-Requested-With": "zola" };
    let res;
    if (act.type === "todo") {
        res = await fetch(`/api/todo/${encodeURIComponent(act.kind)}/${encodeURIComponent(act.id)}/${choice}`, { method: "POST", headers, credentials: "same-origin" });
    } else if (act.type === "action") {
        res = await fetch(`/api/actions/${encodeURIComponent(act.id)}`, { method: "POST", headers, credentials: "same-origin", body: JSON.stringify({ decision: choice }) });
    } else return;
    let msg = "Done.";
    try { const j = await res.json(); msg = j.message || msg; } catch (e) { /* keep default */ }
    if (!res.ok) msg = res.status === 401 ? "Open Zola and sign in, then try again." : msg;
    await self.registration.showNotification("Zola", { body: msg, icon: "/static/icons/icon-192.png", badge: "/static/icons/badge-96.png", tag: "zola-ack" });
}

self.addEventListener("notificationclick", (event) => {
    event.notification.close();
    const act = event.notification.data && event.notification.data.act;
    if (event.action && act) {
        event.waitUntil(runAction(act, event.action).catch(() => {}));
        return;
    }
    const url = (event.notification.data && event.notification.data.url) || "/";
    event.waitUntil((async () => {
        const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
        const open = windows.find((w) => new URL(w.url).origin === self.location.origin);
        if (open) {
            // Zola is already open: bring it forward and let it show the alert (no reload, nothing lost)
            if (url !== "/") open.postMessage({ type: "open", url });
            return open.focus();
        }
        return self.clients.openWindow(url);
    })());
});
