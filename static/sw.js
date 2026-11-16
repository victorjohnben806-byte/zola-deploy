/* Zola service worker: shows push notifications, even when Zola isn't open. */
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
    let data = {};
    try { data = event.data ? event.data.json() : {}; } catch (e) { data = { body: event.data ? event.data.text() : "" }; }
    const title = data.title || "Zola";
    event.waitUntil(
        self.registration.showNotification(title, {
            body: data.body || "",
            icon: "/static/icons/icon-192.png",
            badge: "/static/icons/badge-96.png",
            tag: data.tag || undefined,
            renotify: Boolean(data.tag),
            data: { url: data.url || "/" },
        })
    );
});

self.addEventListener("notificationclick", (event) => {
    event.notification.close();
    const url = (event.notification.data && event.notification.data.url) || "/";
    event.waitUntil((async () => {
        const windows = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
        if (url === "/") {
            const open = windows.find((w) => new URL(w.url).origin === self.location.origin);
            if (open) return open.focus();
        }
        return self.clients.openWindow(url);
    })());
});
