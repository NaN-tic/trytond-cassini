(function () {
    "use strict";
    const field = document.getElementById("webauthn");
    const error = field.form.querySelector("[role=alert]");
    const buttons = field.form.querySelectorAll("[data-authenticator]");
    const token = {desktop_token: field.dataset.token};
    const query = "?" + new URLSearchParams(token);
    const base = field.dataset.base;
    let finished = false;

    function finish() {
        if (!finished) {
            finished = true;
            field.value = JSON.stringify(token);
            field.form.requestSubmit();
        }
    }

    async function poll() {
        try {
            const response = await fetch(base + "status" + query, {cache: "no-store"});
            const {status} = await response.json();
            if (status === "completed") {
                finish();
            } else if (["expired", "cancelled"].includes(status)) {
                finished = true;
                error.hidden = false;
                buttons.forEach(button => button.disabled = true);
            }
        } catch {
            error.hidden = false;
        }
        if (!finished) {
            window.setTimeout(poll, 1500);
        }
    }

    for (const button of buttons) {
        button.disabled = !window.PublicKeyCredential?.parseRequestOptionsFromJSON;
        button.addEventListener("click", async () => {
            error.hidden = true;
            buttons.forEach(control => control.disabled = true);
            try {
                const response = await fetch(base + "options" + query, {cache: "no-store"});
                const {options, purpose} = await response.json();
                const create = purpose === "registration";
                if (button.dataset.authenticator === "usb") {
                    options.hints = ["security-key"];
                    if (create) {
                        options.authenticatorSelection ??= {};
                        options.authenticatorSelection.authenticatorAttachment = "cross-platform";
                    }
                }
                const credential = create
                    ? await navigator.credentials.create({
                        publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(options),
                    })
                    : await navigator.credentials.get({
                        publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options),
                    });
                if (finished) {
                    return;
                }
                const result = await fetch(base + "complete", {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({...token, credential: credential.toJSON()}),
                });
                if (result.ok && (await result.json()).status === "approved") {
                    finish();
                } else {
                    error.hidden = false;
                }
            } catch {
                error.hidden = false;
            } finally {
                buttons.forEach(control => control.disabled = finished);
            }
        });
    }
    document.getElementById("cancel-login").addEventListener("click", () => {
        finished = true;
        fetch(base + "cancel", {
            method: "POST",
            keepalive: true,
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(token),
        });
    });
    poll();
}());
