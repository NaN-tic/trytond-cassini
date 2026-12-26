"use strict";

const scope = self.registration.scope;

self.addEventListener("push", event => {
    event.waitUntil(showPush(event.data.json()));
});

async function showPush(payload) {
    // The Web Push module sends a link to its inbox entry. Only the
    // logged-in recipient may fetch the corresponding Tryton text.
    const url = new URL(payload.url);
    const prefix = scope + "notifications/";
    if (!url.href.startsWith(prefix) || !/^\d+$/.test(url.href.slice(prefix.length))) return;
    let details;
    try {
        const response = await fetch(url, {redirect: "error", cache: "no-store"});
        if (response.ok) details = await response.json();
    } catch {
        // A locked or offline device can still show the generic notice.
    }
    await self.registration.showNotification(details?.title || payload.title, {
        body: details?.body || payload.body,
        tag: scope + payload.tag,
        icon: "/cassini-static/cassini-orbit-192.png",
        data: {id: details?.id},
    });
}

self.addEventListener("notificationclick", event => {
    event.notification.close();
    event.waitUntil(openNotification(event.notification.data?.id));
});

async function openNotification(id) {
    const windows = await self.clients.matchAll({type: "window", includeUncontrolled: true});
    const client = windows.find(window => window.url.startsWith(scope) &&
        !window.url.startsWith(scope + "login"));
    if (client) {
        await client.focus();
        if (id) client.postMessage({type: "cassini-notification", id});
    } else {
        await self.clients.openWindow(scope + "app" + (id ? "#notification-" + id : ""));
    }
}
