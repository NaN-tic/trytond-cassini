(function () {
    "use strict";

    matchMedia("(prefers-color-scheme: dark)").addEventListener("change", event => {
        document.documentElement.dataset.theme = event.matches ? "dark" : "light";
        document.documentElement.classList.toggle("dark", event.matches);
    });

    // A standalone launch may omit the Strict session cookie on the first
    // navigation. Retry from our origin only at the manifest start URL.
    // The server sends expired sessions to /login, which must not retry.
    const root = document.documentElement.dataset.cassiniPath;
    if (location.pathname === root + "/" &&
            (navigator.standalone || matchMedia("(display-mode: standalone)").matches)) {
        document.querySelector(".vs-login-form").style.display = "none";
        location.replace(root + "/app");
        return;
    }

    // Tryton decides which challenge comes next. Keep previous answers only
    // for this attempt, never in the response markup or browser history.
    let answers = new FormData();
    document.addEventListener("submit", async event => {
        const form = event.target;
        if (!form.matches(".vs-login-form")) return;
        event.preventDefault();
        if (form.hasAttribute("aria-busy")) return;
        form.setAttribute("aria-busy", "true");
        for (const [name, value] of new FormData(form)) answers.set(name, value);
        try {
            const response = await fetch(form.action, {
                method: "POST", body: answers, cache: "no-store",
                headers: {"X-Requested-With": "XMLHttpRequest"},
            });
            if (!response.ok) throw new Error();
            const target = response.headers.get("X-Cassini-Location");
            if (target || response.redirected) {
                answers = new FormData();
                location.replace(target || response.url);
                return;
            }
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            const page = doc.querySelector(".vs-login-page");
            if (!page) throw new Error();
            if (page.querySelector("#username, [data-login-failed]")) {
                answers = new FormData();
            }
            document.querySelector(".vs-login-page").replaceWith(page);
            page.querySelector("[autofocus]")?.focus();
            if (page.querySelector("#webauthn")) {
                const script = document.createElement("script");
                script.src = page.querySelector("script[src]").src;
                document.head.append(script);
            }
        } catch {
            form.removeAttribute("aria-busy");
            form.querySelector("[data-login-error]").hidden = false;
        }
    });
}());
