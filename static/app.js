(function startCassini(resuming) {
    "use strict";

    // Stage a new client without registering two sets of handlers. Activate
    // it only once the new markup and styles are ready in the same frame.
    if (document.currentScript?.dataset.cassiniStaged) {
        document.currentScript.startCassini = startCassini;
        return;
    }
    // Retain individual heights across HTMX swaps within this tab.
    const rowHeights = new Map();
    const lifetime = new AbortController();
    function listen(target, type, handler, options) {
        const settings = typeof options === "boolean" ? {capture: options} : options;
        target.addEventListener(type, handler, {...settings, signal: lifetime.signal});
    }

    listen(document, "click", ({target}) => {
        const toggle = target.closest(".vs-password > button");
        if (!toggle) return;
        const input = toggle.previousElementSibling;
        input.type = input.type === "password" ? "text" : "password";
    });

    listen(document, "change", ({target}) => {
        const cell = target.closest(".vs-company-dialog td");
        if (!cell || target.matches("[data-relation-input]")) return;
        const changed = cell.querySelector('input[name="changed"]');
        if (changed) changed.disabled = false;
        if (target.matches("[data-relation-hidden]")) {
            cell.querySelector("[data-relation-input]").setCustomValidity("");
        }
    });
    listen(document, "input", ({target}) => {
        if (!target.matches(".vs-company-dialog [data-relation-input]")) return;
        if (!target.value) {
            target.dataset.relationSelectedTitle = "";
            const hidden = document.getElementById(target.dataset.relationValue);
            hidden.value = "";
            hidden.dispatchEvent(new Event("change", {bubbles: true}));
        }
        target.setCustomValidity(target.value === target.dataset.relationSelectedTitle
            ? "" : tr("Choose a related record"));
    });

    listen(document, "change", ({target}) => {
        if (!target.matches("[data-edit-translation]")) return;
        const input = target.form.elements.namedItem(target.dataset.editTranslation);
        input.disabled = !target.checked;
        if (target.checked) input.focus();
    });

    const focusState = {
        id: null,
        start: null,
        end: null,
        value: null,
        checked: null,
        selectedValues: null,
    };
    let rowClickTimer = null;
    let speechEnabled = false;
    let lastSpokenText = "";
    const chatRecorders = new WeakMap();
    const voiceRecorders = new WeakMap();
    const observedWorkspaceTabs = new WeakSet();
    let seasonalLogoTimer = null;
    let monacoPromise = null;
    let plotlyPromise = null;
    let qzPromise = null;
    let qzConfigured = false;
    let qzPrintQueue = Promise.resolve();
    let pendingColumnPopup = null;
    const observedWorkspaceToolbars = new WeakSet();

    listen(document, "change", event => {
        const model = event.target.closest?.("[data-reference-model]");
        if (!model) return;
        const widget = model.closest("[data-relation-widget]");
        const input = widget.querySelector("[data-relation-input]");
        htmx.trigger(input, "htmx:abort");
        widget.querySelector(".vs-relation-completion").replaceChildren();
        input.value = "";
        setRelationValue(widget.querySelector("[data-relation-hidden]"), "");
    });

    function setRelationValue(hidden, id) {
        const model = hidden.closest("[data-relation-widget]")
            .querySelector("[data-reference-model]");
        // Tryton represents a model without a target as "model,-1".
        hidden.value = model?.value ? model.value + "," + (id || -1) : id;
        hidden.dispatchEvent(new Event("change", {bubbles: true}));
    }

    function syncURLWidget(widget) {
        const input = widget?.querySelector("[data-url-input]");
        const link = widget?.querySelector("[data-url-open]");
        if (!input || !link) return;
        const value = input.value || "";
        const href = value ? (widget.dataset.urlPrefix || "") + value : "";
        link.hidden = !value;
        link.title = value;
        if (href) {
            link.setAttribute("href", href);
        } else {
            link.removeAttribute("href");
        }
    }

    function activateNumericEditor(display, deferFocus=false) {
        const widget = display?.closest("[data-numeric-widget]");
        const editor = widget?.querySelector("[data-numeric-editor]");
        if (!editor || editor.disabled || editor.readOnly) return false;
        display.hidden = true;
        editor.hidden = false;
        if (deferFocus) {
            window.setTimeout(() => {
                if (editor.isConnected && !editor.hidden) editor.focus();
            });
        } else {
            editor.focus();
        }
        return true;
    }

    function showTreeRelation(cell) {
        const dialog = document.createElement("dialog");
        dialog.className = "vs-modal vs-resizable-dialog vs-tree-relation-dialog";
        dialog.setAttribute("aria-label", cell.dataset.relationLabel);
        const heading = document.createElement("h2");
        heading.textContent = cell.dataset.relationLabel;
        const body = document.createElement("div");
        const close = document.createElement("button");
        close.className = "vs-button vs-button-primary";
        close.textContent = tr("Close");
        close.onclick = () => dialog.close();
        dialog.addEventListener("keydown", event => event.stopPropagation());
        dialog.onclose = () => dialog.remove();
        dialog.append(heading, body, close);
        document.body.append(dialog);
        dialog.showModal();
        if (cell.dataset.relationUrl) {
            body.textContent = "…";
            window.htmx.ajax("GET", cell.dataset.relationUrl, {
                target: body, swap: "innerHTML",
            }).catch(() => {
                body.textContent = tr("The server could not complete this action.");
            });
        } else {
            const list = document.createElement("ul");
            for (const [name, url] of JSON.parse(cell.dataset.relationEntries)) {
                const item = document.createElement("li");
                item.textContent = name;
                if (url) {
                    item.className = "vs-tree-relation-link";
                    item.dataset.relationOpen = "true";
                    item.dataset.openTabUrl = url;
                }
                list.append(item);
            }
            if (list.childElementCount) body.append(list);
            else body.textContent = tr("No records");
        }
    }

    function updateRelationModifier(event) {
        document.documentElement.classList.toggle(
            "vs-relation-modifier", Boolean(event.ctrlKey || event.metaKey));
    }

    listen(document, "keydown", updateRelationModifier, true);
    listen(document, "keyup", updateRelationModifier, true);
    listen(document, "pointerover", updateRelationModifier, true);
    listen(window, "blur", updateRelationModifier);
    listen(document, "visibilitychange", updateRelationModifier);

    listen(document, "click", event => {
        const link = event.target.closest?.("[data-url-open]");
        if (!link) return;
        syncURLWidget(link.closest("[data-url-widget]"));
        if (!link.getAttribute("href")) {
            event.preventDefault();
        }
    }, true);

    function easterSundayDate(year) {
        const a = year % 19;
        const b = (year / 100) | 0;
        const c = year % 100;
        const d = (b / 4) | 0;
        const e = b % 4;
        const f = ((b + 8) / 25) | 0;
        const g = ((b - f + 1) / 3) | 0;
        const h = (19 * a + b - d - g + 15) % 30;
        const i = (c / 4) | 0;
        const k = c % 4;
        const l = (32 + 2 * e + 2 * i - h - k) % 7;
        const m = ((a + 11 * h + 22 * l) / 451) | 0;
        const month = ((h + l - 7 * m + 114) / 31) | 0;
        const day = ((h + l - 7 * m + 114) % 31) + 1;
        return new Date(year, month - 1, day);
    }

    function logoSeason(date) {
        const month = date.getMonth() + 1;
        const day = date.getDate();
        if (month === 1 && day >= 11 && day <= 15) {
            return "birthday";
        }
        if (month === 12 || (month === 1 && day < 7)) {
            return "christmas";
        }
        if ((month === 10 && day >= 30) ||
                (month === 11 && day <= 2)) {
            return "halloween";
        }
        const today = new Date(
            date.getFullYear(), date.getMonth(), date.getDate());
        const easter = easterSundayDate(today.getFullYear());
        const palmSunday = new Date(easter);
        const easterMonday = new Date(easter);
        palmSunday.setDate(easter.getDate() - 7);
        easterMonday.setDate(easter.getDate() + 1);
        if (today >= palmSunday && today <= easterMonday) {
            return "easter";
        }
        if (month === 3 && day === 8) {
            return "women";
        }
        return "";
    }

    const seasonalGreetings = {
        birthday: {
            ca: "NaN-tic fa {age} anys! 🎂 Gràcies per confiar en nosaltres!",
            es: "¡NaN-tic cumple {age} años! 🎂 ¡Gracias por confiar en nosotros!",
            en: "NaN-tic turns {age}! 🎂 Thank you for your trust!",
            zh: "NaN-tic 成立 {age} 周年！🎂 感谢您的信任！",
            hu: "A NaN-tic {age} éves! 🎂 Köszönjük a bizalmát!",
            km: "NaN-tic គម្រប់ {age} ឆ្នាំហើយ! 🎂 សូមអរគុណចំពោះការជឿទុកចិត្តរបស់អ្នក!",
        },
        christmas: {
            ca: "Bon Nadal i Bones Festes! 🎄",
            es: "¡Feliz Navidad y Felices Fiestas! 🎄",
            en: "Merry Christmas and Happy Holidays! 🎄",
            zh: "圣诞快乐，节日愉快！🎄",
            hu: "Boldog karácsonyt és kellemes ünnepeket! 🎄",
            km: "រីករាយបុណ្យណូអែល និងរីករាយថ្ងៃឈប់សម្រាក! 🎄",
        },
        halloween: {
            ca: "Feliç Halloween! Que t'ho passis de pànic! 🎃",
            es: "¡Feliz Halloween! ¡Que lo disfrutes! 🎃",
            en: "Happy Halloween! Have a spooktacular time! 🎃",
            zh: "万圣节快乐，祝您玩得开心！🎃",
            hu: "Boldog halloweent! Kísértetiesen jó szórakozást! 🎃",
            km: "រីករាយបុណ្យ Halloween! សូមឱ្យអ្នកសប្បាយរីករាយ! 🎃",
        },
        easter: {
            ca: "Feliç Pasqua! Que gaudeixis d'aquesta temporada especial! 🐣",
            es: "¡Feliz Pascua! ¡Que disfrutes esta temporada especial! 🐣",
            en: "Happy Easter! Enjoy this special season! 🐣",
            zh: "复活节快乐，祝您度过美好的节日！🐣",
            hu: "Kellemes húsvéti ünnepeket! 🐣",
            km: "រីករាយបុណ្យ Easter! 🐣",
        },
        women: {
            ca: "Feliç Dia Internacional de la Dona ♀️!",
            es: "¡Feliz Día Internacional de la Mujer ♀️!",
            en: "Happy International Women's Day ♀️!",
            zh: "国际妇女节快乐！♀️",
            hu: "Boldog nemzetközi nőnapot! ♀️",
            km: "រីករាយទិវានារីអន្តរជាតិ! ♀️",
        },
    };

    function applySeasonalLogo() {
        const logo = document.querySelector("[data-seasonal-logo]");
        if (!logo) return;
        const season = logoSeason(new Date());
        const src = "/cassini-private-images/logo" + (season ? "-" + season : "") + ".png";
        if (logo.getAttribute("src") !== src) logo.src = src;
        const button = logo.closest(".vs-logo-button");
        if (button) button.disabled = !season;
    }

    listen(document, "click", event => {
        if (!event.target.closest?.(".vs-logo-button")) return;
        const today = new Date();
        const messages = seasonalGreetings[logoSeason(today)];
        if (!messages) return;
        const lang = document.documentElement.lang.toLowerCase().split(/[-_]/)[0];
        const toast = document.createElement("div");
        toast.className = "vs-seasonal-toast";
        toast.setAttribute("role", "status");
        toast.textContent = (messages[lang] || messages.en)
            .replace("{age}", today.getFullYear() - 2010);
        document.querySelector(".vs-seasonal-toast")?.remove();
        document.body.append(toast);
        window.setTimeout(() => toast.remove(), 3000);
    });

    function initializeSeasonalLogo() {
        applySeasonalLogo();
        if (seasonalLogoTimer === null) {
            seasonalLogoTimer = window.setInterval(
                applySeasonalLogo, 8 * 60 * 60 * 1000);
        }
    }

    let translationSource;
    let translations = {};
    function tr(source, variables) {
        const content = document.querySelector(
            "meta[name='cassini-translations']")?.content;
        if (content !== translationSource) {
            translationSource = content;
            try {
                translations = JSON.parse(content || "{}");
            } catch (error) {
                translations = {};
            }
        }
        let value = translations[source] || source;
        Object.entries(variables || {}).forEach(([name, replacement]) => {
            value = value.replaceAll("%(" + name + ")s", replacement);
        });
        return value;
    }

    const shortcutDefinitions = Object.freeze([
        {shortcut: "Alt+N", label: tr("New"), action: "new",
            key: "n", alt: true, scope: "tab"},
        {shortcut: "Ctrl+S", label: tr("Save"), action: "save",
            key: "s", ctrl: true, scope: "tab"},
        {shortcut: "Ctrl+L", label: tr("Switch"), action: "switch",
            key: "l", ctrl: true, scope: "tab"},
        {shortcut: "Ctrl+R", label: tr("Reload/Undo"), action: "reload",
            key: "r", ctrl: true, scope: "tab"},
        {shortcut: "Ctrl+Shift+D", label: tr("Duplicate"),
            action: "duplicate", key: "d", ctrl: true, shift: true,
            scope: "tab"},
        {shortcut: "Ctrl+D", label: tr("Delete"), action: "delete",
            key: "d", ctrl: true, scope: "tab"},
        {shortcut: "Ctrl+Up", label: tr("Previous"), action: "previous",
            key: "arrowup", ctrl: true, scope: "tab"},
        {shortcut: "Ctrl+Down", label: tr("Next"), action: "next",
            key: "arrowdown", ctrl: true, scope: "tab"},
        {shortcut: "Ctrl+F", label: tr("Search"), action: "search",
            key: "f", ctrl: true, scope: "tab"},
        {shortcut: "Alt+S", label: tr("Share tab"), action: "share",
            key: "s", alt: true, scope: "tab"},
        {shortcut: "Alt+W", label: tr("Close Tab"), action: "close",
            key: "w", alt: true, scope: "tab"},
        {shortcut: "Ctrl+Shift+L", label: tr("View logs"), action: "logs",
            key: "l", ctrl: true, shift: true, scope: "tab"},
        {shortcut: "Ctrl+Shift+T", label: tr("Attachment"),
            action: "attach", key: "t", ctrl: true, shift: true,
            scope: "tab"},
        {shortcut: "Ctrl+Shift+O", label: tr("Note"), action: "note",
            key: "o", ctrl: true, shift: true, scope: "tab"},
        {shortcut: "Ctrl+E", label: tr("Action"), action: "action",
            key: "e", ctrl: true, scope: "tab"},
        {shortcut: "Ctrl+Shift+R", label: tr("Relate"), action: "relate",
            key: "r", ctrl: true, shift: true, scope: "tab"},
        {shortcut: "Ctrl+P", label: tr("Print"), action: "print",
            key: "p", ctrl: true, scope: "tab"},
        {shortcut: "Alt+PageUp", label: tr("Previous tab"),
            action: "previous-tab", key: "pageup", alt: true,
            scope: "global"},
        {shortcut: "Alt+PageDown", label: tr("Next tab"),
            action: "next-tab", key: "pagedown", alt: true,
            scope: "global"},
        {shortcut: "Ctrl+K", label: tr("Global search"),
            action: "global-search", key: "k", ctrl: true,
            scope: "global"},
        {shortcut: "F1", label: tr("Show this help"), action: "help",
            key: "f1", scope: "global"},
        {shortcut: "Ctrl+F1", label: tr("Show/Hide access keys"),
            action: "accesskeys", key: "f1", ctrl: true,
            scope: "global"},
    ]);
    function fitColumnPopup(menu) {
        const popup = menu.querySelector(".vs-popup-menu");
        const height = window.visualViewport?.height || window.innerHeight;
        if (!menu.closest(".vs-x2many-content, .vs-relation-selection-form")) {
            const top = popup.getBoundingClientRect().top;
            popup.style.maxHeight = Math.max(0, height - top - 8) + "px";
            return;
        }
        // Short relation lists clip their column menu at the last row.
        if (popup.showPopover && !popup.hasAttribute("popover")) {
            popup.setAttribute("popover", "manual");
            popup.showPopover();
        }
        const anchor = menu.querySelector("summary").getBoundingClientRect();
        const below = height - anchor.bottom - 8;
        const above = anchor.top - 8;
        const up = below < popup.scrollHeight && above > below;
        menu.classList.toggle("vs-open-up", up);
        popup.style.maxHeight = Math.max(0, up ? above : below) + "px";
        popup.style.left = Math.max(4, Math.min(anchor.left,
            window.innerWidth - popup.offsetWidth - 4)) + "px";
        popup.style.top = up ? "auto" : anchor.bottom + 4 + "px";
        popup.style.bottom = up ? window.innerHeight - anchor.top + 4 + "px" : "auto";
    }

    listen(window, "resize", () => {
        for (const menu of document.querySelectorAll("details.vs-column-popup[open]")) {
            fitColumnPopup(menu);
        }
    });

    listen(document, "toggle", function (event) {
        const menu = event.target;
        if (menu.id === "help-section-actions") {
            const choices = menu.querySelector(".vs-nan-popup");
            if (choices) {
                choices.open = event.newState === "open";
                if (choices.open) {
                    window.htmx.trigger(choices.querySelector("summary"), "cassini-refresh-nans");
                }
            }
        }
        if (menu.matches("details.vs-tree-order[open]")) {
            const popup = menu.closest(".vs-popup-menu");
            popup.scrollTop = popup.scrollHeight;
            return;
        }
        if (menu.matches("details.vs-column-popup")) {
            const popup = menu.querySelector(".vs-popup-menu");
            popup.querySelector(".vs-layout-options")?.remove();
            if (!menu.open) {
                delete menu.dataset.restored;
                popup.querySelector(".vs-tree-order[open]")?.removeAttribute("open");
            }
            const picker = listPickers.get(menu.closest("table"));
            if (menu.open && compactLayout.matches && picker) {
                const group = document.createElement("div");
                group.className = "vs-layout-options";
                group.setAttribute("role", "group");
                group.setAttribute("aria-label", picker.getAttribute("aria-label"));
                for (const option of picker.options) {
                    const item = document.createElement("button");
                    item.type = "button";
                    item.className = "vs-tree-menu-action";
                    item.setAttribute("role", "menuitemradio");
                    item.setAttribute("aria-checked", String(option.selected));
                    item.textContent = option.text;
                    item.addEventListener("click", () => {
                        menu.open = false;
                        picker.value = option.value;
                        syncListLayout(document, picker);
                    });
                    group.append(item);
                }
                popup.prepend(group);
            }
            if (menu.open && menu.isConnected) {
                fitColumnPopup(menu);
            } else if (popup.hasAttribute("popover")) {
                popup.hidePopover();
                popup.removeAttribute("popover");
            }
            return;
        }
        if (!menu.matches("details.vs-window-menu")) return;
        const trigger = document.querySelector("#workspace-tabs .vs-tab-actions");
        if (trigger?.getAttribute("aria-controls") === menu.id) {
            trigger.setAttribute("aria-expanded", String(menu.open));
        }
        if (!menu.open) return;
        for (const item of menu.querySelectorAll("[role='menuitem']")) {
            const action = item.dataset.shortcutAction ||
                item.dataset.menuShortcut || item.dataset.openToolbarPopup;
            const definition = shortcutDefinitions.find(entry => entry.action === action);
            if (definition) item.dataset.shortcut = definition.shortcut;
        }
    }, true);

    let workspaceStickyFrame = null;
    let focusSearchAfterSwap = false;
    const workspaceResizeObserver = (
        typeof ResizeObserver === "function" ?
            new ResizeObserver(syncWorkspaceStickyOffsets) : null);
    let observedSidebar = null;
    let sidebarWidthTimer = null;
    const sidebarResizeObserver = (
        typeof ResizeObserver === "function" ?
            new ResizeObserver(function (entries) {
                if (entries.some(entry => entry.target === observedSidebar)) {
                    captureSidebarWidth(true);
                    sizeChatInput(observedSidebar.querySelector(".vs-chat-message-input"));
                }
            }) : null);
    let surflyPromise = null;

    // Field IDs include the tab and record. Only carry the selection
    // across a reload, never overwrite the newly rendered field value.
    const reloadFocusKey = "cassini.focus";
    const reloadScrollKey = "cassini.fieldScroll";

    function fieldScrollPositions() {
        const positions = [];
        for (const area of document.querySelectorAll(
                ".vs-x2many-content, [data-document-markdown], " +
                "iframe.vs-document-content:not([data-loading-preview])")) {
            const field = area.closest(".vs-field[id]");
            if (!field || !isVisible(area)) continue;
            const frame = area instanceof HTMLIFrameElement;
            const scroller = frame ? area.contentDocument?.scrollingElement : area;
            if (!scroller || !(scroller.scrollTop || scroller.scrollLeft)) continue;
            positions.push({
                id: field.id, src: frame ? area.src : null,
                left: scroller.scrollLeft, top: scroller.scrollTop,
            });
        }
        const screen = document.querySelector("#active-panel > .vs-screen[data-view='form']");
        const main = screen?.closest(".vs-main");
        if (main && (main.scrollTop || main.scrollLeft)) {
            positions.push({
                id: screen.id, record: screen.querySelector(mainForm)?.dataset.recordKey,
                left: main.scrollLeft, top: main.scrollTop,
            });
        }
        return positions;
    }

    function restoreFieldScroll(positions) {
        for (const {id, record, src, left, top} of positions) {
            const field = document.getElementById(id);
            if (!field) continue;
            const offset = {left, top, behavior: "instant"};
            if (record != null) {
                if (field.querySelector(mainForm)?.dataset.recordKey === record) {
                    field.closest(".vs-main")?.scrollTo(offset);
                }
                continue;
            }
            if (!src) {
                field.querySelector(".vs-x2many-content, [data-document-markdown]")?.scrollTo(offset);
                continue;
            }
            const frame = field.querySelector("iframe.vs-document-content");
            if (frame?.src !== src) continue;
            const restore = () => frame.contentDocument?.scrollingElement?.scrollTo(offset);
            if (frame.contentDocument?.readyState === "complete" &&
                    frame.contentDocument.URL !== "about:blank") restore();
            else frame.addEventListener("load", restore, {once: true});
        }
    }

    // A browser may restore a frozen document without a server request.
    // Revalidate the tab against the current session, not a shared action.
    listen(window, "pageshow", event => {
        if (!event.persisted) return;
        const app = document.getElementById("cassini");
        if (!app) return;
        const active = app.querySelector("#workspace-tabs .vs-tab-active .vs-tab-title");
        window.location.replace(active?.getAttribute("hx-post") || app.dataset.shellUrl);
    });
    listen(window, "pagehide", function () {
        const field = document.activeElement;
        try {
            sessionStorage.setItem(reloadScrollKey, JSON.stringify(fieldScrollPositions()));
            const panel = document.getElementById("workspace")?.dataset.compactPanel;
            if (compactLayout.matches && panel) {
                sessionStorage.setItem("cassini.compactPanel", panel);
            } else {
                sessionStorage.removeItem("cassini.compactPanel");
            }
            if (!field?.id || !field.matches("input, textarea, select") ||
                    !field.closest(".vs-form")) {
                sessionStorage.removeItem(reloadFocusKey);
                return;
            }
            sessionStorage.setItem(reloadFocusKey, JSON.stringify({
                id: field.id,
                start: field.selectionStart,
                end: field.selectionEnd,
                direction: field.selectionDirection,
            }));
        } catch {
            // Browser storage may be disabled.
        }
    });

    function restoreReloadFocus() {
        let saved;
        try {
            const positions = JSON.parse(sessionStorage.getItem(reloadScrollKey));
            sessionStorage.removeItem(reloadScrollKey);
            if (positions && performance.getEntriesByType("navigation")[0]?.type === "reload") {
                restoreFieldScroll(positions);
            }
            saved = JSON.parse(sessionStorage.getItem(reloadFocusKey));
            sessionStorage.removeItem(reloadFocusKey);
        } catch {
            return;
        }
        if (!saved ||
                performance.getEntriesByType("navigation")[0]?.type !== "reload") {
            return;
        }
        focusRenderedField(saved);
    }

    function focusRenderedField(saved) {
        const field = document.getElementById(saved.id);
        if (!field || field.disabled || field.readOnly) {
            return;
        }
        if (field.matches("[data-numeric-editor]")) {
            const display = field.closest("[data-numeric-widget]")
                ?.querySelector("[data-numeric-display]");
            if (isVisible(display)) activateNumericEditor(display);
        } else if (isVisible(field)) {
            field.focus({preventScroll: true});
            if (field.selectionStart != null && saved.start != null) {
                field.setSelectionRange(saved.start, saved.end, saved.direction);
            }
        }
        if (document.activeElement === field) {
            field.closest(".vs-screen")?.setAttribute("data-initial-focus", "false");
        }
    }

    function rememberFocus() {
        const element = document.activeElement;
        if (!element || !element.id) {
            focusState.id = null;
            focusState.start = null;
            focusState.end = null;
            focusState.value = null;
            focusState.checked = null;
            focusState.selectedValues = null;
            return;
        }
        focusState.treeCell = element.closest(".vs-row .vs-field")?.closest("td");
        focusState.id = element.id;
        focusState.start = element.selectionStart;
        focusState.end = element.selectionEnd;
        focusState.value = "value" in element ? element.value : null;
        focusState.checked = "checked" in element ? element.checked : null;
        focusState.selectedValues = (
            element instanceof HTMLSelectElement && element.multiple ?
                Array.from(element.selectedOptions, option => option.value) :
                null);
    }

    function restoreFocus() {
        if (!focusState.id) {
            return false;
        }
        const active = document.activeElement;
        if (active && active !== document.body && active.isConnected &&
                active.id !== focusState.id) {
            return false;
        }
        const element = document.getElementById(focusState.id);
        const cell = focusState.treeCell;
        if (cell?.isConnected && (!element || element.disabled || !isVisible(element))) {
            const controls = editableControls(cell.parentElement);
            const next = controls.find(input => input.closest("td").cellIndex > cell.cellIndex);
            const target = next || controls.at(-1);
            target?.focus({preventScroll: true});
            return Boolean(target);
        }
        if (!element) {
            return false;
        }
        if (focusState.selectedValues !== null &&
                element instanceof HTMLSelectElement && element.multiple) {
            const selected = new Set(focusState.selectedValues);
            for (const option of element.options) {
                option.selected = selected.has(option.value);
            }
        } else if (focusState.value !== null && "value" in element) {
            element.value = focusState.value;
        }
        if (focusState.checked !== null && "checked" in element) {
            element.checked = focusState.checked;
        }
        element.focus({preventScroll: true});
        if (element.setSelectionRange &&
                focusState.start !== null && focusState.end !== null) {
            element.setSelectionRange(focusState.start, focusState.end);
        }
        return true;
    }

    function isVisible(element) {
        return Boolean(element && element.getClientRects().length &&
            getComputedStyle(element).visibility !== "hidden");
    }

    function x2manyFocusSelector(trigger) {
        if (trigger?.matches?.(
                "[data-x2many-inline-new], [data-editable-tree-new]")) {
            return trigger.getAttribute("hx-target");
        }
        return null;
    }

    function editableControls(container) {
        return Array.from(container?.querySelectorAll(
            ".vs-field input, .vs-field select, .vs-field textarea") || [])
            .filter(element => !element.disabled && !element.readOnly &&
                element.type !== "hidden" && element.tabIndex !== -1 &&
                isVisible(element));
    }

    function moveEditableRow(event) {
        if (event.defaultPrevented || event.isComposing || event.shiftKey ||
                event.ctrlKey || event.altKey || event.metaKey ||
                !["ArrowUp", "ArrowDown"].includes(event.key)) return;
        const input = event.target;
        if (!input.matches?.("input, select:not([multiple])") &&
                !(input.matches?.("textarea") &&
                    input.closest("table")?.dataset.rowsExpanded === "false")) return;
        const cell = input.closest("td");
        const row = cell?.parentElement;
        if (!row?.matches(".vs-row") ||
                !row.closest(".vs-table-wrap")?.matches("[data-editable-tree='true']") ||
                !cell.querySelector(".vs-field") ||
                isVisible(input.closest("[data-relation-widget]")
                    ?.querySelector(".vs-relation-completion"))) return;
        event.preventDefault();
        const step = event.key === "ArrowUp" ?
            "previousElementSibling" : "nextElementSibling";
        for (let next = row[step]; next; next = next[step]) {
            if (!next.matches(".vs-row:not(.vs-x2many-row-deleted)") ||
                    !isVisible(next)) continue;
            const target = editableControls(next.cells[cell.cellIndex])[0] ||
                editableControls(next)[0];
            if (!target) continue;
            if (!target.matches("[data-numeric-display]")) {
                target.focus({preventScroll: true});
            } else {
                activateNumericEditor(target);
            }
            document.activeElement.scrollIntoView({block: "nearest", inline: "nearest"});
            selectTreeRow(next, event, 100);
            return;
        }
    }

    function focusNewX2ManyRow(selector) {
        if (!selector) {
            return;
        }
        window.requestAnimationFrame(function () {
            const relation = document.querySelector(selector);
            const row = relation?.querySelector(
                ".vs-x2many-row-current");
            const controls = editableControls(row);
            const control = controls.find(
                element => element.autofocus) || controls[0];
            control?.focus({preventScroll: true});
        });
    }

    function focusInitialForm(forceModal=false) {
        // A dialog without a screen (e.g. Translate) can cover the form
        // while its delayed focus retries are still pending.
        const modal = Array.from(document.querySelectorAll(
            ".vs-modal-backdrop")).filter(isVisible).at(-1);
        const modalScreen = modal && Array.from(modal.querySelectorAll(
            forceModal ? ".vs-screen" : ".vs-screen[data-initial-focus='true']"))
            .filter(isVisible).pop();
        if ((forceModal || modal) && !modalScreen) {
            return;
        }
        const screen = modalScreen || document.querySelector(
            "#active-panel .vs-screen[data-initial-focus='true']");
        const form = screen?.querySelector(".vs-form");
        if (!form || !isVisible(form)) {
            screen?.setAttribute("data-initial-focus", "false");
            return;
        }
        screen.dataset.initialFocus = "false";
        // Browsing an existing record should not summon the soft keyboard.
        if (!modalScreen && compactLayout.matches && !form.dataset.newRecord) return;
        if (!modalScreen && document.activeElement?.matches(
                "input, textarea, select, [contenteditable=true]")) {
            return;
        }
        // The user may already be editing by the time initial focus runs.
        if (modalScreen && form.contains(document.activeElement)) {
            return;
        }
        const controls = Array.from(form.querySelectorAll(
            "input, select, textarea")).filter(element =>
                isVisible(element) && !element.disabled &&
                !element.readOnly && element.type !== "hidden" &&
                element.tabIndex !== -1);
        controls.sort(function (left, right) {
            const leftTab = left.hasAttribute("tabindex");
            const rightTab = right.hasAttribute("tabindex");
            if (leftTab && rightTab) {
                return left.tabIndex - right.tabIndex;
            }
            return leftTab ? -1 : rightTab ? 1 : 0;
        });
        const cursor = form.dataset.formCursor;
        const cursorField = cursor ? form.querySelector(
            ".vs-field[data-field=\"" + CSS.escape(cursor) + "\"]") : null;
        let control = cursorField ? controls.find(
            element => cursorField.contains(element)) : null;
        control = control || controls.find(
            element => element.autofocus) || controls[0];
        control?.focus({preventScroll: true});
    }

    let initialFocusTimer;
    function scheduleInitialFormFocus() {
        if (initialFocusTimer) return;
        initialFocusTimer = window.setTimeout(() => {
            initialFocusTimer = null;
            focusInitialForm();
        }, 50);
    }

    const initialFormFocusObserver = (
        typeof MutationObserver === "function" ?
            new MutationObserver(function () {
                if (document.querySelector(
                        ".vs-screen[data-initial-focus='true']")) {
                    scheduleInitialFormFocus();
                }
            }) : null);
    initialFormFocusObserver?.observe(
        document.documentElement, {childList: true, subtree: true});
    scheduleInitialFormFocus();

    function padTemporal(value, length=2) {
        return String(value).padStart(length, "0");
    }

    function temporalFormat(date, format) {
        const hour = date.getHours();
        const replacements = {
            "%Y": padTemporal(date.getFullYear(), 4),
            "%y": padTemporal(date.getFullYear() % 100),
            "%m": padTemporal(date.getMonth() + 1),
            "%d": padTemporal(date.getDate()),
            "%H": padTemporal(hour),
            "%I": padTemporal((hour % 12) || 12),
            "%M": padTemporal(date.getMinutes()),
            "%S": padTemporal(date.getSeconds()),
            "%p": hour < 12 ? "AM" : "PM",
            "%x": date.toLocaleDateString(),
            "%X": date.toLocaleTimeString(),
            "%%": "%",
        };
        return String(format || "").replace(
            /%%|%[YymdHIMSpxX]/g, token => replacements[token] ?? token);
    }

    function temporalParse(input) {
        const value = input.value.trim();
        if (!value) {
            return null;
        }
        let format = input.dataset.temporalFormat || "";
        if (/^\d{4}-\d{2}-\d{2}/.test(value)) {
            format = "%Y-%m-%d %H:%M:%S";
        }
        // Like Sao's Moment parser, consume components in locale order.
        // Missing leading calendar components come from today, trailing
        // ones start at January / day one. Omitted clock parts are zero.
        const now = new Date();
        const parts = {H: 0, M: 0, S: 0};
        let rest = value.replace(/^(\d{4}-\d{2}-\d{2})T/, "$1 ");
        let meridiem;
        for (const token of format.match(/%[YymdHIMSp]/g) || []) {
            if (!rest) {
                break;
            }
            const pattern = token === "%Y" ? /^\d{1,4}/ :
                token === "%p" ? /^(AM|PM)/i : /^\d{1,2}/;
            const raw = rest.match(pattern)?.[0];
            if (!raw) {
                return null;
            }
            rest = rest.slice(raw.length).replace(/^[./:\s,-]+/, "");
            if (token === "%p") {
                meridiem = raw.toUpperCase();
            } else if (token === "%y" || (token === "%Y" && raw.length === 2)) {
                parts.Y = Number(raw) + (Number(raw) > 68 ? 1900 : 2000);
            } else {
                parts[token[1]] = Number(raw);
            }
        }
        if (rest) {
            return null;
        }
        parts.d ??= parts.Y == null && parts.m == null ? now.getDate() : 1;
        parts.m ??= parts.Y == null ? now.getMonth() + 1 : 1;
        parts.Y ??= now.getFullYear();
        if (parts.I != null) {
            parts.H = meridiem ? parts.I % 12 + (meridiem === "PM" ? 12 : 0) :
                parts.I;
        }
        if (parts.m < 1 || parts.m > 12 || parts.d < 1 ||
                parts.H < 0 || parts.H > 23 || parts.M < 0 ||
                parts.M > 59 || parts.S < 0 || parts.S > 59) {
            return null;
        }
        const result = new Date(0);
        result.setHours(0, 0, 0, 0);
        result.setFullYear(parts.Y, parts.m - 1, parts.d);
        result.setHours(parts.H, parts.M, parts.S, 0);
        if (Number.isNaN(result.getTime()) ||
                result.getFullYear() !== parts.Y ||
                result.getMonth() !== parts.m - 1 ||
                result.getDate() !== parts.d) {
            return null;
        }
        return result;
    }

    function temporalISO(date, kind) {
        const datePart = [
            padTemporal(date.getFullYear(), 4),
            padTemporal(date.getMonth() + 1),
            padTemporal(date.getDate()),
        ].join("-");
        const timePart = [
            padTemporal(date.getHours()),
            padTemporal(date.getMinutes()),
            padTemporal(date.getSeconds()),
        ].join(":");
        if (kind === "date") {
            return datePart;
        }
        if (kind === "time") {
            return timePart;
        }
        return datePart + "T" + timePart;
    }

    // Native date/time inputs build expensive browser controls, even when
    // transparent. Activate a tree picker before the pointer clicks it.
    function activateTemporalPicker(event) {
        const picker = event.target;
        const kind = picker.dataset?.temporalPickerInput;
        if (!kind) return;
        if (picker.type === "button") picker.type = kind;
        if (event.type === "pointerdown" && (kind === "date" || kind === "datetime-local")) {
            // Native calendars anchor to the input's left edge. Extend it
            // inside the clipped icon only as far as the viewport requires.
            const icon = picker.parentElement.getBoundingClientRect();
            const calendarWidth = kind === "date" ? 288 : 448;
            const left = Math.max(0, document.documentElement.clientWidth - calendarWidth);
            picker.style.width = Math.max(icon.width, icon.right - left) + "px";
        }
    }
    listen(document, "pointerover", activateTemporalPicker, true);
    listen(document, "pointerdown", activateTemporalPicker, true);

    function setTemporalValue(input, date) {
        input.value = date ? temporalFormat(date, input.dataset.temporalFormat) : "";
        input.dataset.temporalValue = date ? temporalISO(
            date, input.dataset.temporalKind) : "";
        const picker = input.closest("[data-temporal-widget]")
            ?.querySelector("[data-temporal-picker-input]");
        if (picker) {
            picker.value = input.dataset.temporalValue;
        }
    }

    function adjustTemporal(date, unit, amount) {
        const result = new Date(date.getTime());
        if (unit === "month" || unit === "year") {
            const day = result.getDate();
            result.setDate(1);
            if (unit === "month") {
                result.setMonth(result.getMonth() + amount);
            } else {
                result.setFullYear(result.getFullYear() + amount);
            }
            const lastDay = new Date(
                result.getFullYear(), result.getMonth() + 1, 0).getDate();
            result.setDate(Math.min(day, lastDay));
            return result;
        }
        if (unit === "day" || unit === "week") {
            result.setDate(result.getDate() + amount * (unit === "week" ? 7 : 1));
            return result;
        }
        const milliseconds = {
            second: 1000,
            minute: 60 * 1000,
            hour: 60 * 60 * 1000,
        }[unit];
        return new Date(result.getTime() + amount * milliseconds);
    }

    function prepareFocusedPreservation(event) {
        if (event.detail.requestConfig?.headers?.["X-Cassini-Refresh"] === "draft" ||
                event.detail.requestConfig?.path?.includes("/undo-draft/")) {
            event.detail.serverResponse = event.detail.serverResponse
                .replaceAll(' autofocus="autofocus"', '')
                .replaceAll(' hx-preserve="true"', '');
        }
        if (event.detail.requestConfig?.headers?.["X-Cassini-Refresh"] === "idle") {
            if (document.activeElement?.matches(editing)) {
                event.detail.target.dataset.refreshDeferred = "true";
                event.detail.shouldSwap = false;
                return;
            }
            event.detail.serverResponse = event.detail.serverResponse
                .replaceAll(' autofocus="autofocus"', '')
                .replaceAll(' hx-preserve="true"', '');
        }
        rememberFocus();
        const requestElement = event.detail?.requestConfig?.elt;
        if (requestElement?.matches("[data-chat-form]") &&
                focusState.id === "message") {
            focusState.value = "";
            focusState.start = 0;
            focusState.end = 0;
        }
        const active = document.activeElement;
        const response = event.detail && event.detail.serverResponse;
        const submittedSearch = requestElement?.matches(".vs-search-form") &&
            active?.matches("[data-search-autocomplete]") &&
            active.form === requestElement &&
            active.value === event.detail.requestConfig.parameters.query;
        if (!response || (!submittedSearch && !response.includes("hx-preserve"))) {
            return;
        }
        const template = document.createElement("template");
        template.innerHTML = response;
        // Apply expanded labels in both preserved searches and relation dialogs.
        if (submittedSearch) {
            const incoming = template.content.getElementById(active.id);
            if (incoming && incoming.value !== active.value) {
                active.defaultValue = active.value = incoming.value;
                focusState.value = incoming.value;
                focusState.start = focusState.end = incoming.value.length;
            }
        }
        let index = 0;
        for (const incoming of template.content.querySelectorAll(
                "[hx-preserve][id]")) {
            const element = document.getElementById(incoming.id);
            if (!element) {
                continue;
            }
            if (element === active && element.matches("[data-record-editor]") &&
                    requestElement?.dataset.shortcutAction === "save" &&
                    element.value === element.dataset.serverValue) {
                // A write may clear or normalize the submitted value. Restore
                // focus on the new editor without restoring the old value.
                focusState.value = null;
            } else if (element === active && element.disabled === incoming.disabled) {
                // Tab can reach the other half of a datetime before the
                // response arrives. Keep any input already typed there.
                if (event.detail.requestConfig?.parameters?.temporal_part &&
                        element.matches("[data-temporal-input]") &&
                        element.value === element.defaultValue) {
                    // Preserve Tab's full selection even if the input was empty.
                    if (focusState.start === 0 && focusState.end === element.value.length) {
                        focusState.end = incoming.value.length;
                    }
                    element.defaultValue = element.value = incoming.value;
                    element.dataset.temporalValue = incoming.dataset.temporalValue;
                    focusState.value = incoming.value;
                }
                continue;
            }
            element.id = "vs-replaced-" + Date.now() + "-" + index;
            index += 1;
        }
    }

    const darkMode = matchMedia("(prefers-color-scheme: dark)");
    listen(darkMode, "change", () => syncShellState());
    const compactLayout = window.matchMedia("(max-width: 991px)");

    // Keep the desktop sidebar mounted. A new workspace starts on its
    // active tab, so opening a menu action needs no second request.
    function showCompactPanel(panel) {
        const workspace = document.getElementById("workspace");
        if (!workspace) return;
        workspace.dataset.compactPanel = panel;
        syncShellState();
        syncWorkspaceStickyOffsets();
        if (panel === "none") {
            scheduleInitialFormFocus();
        }
    }

    function initializeCompactLayout(reload = false) {
        const workspace = document.getElementById("workspace");
        if (!workspace) return;
        delete workspace.dataset.compactPanel;
        if (reload && compactLayout.matches) {
            try {
                const panel = sessionStorage.getItem("cassini.compactPanel");
                sessionStorage.removeItem("cassini.compactPanel");
                if (panel) workspace.dataset.compactPanel = panel;
            } catch {
                // Storage is optional. Default to the active tab.
            }
        }
    }

    function syncAutoLockLayout() {
        const app = document.getElementById("cassini");
        const workspace = document.getElementById("workspace");
        if (!app || !workspace ||
                workspace.dataset.compact === String(compactLayout.matches)) return;
        const url = compactLayout.matches ? app.dataset.compactUrl : app.dataset.desktopUrl;
        window.htmx.ajax("POST", url, {
            source: app, target: "#workspace", swap: "outerHTML",
        }).then(() => {
            if (compactLayout.matches !== (url === app.dataset.compactUrl)) {
                syncAutoLockLayout();
            }
        });
    }

    listen(compactLayout, "change", () => {
        syncAutoLockLayout();
        rowPress?.cancel();
        rowPress = null;
        if (rowTools) closeTools(rowTools.previousElementSibling);
        initializeCompactLayout();
        syncShellState();
    });

    let expandedSearchTab = resuming?.expandedSearchTab;
    function revealSearch(input) {
        const screen = input.closest(".vs-screen");
        if (compactLayout.matches && screen) {
            expandedSearchTab = screen.dataset.tab;
            screen.querySelector(".vs-mobile-search")?.setAttribute("aria-expanded", "true");
        }
        input.focus({preventScroll: true});
    }

    function closeTools(toggle) {
        toggle.setAttribute("aria-expanded", "false");
        const tools = toggle.nextElementSibling;
        if (tools === rowTools) rowTools = null;
        tools.querySelector(".vs-row-switch")?.remove();
        tools.classList.remove("vs-row-tools", "vs-open-up");
        tools.style.removeProperty("--press-y");
        for (const popup of tools.querySelectorAll("details[open]")) {
            popup.open = false;
        }
    }

    let rowPress, rowTools;

    async function openRowTools(press) {
        const {row, y} = press;
        const screen = row.closest(".vs-screen");
        const heading = screen.querySelector(".vs-window-heading");
        const selected = heading.dataset.currentRecord === row.dataset.record &&
            heading.dataset.selectedCount === "1";
        window.clearTimeout(rowClickTimer);
        rowClickTimer = null;
        if (row.matches(".vs-row")) markTreeRowSelected(row, press, false);
        if (!selected) {
            // The selection response supplies record-specific actions and badges.
            await window.htmx.ajax("POST", row.dataset.rowSelectUrl, {
                source: row,
                target: heading,
                swap: "outerHTML",
            });
        }
        if (rowPress !== press || !screen.isConnected || !compactLayout.matches ||
                screen.querySelector(".vs-window-heading")?.dataset.currentRecord !==
                    row.dataset.record) return;
        const toggle = screen.querySelector(".vs-mobile-tools");
        const tools = toggle.nextElementSibling;
        rowTools = tools;
        const switchView = screen.querySelector(
            '.vs-toolbar-actions [data-shortcut-action="switch"]');
        const shortcut = document.createElement("button");
        shortcut.type = "button";
        shortcut.className = "vs-icon-button vs-row-switch";
        shortcut.title = switchView.title;
        shortcut.dataset.toolLabel = switchView.title;
        shortcut.setAttribute("aria-label", switchView.title);
        shortcut.disabled = switchView.disabled;
        shortcut.append(switchView.firstElementChild.cloneNode(true));
        shortcut.addEventListener("click", () => switchView.click());
        tools.prepend(shortcut);
        tools.classList.add("vs-row-tools");
        tools.style.setProperty("--press-y", y + "px");
        tools.classList.toggle("vs-open-up", y > innerHeight / 2);
        toggle.setAttribute("aria-expanded", "true");
    }

    listen(document, "pointerdown", event => {
        rowPress?.cancel();
        rowPress = null;
        if (!compactLayout.matches) return;
        if (rowTools && !rowTools.contains(event.target) &&
                !event.target.closest(".vs-mobile-tools")) {
            closeTools(rowTools.previousElementSibling);
        }
        if (!event.isPrimary || event.button !== 0 ||
                event.target.closest("[contenteditable], [draggable=true], .vs-calendar-resize")) return;
        const card = event.target.closest(".vs-calendar-event");
        const row = card || treeRowFromEvent(event, false);
        if (card) {
            if (!card.dataset.dropUrl && !card.dataset.rowSelectUrl) return;
        } else if (row?.dataset.rowSelectionKind !== "screen" ||
                event.target.closest(".vs-field") || !row.closest('.vs-active-panel > .vs-screen[data-view="tree"]')) return;
        const controller = new AbortController();
        const signal = controller.signal;
        const press = rowPress = {
            row, y: event.clientY,
            cancel() {
                clearTimeout(timer);
                row.classList.remove("vs-pressing", "vs-calendar-held");
                controller.abort();
                if (!press.consumeClick) rowPress = null;
            },
        };
        if (event.pointerType !== "mouse") row.classList.add("vs-pressing");
        const timer = setTimeout(() => {
            if (!row.isConnected || !compactLayout.matches) return;
            press.held = true;
            press.consumeClick = true;
            if (card) card.classList.add("vs-calendar-held");
            else openRowTools(press);
        }, 450);
        if (card?.dataset.dropUrl && event.pointerType === "touch") {
            // Keep native scrolling until the hold has armed a drag.
            card.addEventListener("touchmove", move => {
                if (press.held && move.cancelable) move.preventDefault();
            }, {signal, passive: false});
        }
        document.addEventListener("pointermove", move => {
            if (move.pointerId !== event.pointerId) return;
            if (Math.hypot(move.clientX - event.clientX, move.clientY - press.y) > 10) {
                if (card) {
                    press.moved = true;
                    press.consumeClick = true;
                    if (press.held) return;
                }
                press.cancel();
            }
        }, {signal, passive: true});
        document.addEventListener("pointerup", up => {
            if (up.pointerId !== event.pointerId) return;
            press.cancel();
            if (card?.dataset.rowSelectUrl && press.held && !press.moved &&
                    card.closest('.vs-active-panel > .vs-screen[data-view="calendar"]')) {
                openRowTools(press);
            }
        }, {signal});
        document.addEventListener("pointercancel", press.cancel, {signal});
    }, true);

    listen(document, "contextmenu", event => {
        if (rowPress?.row.contains(event.target) &&
                (rowPress.held || rowPress.row.classList.contains("vs-pressing"))) {
            event.preventDefault();
        }
    });

    listen(document, "scroll", event => {
        if ((!rowPress && !rowTools) || rowTools?.contains(event.target)) return;
        rowPress?.cancel();
        rowPress = null;
        if (rowTools) closeTools(rowTools.previousElementSibling);
    }, true);

    listen(document, "click", event => {
        if (!compactLayout.matches) return;
        if (rowPress?.consumeClick && rowPress.row.contains(event.target)) {
            // Releasing the finger may click before the selection reply arrives.
            rowPress.consumeClick = false;
            event.preventDefault();
            event.stopImmediatePropagation();
            return;
        }
        const card = event.target.closest(".vs-calendar-event");
        if (card && !event.target.closest("button, a, input, select, textarea")) {
            card.querySelector(".vs-link-button")?.click();
            return;
        }
        const search = event.target.closest(".vs-relation-search");
        if (search) {
            const expand = search.getAttribute("aria-expanded") !== "true";
            search.setAttribute("aria-expanded", String(expand));
            if (expand) document.getElementById(search.getAttribute("aria-controls"))?.focus();
        }
        const toggle = event.target.closest(".vs-mobile-tools");
        const open = document.querySelector('.vs-mobile-tools[aria-expanded="true"]');
        if (open && (!event.target.closest(".vs-toolbar-secondary") ||
                event.target.closest(".vs-popup-item, .vs-resource-button"))) {
            closeTools(open);
        }
        if (toggle && toggle !== open) toggle.setAttribute("aria-expanded", "true");
    }, true);

    // Shortcuts and the window menu can open a nested popup directly.
    listen(document, "toggle", event => {
        if (compactLayout.matches && event.target.open &&
                event.target.matches(".vs-toolbar-secondary > details")) {
            event.target.parentElement.previousElementSibling.setAttribute(
                "aria-expanded", "true");
        }
    }, true);

    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const mainForm = ":scope > .vs-form, :scope > .vs-window-content > .vs-form";

    function slideForm(form, from, to = 0) {
        if (!reducedMotion.matches && from !== to) {
            return form.animate([
                {translate: from + "px"}, {translate: to + "px"},
            ], {duration: 190, easing: "ease-out", fill: to ? "forwards" : "none"});
        }
    }

    function navigateBySwipe(screen, form, button, distance, width) {
        // Use the ordinary neighbour request, including the unsaved changes dialog.
        const side = Math.sign(distance);
        let requested = false;
        function start(event) {
            requested = true;
            const offset = distance + (side * width - distance) * .35;
            const outgoing = slideForm(form, distance, offset);
            event.detail.xhr.addEventListener("loadend", () => {
                const next = document.getElementById(screen.id)?.querySelector(
                    form.matches(".vs-x2many-form") ? ".vs-x2many-form" : mainForm);
                if (next === form && outgoing) {
                    outgoing.reverse();
                } else if (next && next.dataset.recordKey !== form.dataset.recordKey) {
                    slideForm(next, -offset);
                }
            }, {once: true});
        }
        button.addEventListener("htmx:beforeRequest", start, {once: true});
        button.click();
        button.removeEventListener("htmx:beforeRequest", start);
        if (!requested) slideForm(form, distance);
    }

    const swipeForms = new WeakMap();
    // Inertia continues on the replacement form after the HTMX swap.
    let wheelMomentum;

    function bindRecordSwipe(screen, form) {
        const bound = swipeForms.get(screen);
        if (bound?.form === form) return;
        if (bound) screen.removeEventListener("wheel", bound.wheel);
        swipeForms.set(screen, {form, wheel});
        let drag;
        let wheelTimer;
        const embedded = form.matches(".vs-x2many-form");

        function begin(event) {
            if (!compactLayout.matches || event.target.closest(".vs-form") !== form ||
                    (document.querySelector(".vs-modal-backdrop") &&
                    !form.closest(".vs-modal-backdrop")) ||
                    !window.getSelection().isCollapsed || event.target.closest(
                        "[contenteditable], [draggable=true], .vs-table-wrap, " +
                        ".vs-x2many-menu, .vs-local-tabs, .vs-code-widget, .vs-popup-menu, " +
                        ".vs-pane-handle")) return;
            // Keep nested scroll surfaces native, including at either end.
            for (let node = event.target; node !== form; node = node.parentElement) {
                if (node.scrollWidth > node.clientWidth &&
                        (node.matches("input, textarea") ||
                        /auto|scroll/.test(getComputedStyle(node).overflowX))) return;
            }
            const previous = screen.querySelector(embedded
                ? '[data-x2many-action="previous"]:enabled'
                : '.vs-toolbar-actions [data-shortcut-action="previous"]:enabled');
            const next = screen.querySelector(embedded
                ? '[data-x2many-action="next"]:enabled'
                : '.vs-toolbar-actions [data-shortcut-action="next"]:enabled');
            if (!previous && !next) return;
            const width = form.clientWidth;
            drag = {previous, next, width, limit: Math.min(90, width * .22), distance: 0};
        }

        function move(dx) {
            drag.button = dx < 0 ? drag.next : drag.previous;
            drag.distance = drag.button ? dx : dx * .14;
            if (!reducedMotion.matches) form.style.translate = drag.distance + "px";
        }

        function finish(commit = false) {
            if (!drag) return;
            clearTimeout(wheelTimer);
            const {distance, button, width, limit} = drag;
            drag = null;
            form.style.removeProperty("translate");
            if (commit && compactLayout.matches && form.isConnected &&
                    button?.isConnected && !button.disabled &&
                    Math.abs(distance) >= limit) {
                navigateBySwipe(screen, form, button, distance, width);
            } else {
                slideForm(form, distance);
            }
        }

        // Firefox responsive mode delivers trackpad gestures as wheel deltas.
        // Consume one horizontal burst, leaving vertical scrolling and zoom alone.
        function wheel(event) {
            if (!compactLayout.matches || event.ctrlKey || event.metaKey ||
                    drag?.start || !event.deltaX ||
                    Math.abs(event.deltaX) < Math.abs(event.deltaY) * 1.4) return;
            // The form can slide out from under the pointer. Continue on its
            // stationary background, but never start there or over the toolbar.
            const inside = form.contains(event.target);
            if (!inside && event.target !== screen && event.target !== form.parentElement) return;
            const direction = Math.sign(event.deltaX);
            const now = performance.now();
            if (wheelMomentum?.screen === screen.id &&
                    wheelMomentum.direction === direction && now - wheelMomentum.time < 180) {
                wheelMomentum.time = now;
                event.preventDefault();
                return;
            }
            if (!drag && inside) begin(event);
            if (!drag) return;
            event.preventDefault();
            clearTimeout(wheelTimer);
            const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16 :
                event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? drag.width : 1;
            const {limit} = drag;
            const dx = (drag.dx || 0) - event.deltaX * unit;
            drag.dx = dx;
            move(Math.max(-limit, Math.min(limit, dx)));
            if (Math.abs(dx) >= limit) {
                wheelMomentum = {screen: screen.id, direction, time: now};
                finish(true);
            } else {
                wheelTimer = setTimeout(finish, 150);
            }
        }
        screen.addEventListener("wheel", wheel, {passive: false});

        form.addEventListener("touchstart", event => {
            finish();
            if (event.touches.length > 2 ||
                    event.target.closest("textarea, select, button, a")) return;
            const input = event.target.closest("input");
            // Only borrow quick swipes from unfocused, single-line text.
            // begin() already leaves overflowing text to the browser.
            if (input && (input === document.activeElement ||
                    !["text", "search", "tel", "url", "email"].includes(input.type))) return;
            begin(event);
            if (drag) {
                drag.start = Array.from(event.touches);
                if (input) drag.inputStart = event.timeStamp;
            }
        }, {passive: true});

        form.addEventListener("touchmove", event => {
            if (!drag?.start) return;
            if (!event.cancelable || event.touches.length !== drag.start.length) return finish();
            let dx = event.touches[0].clientX - drag.start[0].clientX;
            let dy = event.touches[0].clientY - drag.start[0].clientY;
            if (drag.start.length === 2) {
                // Only parallel motion is a swipe. Leave pinch zoom to the browser.
                const dx2 = event.touches[1].clientX - drag.start[1].clientX;
                const dy2 = event.touches[1].clientY - drag.start[1].clientY;
                if (Math.hypot(dx - dx2, dy - dy2) > 24) return finish();
                if (dx * dx2 <= 0) return;
                dx = (dx + dx2) / 2;
                dy = (dy + dy2) / 2;
            }
            if (!drag.horizontal) {
                // Leave long presses and cursor/selection movement native.
                if (drag.inputStart !== undefined &&
                        (event.timeStamp - drag.inputStart >= 350 ||
                        event.target === document.activeElement ||
                        !window.getSelection().isCollapsed)) return finish();
                if (Math.max(Math.abs(dx), Math.abs(dy)) < 8) return;
                if (Math.abs(dx) < Math.abs(dy) * 1.4) return finish();
                drag.horizontal = true;
            }
            event.preventDefault();
            move(dx);
        }, {passive: false});
        form.addEventListener("touchend", () => finish(true));
        form.addEventListener("touchcancel", () => finish());
    }

    // Intercept only the active window on compact screens, before HTMX
    // reactivates the tab. The menu stays in the toolbar across row swaps.
    listen(document, "click", event => {
        if (!compactLayout.matches) return;
        const button = event.target.closest(
            "#workspace-tabs .vs-tab-active :is(.vs-tab-actions, .vs-tab-title)");
        const trigger = button?.parentElement.querySelector(".vs-tab-actions");
        if (!trigger) return;
        const menu = document.getElementById(trigger.getAttribute("aria-controls"));
        if (!menu) return;
        event.preventDefault();
        event.stopPropagation();
        for (const other of document.querySelectorAll("details.vs-popup[open]")) {
            if (other !== menu) other.open = false;
        }
        menu.open = !menu.open;
        if (menu.open && event.detail === 0) {
            menu.querySelector("[role='menuitem']:not(:disabled)")?.focus(
                {preventScroll: true});
        }
    }, true);

    // Reveal the active tab on replacement or resize. Scroll only the strip,
    // leaving the workspace and the user's subsequent swipes untouched.
    function syncTabArrows(tabs) {
        tabs.previousElementSibling.disabled = tabs.scrollLeft <= 1;
        tabs.nextElementSibling.disabled = tabs.scrollLeft + tabs.clientWidth >= tabs.scrollWidth - 1;
    }

    const tabStripResize = new ResizeObserver(([entry]) => {
        if (!entry.contentRect.width) return;
        const bar = entry.target;
        const tabs = bar.querySelector(".vs-tab-list");
        const hideArrows = compactLayout.matches || tabs.scrollWidth <= bar.clientWidth;
        tabs.previousElementSibling.hidden = hideArrows;
        tabs.nextElementSibling.hidden = hideArrows;
        syncTabArrows(tabs);
        const active = tabs.querySelector(".vs-tab-active");
        if (!active) return;
        const strip = tabs.getBoundingClientRect();
        const tab = active.getBoundingClientRect();
        if (tab.left < strip.left) tabs.scrollLeft += tab.left - strip.left;
        else if (tab.right > strip.right) tabs.scrollLeft += tab.right - strip.right;
    });

    // Keep the original cells and controls in place, including editable fields
    // and hierarchy toggles. A layout change never needs another record read.
    const listPickers = new WeakMap();
    function syncListLayout(app, changed = null) {
        if (!compactLayout.matches && !app.querySelector(".vs-table[data-layout]")) return;
        for (const table of app.querySelectorAll(".vs-log-dialog .vs-table")) {
            applyListLayout(table, null, false);
        }
        const pickers = changed ? [changed] : app.querySelectorAll(".vs-list-layout select");
        for (const picker of pickers) {
            const panel = picker.closest(".vs-x2many-panel");
            const dialog = picker.closest(".vs-relation-search-dialog");
            const table = dialog ? dialog.querySelector(".vs-relation-search-table")
                : panel ? panel.querySelector(":scope > .vs-x2many-content > .vs-table-wrap > .vs-table")
                : picker.closest(".vs-screen")?.querySelector(":scope > .vs-table-wrap > .vs-table");
            if (table) {
                listPickers.set(table, picker);
                applyListLayout(table, picker, picker === changed);
            }
        }
    }

    function applyListLayout(table, picker, changed) {
        // The same list receives a new tab id every time it is reopened.
        const key = "cassini.layout." + picker?.dataset.layoutKey;
        if (changed) {
            try { localStorage.setItem(key, picker.value); } catch {}
        } else if (picker && !picker.dataset.initialized) {
            let mode;
            try { mode = localStorage.getItem(key); } catch {}
            picker.value = mode === "table" || mode === "cards" ? mode : "name";
            picker.dataset.initialized = "true";
        }
        const mode = compactLayout.matches ? (picker?.value || "cards") : "table";
        // Relation updates replace their whole table, unlike lazy main lists.
        if (table.classList.contains("vs-x2many-table") &&
                table.dataset.layout === mode) return;
        if (table.dataset.layout === "name" && mode !== "name") {
            for (const name of table.querySelectorAll(".vs-rec-name")) {
                if (name.closest("table") !== table) continue;
                name.closest("td").removeAttribute("data-name-cell");
                name.closest("tr").removeAttribute("data-named");
                name.remove();
            }
        }
        if (mode === "table") {
            delete table.dataset.layout;
            return;
        }
        if (table.dataset.layout !== mode) table.dataset.layout = mode;
        if (mode === "name") {
            // Only prepare newly appended rows on lazy loads.
            for (const row of table.querySelectorAll(
                    ":scope > tbody > tr[data-rec-name]:not([data-named], [data-inline-new])")) {
                row.dataset.named = "true";
                const content = row.querySelector(".vs-tree-content");
                const cell = content?.closest("td") || row.cells[2] || row.insertCell();
                cell.dataset.nameCell = "";
                const name = document.createElement("span");
                name.className = "vs-rec-name";
                name.textContent = row.dataset.recName;
                (content?.parentElement || cell).append(name);
            }
        }
        // Unsaved inline rows still need their editors in name mode.
        const rows = table.querySelectorAll(mode === "name"
            ? ":scope > tbody > tr[data-inline-new]:not([data-labelled])"
            : ":scope > :is(tbody, tfoot) > :is(.vs-row, .vs-tree-total-row):not([data-labelled])");
        if (rows.length) {
            const labels = Array.from(table.tHead.rows[0].cells,
                cell => cell.querySelector(".vs-sort-label")?.textContent);
            for (const row of rows) {
                for (const cell of row.cells) {
                    const label = labels[cell.cellIndex];
                    if (label && cell.childElementCount) cell.dataset.title = label;
                }
                row.dataset.labelled = "true";
            }
        }
    }

    listen(document, "change", event => {
        if (event.target.matches(".vs-list-layout select")) {
            syncListLayout(document, event.target);
        }
    });

    // A trackpad swipe at a list boundary can trigger browser Back/Forward,
    // reactivating a different Cassini tab. Allow native movement whenever
    // the table (or a control inside it) can still scroll in that direction.
    function guardListEdge(event, dx, dy) {
        if (!event.cancelable || !dx || Math.abs(dx) <= Math.abs(dy)) return;
        for (let node = event.target; node; node = node.parentElement) {
            const limit = node.scrollWidth - node.clientWidth;
            if (limit > 0 && /auto|scroll/.test(getComputedStyle(node).overflowX)) {
                if (dx < 0 ? node.scrollLeft > 0 : node.scrollLeft < limit) return;
            }
            if (node.matches(".vs-main, .vs-x2many-content, .vs-wide-tree")) break;
        }
        event.preventDefault();
    }

    function listWheel(event) {
        if (!event.ctrlKey && !event.metaKey) {
            guardListEdge(event, event.deltaX, event.deltaY);
        }
    }

    const listTouches = new WeakMap();
    function listTouchStart(event) {
        listTouches.set(event.currentTarget, Array.from(event.touches));
    }

    function listTouchMove(event) {
        const start = listTouches.get(event.currentTarget);
        const touches = event.touches;
        if (!start || start.length !== touches.length || start.length > 2) return;
        const dx = start[0].clientX - touches[0].clientX;
        const dy = start[0].clientY - touches[0].clientY;
        if (start.length === 2) {
            const dx2 = start[1].clientX - touches[1].clientX;
            const dy2 = start[1].clientY - touches[1].clientY;
            if (dx * dx2 <= 0 || Math.hypot(dx - dx2, dy - dy2) > 24) return;
        }
        guardListEdge(event, dx, dy);
    }

    // The menu, workspace, wide tables and embedded lists scroll independently.
    // Track vertical movement per surface, but hide the active screen's bars together.
    let mobileScreen;
    const scrollStarts = new WeakMap();

    function resetMobileBars() {
        if (!mobileScreen) return;
        const {app, content} = mobileScreen;
        content?.style.removeProperty("margin-top");
        app.classList.remove("vs-bars-hidden");
        app.style.removeProperty("--vs-bars-offset");
        mobileScreen = null;
    }

    function scrollMobileBars(event) {
        const scroller = event.target;
        if (!compactLayout.matches || !scroller.matches) return;
        const help = scroller.matches("#chat-output, #help-section-documentation, #help-section-updates");
        if (!help && !scroller.matches(
                "#main-menu, .vs-main, .vs-wide-tree, .vs-x2many-content, .vs-attachment-preview")) return;
        const panel = help ? "help" : scroller.id === "main-menu" ? "menu" : "none";
        const main = panel === "none" ? scroller.closest(".vs-main") : scroller;
        const app = main?.closest("#cassini.vs-panel-" + panel);
        if (!app) return;
        const screen = panel === "none" ? main.querySelector("#active-panel > :first-child") : main;
        if (!screen || (scroller !== main && !screen.contains(scroller))) return;
        if (mobileScreen?.screen !== screen) {
            resetMobileBars();
            mobileScreen = {app, screen, panel: app.dataset.panel, offset: 0, width: window.innerWidth};
        }
        const max = scroller.scrollHeight - scroller.clientHeight;
        const top = Math.max(0, Math.min(scroller.scrollTop, max));
        const start = scrollStarts.get(scroller) ?? 0;
        scrollStarts.set(scroller, top);
        const delta = top - start;
        if (!delta) return;
        const bars = mobileScreen;
        if (!bars.offset) {
            if (delta < 0 || app.querySelector(".vs-header details[open], .vs-toolbar details[open], " +
                    '.vs-mobile-tools[aria-expanded="true"]')) return;
            // Include domain tabs that extend below the sticky toolbar.
            const header = app.querySelector(":scope > .vs-header");
            const content = screen.querySelector(":scope > .vs-toolbar + *");
            bars.height = header.getBoundingClientRect().height + (content
                ? content.getBoundingClientRect().top + main.scrollTop -
                    main.getBoundingClientRect().top : 0);
        }
        const offset = top ? Math.min(bars.height, Math.max(0, bars.offset + delta)) : 0;
        if (offset === bars.offset) return;
        // Keep the content under the finger as the viewport grows. Nested
        // controls scroll inside the form and must not resize themselves.
        const surface = scroller.matches(".vs-wide-tree") ? scroller : main;
        const margin = Math.min(offset, surface === scroller ? top : main.scrollTop);
        bars.offset = offset;
        app.style.setProperty("--vs-bars-offset", offset + "px");
        app.classList.toggle("vs-bars-hidden", offset === bars.height);
        if (panel === "help") return; // Help sections compensate with padding.
        if (bars.content !== surface.firstElementChild) {
            bars.content?.style.removeProperty("margin-top");
            bars.content = surface.firstElementChild;
        }
        if (bars.content) bars.content.style.marginTop = margin ? margin + "px" : "";
    }

    listen(document, "scroll", scrollMobileBars, {capture: true, passive: true});
    listen(window, "resize", () => {
        // Mobile browsers also resize when their address bar slides away.
        if (mobileScreen && mobileScreen.width !== window.innerWidth) resetMobileBars();
    });

    function syncAttachmentPreview(app) {
        const preview = app.querySelector(
            ".vs-active-panel .vs-attachment-preview:not(.vs-record-chat)");
        if (!preview) return;
        const popup = preview.closest(".vs-attachment-dialog");
        if (!compactLayout.matches) {
            if (popup) {
                popup.close();
                popup.replaceWith(preview);
            }
            return;
        }
        if (popup) return;
        const dialog = document.createElement("dialog");
        dialog.className = "vs-attachment-dialog vs-resizable-dialog";
        dialog.setAttribute("aria-label", preview.getAttribute("aria-label"));
        dialog.setAttribute("closedby", "any");
        // Keep Escape and backdrop dismissal in sync with the saved tab.
        dialog.addEventListener("cancel", event => {
            event.preventDefault();
            preview.querySelector(".vs-attachment-preview-close").click();
        });
        dialog.addEventListener("keydown", event => event.stopPropagation());
        preview.before(dialog);
        dialog.append(preview);
        dialog.showModal();
    }

    // Compare stable identifiers, not HTMX nodes. Replacing the same screen
    // for a field edit, bus update or reload must not replay its entrance.
    let previousShell;
    function syncShellTransitions(panel, tabs, sidebar) {
        const previous = previousShell;
        const active = tabs?.querySelector(".vs-tab-active");
        const tab = active?.dataset.tabId;
        const section = panel === "help" ?
            sidebar?.querySelector(".vs-help-accordion-open") : null;
        const help = section?.dataset.helpSection;
        const compact = compactLayout.matches;
        const ids = previous && previous.tabs === tabs ? previous.ids :
            Array.from(tabs?.querySelectorAll(".vs-tab") || [], node => node.dataset.tabId);
        previousShell = {panel, tabs, ids, tab, help, compact};
        if (!previous) return;
        const opening = tab && tab !== previous.tab && !previous.ids.includes(tab);
        if (opening && !compact) {
            // Only searchable views render this input. Leave existing tabs
            // and restored focus alone when the screen is refreshed.
            document.getElementById("search-input-" + tab)?.focus({preventScroll: true});
        }
        if (previous.compact !== compact || reducedMotion.matches) return;

        const enter = (node, translate, id) => node?.animate([
            {translate, opacity: .55}, {translate: "0 0", opacity: 1},
        ], {id, duration: 175, easing: "cubic-bezier(.2,.8,.25,1)"});

        if (previous.panel !== panel) {
            enter(document.querySelector('.vs-panel-option[aria-pressed="true"] > .vs-icon'),
                "0 .25rem", "cassini-panel-icon");
            if (panel !== "none") {
                enter(sidebar, previous.panel === "none" ? "-2rem 0" : "0 -.75rem",
                    "cassini-sidebar");
            } else if (previous.tab === tab) {
                enter(document.getElementById("active-panel"), "1.5rem 0", "cassini-return");
            }
        } else if (help && previous.help !== help) {
            enter(section.querySelector(".vs-help-accordion-body"),
                compact ? "0 1rem" : "0 -.8rem", "cassini-accordion");
            enter(compact ? sidebar.querySelector(".vs-help-current .vs-icon") :
                section.querySelector(".vs-help-accordion-toggle .vs-icon"),
                "0 .35rem", "cassini-help-icon");
        }

        if (tab !== previous.tab && (!compact || panel === "none")) {
            if (opening) enter(active, "0 .55rem", "cassini-tab");
            const closing = previous.tab && !ids.includes(previous.tab);
            if (opening || closing) {
                enter(document.getElementById("active-panel"),
                    closing ? "0 -.55rem" : "0 .75rem", "cassini-window");
            }
        }
    }

    // Move to the destination's original index, including at either end.
    function horizontalReorder(handle, item, container, move) {
        let drag;
        function start(source) {
            drag = {source, scroller: source.closest(container)};
            source.classList.add("vs-moving");
        }
        function point(target, x) {
            const next = target?.closest(item);
            drag.target?.classList.remove("vs-insert-left", "vs-insert-right");
            drag.target = null;
            if (!next || next.parentElement !== drag.source.parentElement) return;
            const bounds = drag.scroller.getBoundingClientRect();
            if (x < bounds.left + 28) drag.scroller.scrollLeft -= 24;
            if (x > bounds.right - 28) drag.scroller.scrollLeft += 24;
            if (next === drag.source) return;
            drag.target = next;
            next.classList.add(drag.source.compareDocumentPosition(next) &
                Node.DOCUMENT_POSITION_FOLLOWING ? "vs-insert-right" : "vs-insert-left");
        }
        function finish(commit) {
            if (!drag) return;
            const {source, target} = drag;
            drag = null;
            source.classList.remove("vs-moving");
            target?.classList.remove("vs-insert-left", "vs-insert-right");
            if (commit && target?.isConnected && source.isConnected) move(source, target);
        }
        listen(document, "dragstart", event => {
            const source = event.target.closest(handle);
            if (!source || !event.dataTransfer) return;
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("application/x-cassini-move", "move");
            start(source.closest(item));
        });
        listen(document, "dragover", event => {
            if (!drag) return;
            point(event.target, event.clientX);
            if (drag.target) {
                event.preventDefault();
                event.dataTransfer.dropEffect = "move";
            }
        });
        listen(document, "drop", event => {
            if (!drag) return;
            event.preventDefault();
            point(event.target, event.clientX);
            finish(true);
        });
        listen(document, "dragend", () => finish(false));

        // A short swipe still scrolls the strip. Hold before dragging on touch.
        let timer;
        listen(document, "touchstart", event => {
            clearTimeout(timer);
            const source = event.target.closest(handle);
            if (!source || event.touches.length !== 1 ||
                    event.target.closest("[data-column-resizer]")) return;
            timer = setTimeout(() => start(source.closest(item)), 400);
        }, {passive: true});
        listen(document, "touchmove", event => {
            clearTimeout(timer);
            if (!drag) return;
            event.preventDefault();
            const {clientX, clientY} = event.touches[0];
            point(document.elementFromPoint(clientX, clientY), clientX);
        }, {passive: false});
        for (const type of ["touchend", "touchcancel"]) {
            listen(document, type, event => {
                clearTimeout(timer);
                if (!drag) return;
                event.preventDefault();
                finish(type === "touchend");
            }, {passive: false});
        }
    }

    horizontalReorder("#workspace-tabs .vs-tab-title", ".vs-tab", "#workspace-tabs .vs-tab-list",
        (source, target) => {
            const tabs = source.closest("#workspace-tabs");
            const done = showTabMove();
            window.htmx.ajax("POST", tabs.dataset.moveUrl, {
                source: tabs, target: tabs, swap: "outerHTML",
                values: {source: source.dataset.tabId, target: target.dataset.tabId},
            }).finally(done);
        });

    const tabType = "application/x-cassini-tab";
    const detachHash = /^#detach-tab-([a-f0-9]{32})$/;
    let draggedTab;
    let tabChannel;
    let finishTabMove;

    function showTabMove(timeout) {
        finishTabMove?.();
        // Keep the status visible while the shell is hidden or swapped.
        const notice = document.createElement("div");
        notice.className = "vs-notice vs-tab-progress";
        notice.setAttribute("role", "status");
        notice.textContent = tr("Moving tab…");
        document.body.append(notice);
        const done = () => {
            window.clearTimeout(timer);
            notice.remove();
            if (finishTabMove === done) finishTabMove = null;
        };
        const timer = timeout && window.setTimeout(done, timeout);
        finishTabMove = done;
        return done;
    }
    listen(lifetime.signal, "abort", () => finishTabMove?.());

    function receiveTab(source, before = "") {
        const panel = document.getElementById("workspace");
        const destination = panel.dataset.workspace;
        if (source?.database !== cassiniDatabasePrefix() ||
                source.user !== document.getElementById("cassini").dataset.busUser ||
                source.workspace === destination) return;
        const strip = document.getElementById("workspace-tabs");
        const move = () => {
            const done = showTabMove();
            tabChannel?.postMessage({moving: true, workspace: source.workspace, tab: source.tab});
            window.htmx.ajax("POST", strip.dataset.transferUrl, {
                source: panel, target: panel, swap: "outerHTML",
                values: {workspace: source.workspace, tab: source.tab, destination, before},
            }).finally(() => {
                done();
                tabChannel?.postMessage({moving: false, workspace: source.workspace, tab: source.tab});
            });
        };
        if (waitForDraft(panel, move)) showTabMove(10000);
        else move();
    }

    function refreshMovedTab({workspace, tab}) {
        const panel = document.getElementById("workspace");
        if (panel?.dataset.workspace !== String(workspace) ||
                !document.querySelector('#workspace-tabs [data-tab-id="' + CSS.escape(tab) + '"]') ||
                panel.dataset.refreshingTabs) return;
        const refresh = () => {
            panel.dataset.refreshingTabs = "true";
            const done = showTabMove();
            window.htmx.ajax("POST", panel.dataset.interfaceUrl, {
                source: panel, target: panel, swap: "outerHTML",
            }).finally(() => {
                delete panel.dataset.refreshingTabs;
                done();
            });
        };
        if (!waitForDraft(panel, refresh)) refresh();
    }

    listen(document, "dragstart", event => {
        const title = event.target.closest("#workspace-tabs .vs-tab-title");
        if (!title || !event.dataTransfer) return;
        const panel = document.getElementById("workspace");
        const app = document.getElementById("cassini");
        const source = {
            database: cassiniDatabasePrefix(),
            user: app.dataset.busUser,
            workspace: panel.dataset.workspace,
            tab: title.closest(".vs-tab").dataset.tabId,
        };
        event.dataTransfer.setData(tabType, JSON.stringify(source));
        // Browser tab strips accept links. Expose only a short-lived handle
        // in the fragment, never the tab ID, record or draft.
        if (window.BroadcastChannel) {
            const token = Array.from(crypto.getRandomValues(new Uint8Array(16)),
                byte => byte.toString(16).padStart(2, "0")).join("");
            const url = new URL(app.dataset.shellUrl, location.href);
            url.hash = "detach-tab-" + token;
            draggedTab = {token, source, expires: Date.now() + 60000};
            event.dataTransfer.effectAllowed = "all";
            event.dataTransfer.setData("text/uri-list", url.href);
        }
        waitForDraft(panel, () => {});
    });

    function clearTabDrop() {
        const strip = document.querySelector("#workspace-tabs.vs-tab-drop");
        if (!strip) return;
        strip.classList.remove("vs-tab-drop");
        strip.querySelector(".vs-insert-left, .vs-insert-right")
            ?.classList.remove("vs-insert-left", "vs-insert-right");
    }

    listen(document, "dragleave", event => {
        if (!event.relatedTarget?.closest?.("#cassini")) clearTabDrop();
    });
    listen(document, "dragend", clearTabDrop);

    for (const type of ["dragover", "drop"]) {
        listen(document, type, event => {
            if (!event.dataTransfer?.types.includes(tabType)) return;
            if (type === "drop") draggedTab = null;
            if (document.querySelector("#workspace-tabs .vs-moving")) {
                event.preventDefault();
                return;
            }
            clearTabDrop();
            if (!event.target.closest("#cassini") ||
                    document.querySelector(".vs-modal-backdrop")) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            const strip = document.getElementById("workspace-tabs");
            const list = strip.querySelector(".vs-tab-list");
            // Use the same insertion boundary for the preview and the POST,
            // including gaps between tabs. Dropping on the workspace appends.
            let next;
            if (event.target.closest(".vs-tab-list") === list) {
                const bounds = list.getBoundingClientRect();
                if (type === "dragover") {
                    if (event.clientX < bounds.left + 28) list.scrollLeft -= 24;
                    if (event.clientX > bounds.right - 28) list.scrollLeft += 24;
                }
                next = Array.from(list.children).find(tab => {
                    const rect = tab.getBoundingClientRect();
                    return event.clientX < rect.left + rect.width / 2;
                });
            } else if (type === "dragover") {
                list.scrollLeft = list.scrollWidth;
            }
            if (type === "dragover") {
                strip.classList.add("vs-tab-drop");
                if (next) next.classList.add("vs-insert-left");
                else list.lastElementChild?.classList.add("vs-insert-right");
                return;
            }
            let source;
            try { source = JSON.parse(event.dataTransfer.getData(tabType)); }
            catch { return; }
            receiveTab(source, next?.dataset.tabId);
        });
    }

    const columnHeader = "th[data-column-index]";
    horizontalReorder(columnHeader, columnHeader, ".vs-table-wrap", (source, target) => {
        const table = source.closest("table");
        const order = JSON.parse(table.dataset.columnOrder);
        const from = order.indexOf(Number(source.dataset.columnIndex));
        const to = order.indexOf(Number(target.dataset.columnIndex));
        order.splice(to, 0, order.splice(from, 1)[0]);
        window.htmx.ajax("POST", table.dataset.moveUrl, {
            source: table, swap: "none",
            values: {tree: table.dataset.columnLayout, order: JSON.stringify(order)},
        }).then(() => {
            if (!table.isConnected) return;
            // Keep editors and their values intact. Loader rows span the table.
            const start = source.cellIndex;
            const end = target.cellIndex;
            const count = source.parentElement.cells.length;
            for (const row of [table.querySelector(":scope > colgroup"), ...table.rows]) {
                if (row.children.length !== count) continue;
                const cell = row.children[start];
                const destination = row.children[end];
                if (start < end) destination.after(cell);
                else destination.before(cell);
            }
            table.dataset.columnOrder = JSON.stringify(order);
        });
    });

    let compactView;
    function syncChatWindows() {
        const chat = document.getElementById("assistant-chat");
        const undo = owner.document.getElementById("assistant-undo");
        chat?.querySelector(".vs-chat-undo")?.classList.toggle("is-available",
            Boolean(undo && undo.dataset.conversation === chat.dataset.conversation));
        for (const button of document.querySelectorAll("#assistant-chat [data-chat-window]")) {
            const tab = owner.document.querySelector(
                '#workspace-tabs [data-chat-window-id="' + button.dataset.chatWindow + '"]');
            const mode = !tab ? "open" : tab.matches(".vs-tab-active") ? "close" : "activate";
            if (button.dataset.mode === mode) continue;
            button.dataset.mode = mode;
            button.firstElementChild.textContent = button.dataset[mode];
        }
    }

    // Use normal tab controls, including confirmation for unsaved records.
    listen(document, "click", event => {
        const button = event.target.closest("#assistant-chat [data-chat-window]");
        if (!button) return;
        const tab = owner.document.querySelector(
            '#workspace-tabs [data-chat-window-id="' + button.dataset.chatWindow + '"]');
        if (!tab) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        tab.querySelector(tab.matches(".vs-tab-active") ? ".vs-tab-close" : ".vs-tab-title").click();
    }, true);

    // The popup is a second view of this workspace, not a new Cassini client.
    const floating = document.getElementById("assistant-window");
    const owner = floating ? window.opener : window;
    let popup = resuming?.popup;
    let detached = Boolean(popup && !popup.closed);
    let pendingDraft;
    const sizeKey = "cassini.assistant.size";

    function chatPositionKey(chat) {
        return "cassini.chat.scroll." + cassiniDatabasePrefix() + "." + chat?.dataset.conversation;
    }

    function chatDraft() {
        chatScroll?.save();
        const key = chatPositionKey(document.getElementById("assistant-chat"));
        return {key, position: chatPositions.get(key),
            message: document.getElementById("message")?.value || "",
            files: Array.from(document.querySelector("[data-chat-files]")?.files || [])};
    }

    function restoreChat(draft) {
        chatPositions.set(draft.key, draft.position);
        const input = document.getElementById("message");
        if (!input) {
            pendingDraft = draft;
            return;
        }
        input.value = draft.message;
        addChatFiles(document.querySelector("[data-chat-files]"), draft.files);
        sizeChatInput(input);
        input.focus();
    }

    function reloadHelp() {
        const panel = document.getElementById("help-panel");
        if (panel) return window.htmx.ajax("GET", panel.dataset.panelUrl, {
            target: panel, swap: "outerHTML",
        });
    }

    function syncOwner() {
        if (!floating) return;
        const theme = owner.document.documentElement.dataset.theme;
        document.documentElement.dataset.theme = theme;
        document.documentElement.classList.toggle("dark", theme === "dark");
        floating.classList.toggle("vs-can-undo", !!owner.document.getElementById("assistant-undo"));
        document.querySelector(".vs-help-accordion-toggle")?.setAttribute("inert", "");
        syncChatWindows();
    }

    window.cassiniAssistant = {
        waitForDraft, refreshDraft, syncBus, syncOwner, reloadHelp,
        notify(heartbeat) {
            if (!chatWatch) return;
            if (!heartbeat) refreshChat(chatWatch);
            else if (!chatWatch.pending) syncChatWatch(true);
        },
        connect(child) {
            if (child !== popup) return;
            const draft = chatDraft();
            detached = true;
            document.body.classList.add("vs-detached");
            syncChatWatch();
            return draft;
        },
        async disconnect(child, draft) {
            if (child !== popup) return;
            popup = null;
            chatScroll?.observer.disconnect();
            chatScroll = null;
            try {
                if (document.getElementById("assistant-chat")) await reloadHelp();
            } finally {
                detached = false;
                document.body.classList.remove("vs-detached");
                restoreChat(draft);
                initializeHelp();
                syncChatWatch();
            }
        },
    };

    listen(document, "click", event => {
        const open = event.target.closest("[data-detach-assistant]");
        if (open || event.target.closest("[data-show-assistant]")) {
            if (popup && !popup.closed) return popup.focus();
            if (!open) return;
            let size = "width=620,height=800";
            try { size = localStorage.getItem(sizeKey) || size; } catch {}
            popup = window.open(open.dataset.detachAssistant, "_blank", "popup," + size);
        } else if (event.target.closest("[data-dock-assistant]")) {
            if (floating) window.close();
            else popup?.close();
        } else if (floating) {
            const action = event.target.closest('[hx-target="#workspace"], [form="assistant-undo"]');
            if (!action) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            if (action.hasAttribute("hx-post")) {
                owner.htmx.ajax("POST", action.getAttribute("hx-post"), {
                    target: "#workspace", swap: "outerHTML",
                });
            } else {
                owner.document.getElementById("assistant-undo")?.requestSubmit();
            }
        }
    }, true);

    function initializePopup() {
        const draft = owner?.cassiniAssistant?.connect(window);
        if (!draft) return window.close();
        listen(window, "pagehide", () => {
            try { localStorage.setItem(sizeKey, "width=" + innerWidth + ",height=" + innerHeight); } catch {}
            if (!owner.closed) owner.cassiniAssistant?.disconnect(window, chatDraft());
        });
        restoreChat(draft);
        initializeHelp();
        syncOwner();
        syncChatWatch();
    }

    function fitUserNotifications() {
        const menu = document.querySelector("#user-menu-host > .vs-user-menu");
        if (!menu || menu.hidden) return;
        // Keep the device switch and actions visible, even when they wrap.
        const items = menu.querySelectorAll(
            ".vs-notification-item:has(> [role='menuitem'])");
        for (const item of items) item.hidden = false;
        for (let i = items.length - 1; i >= 0; i--) {
            if (menu.scrollHeight <= menu.clientHeight) break;
            items[i].hidden = true;
        }
    }

    listen(window, "resize", fitUserNotifications);

    function syncShellState() {
        const app = document.getElementById("cassini");
        if (!app) {
            return;
        }
        fitUserNotifications();
        syncWorkspaceUrl();
        syncChatWindows();
        if (compactLayout.matches) {
            const screen = app.querySelector(".vs-active-panel > .vs-screen");
            const view = screen?.dataset.view;
            if (view === "form") {
                // The list and form share a scroller across HTMX swaps.
                // Keep the position when refreshing the form itself.
                if (compactView && compactView !== view) {
                    const main = screen.closest(".vs-main");
                    if (main) {
                        scrollStarts.delete(main);
                        main.scrollTop = 0;
                    }
                }
                const form = screen.querySelector(mainForm);
                if (form) bindRecordSwipe(screen, form);
            }
            compactView = view;
            for (const child of app.querySelectorAll(".vs-x2many-form")) {
                bindRecordSwipe(child.closest(".vs-x2many-panel"), child);
            }
        } else {
            compactView = undefined;
        }
        syncAttachmentPreview(app);
        // The same actions are inline on desktop and a native popover on mobile.
        document.getElementById("help-section-actions")?.toggleAttribute(
            "popover", compactLayout.matches);
        for (const column of document.querySelectorAll(
                "col[data-column-button]:not([data-initialized])")) {
            column.dataset.initialized = "true";
            let width;
            try { width = Number(localStorage.getItem(buttonWidthKey(column))); } catch {}
            if (width < 24 || width > 4000 || !Number.isInteger(width)) continue;
            column.style.width = width + "px";
            const group = column.parentElement;
            if (Array.from(group.children).every(col =>
                    !(col.dataset.columnField || col.dataset.columnButton) || col.style.width)) {
                group.parentElement.style.width = "0px";
            }
        }
        if (rowHeights.size) {
            for (const table of app.querySelectorAll("table[data-row-scope]")) {
                const heights = rowHeights.get(table.dataset.rowScope);
                if (!heights) continue;
                for (const [record, height] of heights) {
                    const row = table.querySelector(
                        `:scope > tbody > tr[data-record="${CSS.escape(record)}"]:not(.vs-row-sized)`);
                    if (row) setRowHeight(row, height);
                }
            }
        }
        syncListLayout(app);
        for (const list of app.querySelectorAll(".vs-table-wrap")) {
            list.addEventListener("wheel", listWheel, {passive: false});
            list.addEventListener("touchstart", listTouchStart, {passive: true});
            list.addEventListener("touchmove", listTouchMove, {passive: false});
        }
        if (compactLayout.matches && expandedSearchTab) {
            const toggle = app.querySelector(".vs-active-panel .vs-mobile-search[aria-controls]");
            if (toggle?.closest(".vs-screen").dataset.tab === expandedSearchTab) {
                toggle.setAttribute("aria-expanded", "true");
            } else {
                expandedSearchTab = null;
            }
        }
        const tabs = app.querySelector("#workspace-tabs");
        if (tabs && !observedWorkspaceTabs.has(tabs)) {
            observedWorkspaceTabs.add(tabs);
            const list = tabs.querySelector(".vs-tab-list");
            list.addEventListener("scroll", () => syncTabArrows(list), {passive: true});
            for (const arrow of tabs.querySelectorAll(".vs-tab-scroll")) {
                const backwards = arrow === list.previousElementSibling;
                arrow.addEventListener("click", () => {
                    const edge = backwards ? "left" : "right";
                    const boundary = list.getBoundingClientRect()[edge];
                    const items = Array.from(list.children);
                    if (backwards) items.reverse();
                    for (const item of items) {
                        const distance = item.getBoundingClientRect()[edge] - boundary;
                        if (backwards ? distance >= -1 : distance <= 1) continue;
                        list.scrollBy({
                            left: distance,
                            behavior: reducedMotion.matches ? "instant" : "smooth",
                        });
                        break;
                    }
                });
            }
            tabs.addEventListener("wheel", event => {
                if (event.ctrlKey || event.shiftKey || event.deltaX || !event.deltaY) return;
                const unit = event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16 :
                    event.deltaMode === WheelEvent.DOM_DELTA_PAGE ? list.clientWidth : 1;
                list.scrollLeft += event.deltaY * unit;
            }, {passive: true});
            tabStripResize.disconnect();
            tabStripResize.observe(tabs);
        }
        let panel = app.querySelector("#sidebar-host")?.dataset.panel;
        // Modal wizards live inside the main panel but have no tab of their own.
        if (compactLayout.matches && (app.querySelector(".vs-wizard-modal-host") ||
                (app.querySelector("#workspace-tabs .vs-tab") &&
                app.querySelector("#workspace")?.dataset.compactPanel !== panel))) {
            panel = "none";
        }
        if (panel && panel !== app.dataset.panel) {
            app.classList.remove("vs-panel-" + app.dataset.panel);
            app.dataset.panel = panel;
            app.classList.add("vs-panel-" + panel);
            for (const option of app.querySelectorAll("[data-panel-option]")) {
                const active = option.dataset.panelOption === panel;
                option.setAttribute("aria-pressed", String(active));
                option.classList.toggle("vs-button-active", active);
            }
        }
        if (mobileScreen && (!mobileScreen.screen.isConnected ||
                !compactLayout.matches || panel !== mobileScreen.panel)) resetMobileBars();
        let preference = app.querySelector("#user-menu-host")?.dataset.theme || app.dataset.theme;
        try {
            const saved = localStorage.getItem(document.documentElement.dataset.themeKey);
            if (saved === "dark" || saved === "light") preference = saved;
        } catch {}
        const theme = preference === "system" ? (darkMode.matches ? "dark" : "light") : preference;
        const themeChanged = document.documentElement.dataset.theme !== theme;
        if (themeChanged) {
            const monaco = window.CassiniMonaco || window.monaco;
            monaco?.editor?.setTheme?.(theme === "dark" ? "vs-dark" : "vs");
            monacoPromise?.then(module => module.editor.setTheme(
                theme === "dark" ? "vs-dark" : "vs")).catch(() => {});
        }
        app.dataset.theme = theme;
        document.documentElement.dataset.theme = theme;
        document.documentElement.classList.toggle("dark", theme === "dark");
        if (detached) popup?.cassiniAssistant?.syncOwner();
        if (themeChanged) {
            for (const plot of document.querySelectorAll("[data-cassini-chart].js-plotly-plot")) {
                plot._cassiniTheme?.();
            }
        }
        const sidebar = app.querySelector(".vs-sidebar[data-panel-kind]");
        syncShellTransitions(panel, tabs, sidebar);
        if (sidebarResizeObserver && sidebar !== observedSidebar) {
            if (observedSidebar) {
                sidebarResizeObserver.unobserve(observedSidebar);
            }
            observedSidebar = sidebar;
            if (sidebar) {
                sidebarResizeObserver.observe(
                    sidebar, {box: "border-box"});
            }
        }
    }

    function captureSidebarWidth(persist) {
        const app = document.getElementById("cassini");
        const sidebar = app?.querySelector(
            ".vs-sidebar[data-panel-kind]");
        if (!sidebar || getComputedStyle(sidebar).resize !== "horizontal") {
            return;
        }
        const kind = sidebar.dataset.panelKind;
        if (kind !== "menu" && kind !== "help") {
            return;
        }
        const width = Math.round(sidebar.getBoundingClientRect().width);
        if (!Number.isFinite(width) || width < 192) {
            return;
        }
        const property = kind + "Width";
        const changed = Number(app.dataset[property]) !== width;
        app.dataset[property] = String(width);
        const input = app.querySelector(
            "[data-shell-panel-width='" + kind + "']");
        if (input) {
            input.value = String(width);
        }
        if (!persist || !changed || !app.dataset.panelWidthUrl) {
            return;
        }
        window.clearTimeout(sidebarWidthTimer);
        const url = app.dataset.panelWidthUrl;
        const menuWidth = app.dataset.menuWidth;
        const helpWidth = app.dataset.helpWidth;
        sidebarWidthTimer = window.setTimeout(function () {
            sidebarWidthTimer = null;
            const data = new FormData();
            data.set("menu_width", menuWidth);
            data.set("help_width", helpWidth);
            fetch(url, {
                method: "POST",
                body: data,
                credentials: "same-origin",
                headers: {"HX-Request": "true"},
            }).catch(function () {
                // The next panel action sends both widths again.
            });
        }, 250);
    }

    // Keep normal trees on the main scroll surface. Only a table wider
    // than its panel needs an independent viewport for its sticky header.
    const observedTrees = new WeakSet();
    const treeSizes = new ResizeObserver(entries => {
        for (const {target} of entries) {
            const wrap = target.closest(".vs-table-wrap");
            const table = wrap?.querySelector(":scope > .vs-table");
            if (table) {
                wrap.classList.toggle("vs-wide-tree",
                    table.offsetWidth > wrap.clientWidth);
            }
        }
    });

    function syncWorkspaceStickyOffsets() {
        for (const workspace of document.querySelectorAll(".vs-workspace")) {
            const tabs = workspace.querySelector(":scope > .vs-tabs");
            if (!tabs) {
                workspace.style.removeProperty("--vs-tabs-height");
            } else {
                if (workspaceResizeObserver &&
                        !observedWorkspaceTabs.has(tabs)) {
                    observedWorkspaceTabs.add(tabs);
                    workspaceResizeObserver.observe(
                        tabs, {box: "border-box"});
                }
                workspace.style.setProperty(
                    "--vs-tabs-height",
                    tabs.getBoundingClientRect().height + "px");
            }
            for (const screen of workspace.querySelectorAll(".vs-screen")) {
                const table = screen.querySelector(
                    ":scope > .vs-table-wrap > .vs-table");
                if (table && !observedTrees.has(table)) {
                    observedTrees.add(table);
                    treeSizes.observe(table);
                    treeSizes.observe(table.parentElement);
                }
                const toolbar = screen.querySelector(
                    ":scope > .vs-toolbar");
                if (!toolbar) {
                    screen.style.removeProperty(
                        "--vs-sticky-toolbar-height");
                    continue;
                }
                if (workspaceResizeObserver &&
                        !observedWorkspaceToolbars.has(toolbar)) {
                    observedWorkspaceToolbars.add(toolbar);
                    workspaceResizeObserver.observe(
                        toolbar, {box: "border-box"});
                }
                const toolbarBox = toolbar.getBoundingClientRect();
                let toolbarBottom = toolbarBox.bottom;
                for (const child of toolbar.children) {
                    if (getComputedStyle(child).display !== "none") {
                        toolbarBottom = Math.max(
                            toolbarBottom,
                            child.getBoundingClientRect().bottom);
                    }
                }
                screen.style.setProperty(
                    "--vs-sticky-toolbar-height",
                    Math.max(0, toolbarBottom - toolbarBox.top) + "px");
            }
        }
    }

    function scheduleWorkspaceStickyOffsets(event) {
        if (event.type === "scroll" && event.target.matches?.("#workspace-tabs .vs-tab-list")) return;
        if (workspaceStickyFrame !== null) {
            return;
        }
        workspaceStickyFrame = window.requestAnimationFrame(function () {
            workspaceStickyFrame = null;
            syncWorkspaceStickyOffsets();
        });
    }

    // Only typing starts completion. Restoring focus after a search or
    // receiving a delayed draft must not reopen a dismissed list.
    const completingSearch = new WeakSet();
    listen(document, "submit", event => {
        if (event.target.matches(".vs-search-form")) {
            closeSearchCompletion(event.target.querySelector("[data-search-autocomplete]"));
        }
    }, true);

    function closeSearchCompletion(input) {
        completingSearch.delete(input);
        const form = input?.closest(".vs-search-form");
        const completion = form?.querySelector(
            "[data-search-completion-list]");
        if (completion) {
            completion.hidden = true;
        }
        input?.setAttribute("aria-expanded", "false");
    }

    // Relation panels and outer forms can both clip an absolute list.
    function updateDictionary(widget, action, keys, value) {
        const input = widget.querySelector("[data-dict-update]");
        if (!input || input.disabled) return;
        input.value = JSON.stringify({action, keys, value});
        if (action === "add") {
            input.addEventListener("htmx:afterRequest", () => {
                const updated = document.getElementById(widget.id);
                const row = Array.from(updated?.querySelectorAll("[data-dict-key]") || [])
                    .find(item => item.dataset.dictKey === keys[0]);
                row?.querySelector("input:not([hidden]), select")?.focus();
            }, {once: true});
        }
        input.dispatchEvent(new Event("change", {bubbles: true}));
    }

    listen(document, "change", event => {
        const input = event.target.closest("[data-dict-entry]");
        if (!input) return;
        const key = input.closest("[data-dict-key]").dataset.dictKey;
        const value = input.multiple ? Array.from(input.selectedOptions, item => item.value)
            : input.type === "checkbox" ? input.checked : input.value;
        updateDictionary(input.closest(".vs-field"), "set", [key], value);
    });

    listen(document, "click", event => {
        const button = event.target.closest("[data-dict-add], [data-dict-remove], [data-dict-confirm]");
        if (!button) return;
        if (button.hasAttribute("data-dict-confirm")) {
            const dialog = button.closest("[data-dict-target]");
            const keys = Array.from(dialog.querySelectorAll("input:checked"), item => item.value);
            closeModal();
            if (keys.length) updateDictionary(document.getElementById(dialog.dataset.dictTarget), "add", keys);
        } else if (button.hasAttribute("data-dict-add")) {
            updateDictionary(button.closest(".vs-field"), "add", [button.dataset.dictAdd]);
        } else {
            const key = button.closest("[data-dict-key]").dataset.dictKey;
            updateDictionary(button.closest(".vs-field"), "remove", [key]);
        }
    });

    listen(document, "input", event => {
        if (!event.target.matches("[data-dict-filter]")) return;
        const query = event.target.value.toLocaleLowerCase();
        for (const label of event.target.closest(".vs-dict-picker").querySelectorAll("label")) {
            label.hidden = !label.textContent.toLocaleLowerCase().includes(query);
        }
    });

    // Keep the list in its widget for HTMX, focus and keyboard navigation.
    const floatingRelation = "[data-x2many-add-widget], [data-relation-widget]";
    const relationAnchor = "[data-x2many-add-input], [data-relation-input]";
    function positionRelationChoices(list) {
        const widget = list?.closest(floatingRelation);
        if (!widget?.contains(document.activeElement) ||
                list.dataset.open !== "true" || !list.childElementCount) return;
        const input = widget.querySelector(relationAnchor);
        const anchor = input.getBoundingClientRect();
        const viewport = window.visualViewport;
        const top = viewport?.offsetTop || 0;
        const left = viewport?.offsetLeft || 0;
        const width = viewport?.width || window.innerWidth;
        const bottom = top + (viewport?.height || window.innerHeight);
        if (!anchor.width || anchor.bottom <= top || anchor.top >= bottom) {
            list.dataset.open = "false";
            if (list.popover) list.hidePopover();
            return;
        }
        if (list.showPopover && !list.matches(":popover-open")) {
            list.popover = "manual";
            list.showPopover();
        }
        const below = bottom - anchor.bottom - 8;
        const above = anchor.top - top - 8;
        // HTMX restores the list's attributes after each swap. Keep its
        // geometry on the stable parent so it survives that step.
        const style = widget.style;
        style.setProperty("--choices-width", (width - 8) + "px");
        style.setProperty("--choices-input", Math.min(anchor.width, width - 8) + "px");
        style.setProperty("--choices-height", Math.max(above, below) + "px");
        const up = below < list.offsetHeight && above > below;
        list.toggleAttribute("data-above", up);
        style.setProperty("--choices-left", Math.max(left + 4, Math.min(
            anchor.left, left + width - list.offsetWidth - 4)) + "px");
        style.setProperty("--choices-top", (up ? anchor.top - list.offsetHeight - 4 :
            anchor.bottom + 4) + "px");
    }

    function followRelationInput(event) {
        const widget = document.activeElement?.closest(floatingRelation);
        if (!widget || event.target.closest?.(".vs-relation-completion")) return;
        positionRelationChoices(widget.querySelector(".vs-relation-completion"));
    }
    listen(document, "scroll", followRelationInput, {capture: true, passive: true});
    listen(window, "resize", followRelationInput);
    if (window.visualViewport) {
        listen(window.visualViewport, "resize", followRelationInput);
        listen(window.visualViewport, "scroll", followRelationInput);
    }
    listen(document, "focusout", event => {
        const widget = event.target.closest(floatingRelation);
        if (!widget || widget.contains(event.relatedTarget)) return;
        const list = widget.querySelector(".vs-relation-completion");
        if (list?.popover) list.hidePopover();
    });
    listen(document, "focusin", event => {
        if (event.target.matches(relationAnchor)) {
            const widget = event.target.closest(floatingRelation);
            if (widget) positionRelationChoices(widget.querySelector(".vs-relation-completion"));
        }
    });

    function unfoldCompletion(list) {
        if (!list || reducedMotion.matches) return;
        // Reveal from the input without moving the options under the pointer.
        const clipPath = list.hasAttribute("data-above") ?
            "inset(75% -2rem 0 -2rem)" : "inset(0 -2rem 75% -2rem)";
        list.animate([
            {clipPath, opacity: .5},
            {clipPath: "inset(-2rem)", opacity: 1},
        ], {id: "cassini-completion", duration: 155, easing: "cubic-bezier(.2,.8,.25,1)"});
    }

    function updateSearchCompletion(input) {
        if (!completingSearch.has(input)) return;
        const form = input.closest(".vs-search-form");
        const completion = form?.querySelector(
            "[data-search-completion-list]");
        if (!completion) {
            return;
        }
        const query = input.value.trimStart().toLocaleLowerCase();
        // Filter field names locally while typing. After a colon only the
        // parser can supply completions (including reformatted dates).
        const fieldPrefix = query && !query.includes(":");
        let matches = completion.dataset.query === input.value.trim() ?
            Number(completion.dataset.matchCount || 0) : 0;
        let visible = 0;
        for (const option of completion.querySelectorAll(
                "[data-search-completion-option]")) {
            const value = (
                option.dataset.searchCompletionOption || ""
            ).toLocaleLowerCase();
            option.hidden = !(matches > 0 || (fieldPrefix && value.startsWith(query)));
            matches -= 1;
            if (!option.hidden) {
                visible += 1;
            }
        }
        completion.hidden = visible === 0;
        if (visible && input.getAttribute("aria-expanded") !== "true") {
            unfoldCompletion(completion);
        }
        input.setAttribute("aria-expanded", String(visible > 0));
    }

    function initializeSearchCompletions() {
        for (const input of document.querySelectorAll(
                "[data-search-autocomplete]")) {
            if (input === document.activeElement) {
                updateSearchCompletion(input);
            } else if (!input.closest(".vs-search-form").contains(document.activeElement)) {
                closeSearchCompletion(input);
            }
        }
    }

    function dismissPopupsOutside(target) {
        for (const container of document.querySelectorAll(
                "[data-dismissible-popup-container]")) {
            if (container.contains(target)) {
                continue;
            }
            const popup = container.querySelector(
                "[data-dismissible-popup]");
            if (!popup || (popup.dataset.dismissiblePopup === "empty" &&
                    !popup.hasChildNodes())) {
                continue;
            }
            if (popup.dataset.dismissiblePopup === "empty") {
                popup.replaceChildren();
            } else {
                popup.remove();
            }
            const trigger = container.querySelector("[aria-expanded]");
            trigger?.setAttribute("aria-expanded", "false");
            const synchronizer = container.querySelector(
                "[data-dismissible-popup-sync]");
            synchronizer?.click();
        }
    }

    let chatWatch = null;

    // Bus events are hints. Always read messages through the authenticated
    // Cassini endpoint, with the current conversation and its revision.
    async function refreshChat(watch) {
        const chat = document.getElementById("assistant-chat");
        if (watch !== chatWatch || chat?.dataset.conversation !== watch.id) return;
        if (watch.refreshing || chat.querySelector(".htmx-request")) {
            watch.pending = true;
            if (!watch.refreshing) syncChatWatch();
            return;
        }
        window.clearTimeout(watch.timer);
        watch.timer = null;
        watch.refreshing = true;
        watch.pending = false;
        try {
            await window.htmx.ajax("GET", chat.dataset.chatPollUrl, {
                source: chat, target: chat, swap: "outerHTML",
                headers: {
                    "X-Cassini-Conversation": watch.id,
                    "X-Cassini-Chat-Revision": chat.dataset.chatRevision,
                },
            });
        } catch {
            watch.pending = true;
        } finally {
            watch.refreshing = false;
            if (watch === chatWatch) syncChatWatch();
        }
    }

    function busNotice(title, body) {
        if (window.Notification?.permission === "granted") {
            try {
                new Notification(title, {body});
                return;
            } catch {
                // Some mobile browsers only support service worker notifications.
            }
        }
        showClientNotice([title, body].filter(Boolean).join(" — "));
    }

    function updateNotifications(message) {
        const avatar = document.querySelector("#user-menu-host .vs-user-avatar");
        if (!avatar || !Number.isInteger(message.count) || message.count < 0) return;
        let badge = avatar.querySelector(".vs-notification-badge");
        const previous = Number(badge?.textContent || 0);
        if (!message.count) {
            badge?.remove();
        } else {
            if (!badge) {
                badge = document.createElement("span");
                badge.className = "vs-notification-badge";
                avatar.append(badge);
            }
            badge.textContent = String(message.count);
        }
        const host = avatar.closest("#user-menu-host");
        if (host.querySelector(".vs-user-menu:not([hidden])")) {
            window.htmx.trigger(host, "cassini-notifications");
        }
        // Read/delete events also carry content. Let Web Push handle delivery
        // on subscribed devices, while always updating the local counter.
        if (message.count > previous && !pushActive &&
                Array.isArray(message.content) && message.content.length) {
            busNotice("Cassini", message.content.join("\n"));
        }
    }

    let busWatch;
    function syncBus(chat) {
        if (floating) return owner?.cassiniAssistant?.syncBus(chat);
        const app = document.getElementById("cassini");
        const url = app && (app.dataset.busUrl || chat?.dataset.chatBusUrl);
        const channel = chat?.dataset.chatChannel;
        const client = app?.dataset.busClient;
        if (busWatch?.url === url && busWatch?.channel === channel &&
                busWatch?.client === client) return;
        busWatch?.controller.abort();
        busWatch = null;
        if (!url) return;
        busWatch = {url, channel, client, user: app.dataset.busUser,
            controller: new AbortController()};
        listenForBus(busWatch);
    }

    async function listenForBus(watch) {
        const {url, channel} = watch;
        const notifications = "notification:" + watch.user;
        const client = watch.client && "client:" + watch.client;
        const channels = [notifications, client, channel].filter(Boolean);
        let retry = 1000;
        let lastMessage;
        const signal = watch.controller.signal;
        while (!signal.aborted) {
            try {
                const response = await fetch(url, {
                    method: "POST", credentials: "include", signal,
                    headers: {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"},
                    body: JSON.stringify({
                        channels, last_message: lastMessage,
                    }),
                });
                if (signal.aborted) return;
                if ([401, 403, 404, 501].includes(response.status)) {
                    watch.unavailable = true;
                    syncChatWatch();
                    return;
                }
                if (!response.ok) throw new Error();
                const event = await response.json();
                if (signal.aborted) return;
                retry = 1000;
                const recovered = watch.unavailable;
                watch.unavailable = false;
                const started = response.headers.get("X-Cassini-Started");
                if (started) checkVersion(null, started);
                else if (recovered) probeVersion();
                const assistant = detached ? popup?.cassiniAssistant : window.cassiniAssistant;
                if (recovered && channel) assistant?.notify(false);
                if (!event.message) continue;
                lastMessage = event.message.message_id;
                if (event.channel === "user:" + watch.user && event.message.type === "cassini-tab-moved") {
                    refreshMovedTab(event.message);
                } else if (event.channel === "user:" + watch.user && event.message.type === "cassini-draft") {
                    refreshDraft(event.message.workspace, event.message.revision);
                } else if (event.channel === notifications && event.message.type === "user-notification") {
                    updateNotifications(event.message);
                } else if (event.message.type === "notification" &&
                        (event.channel === client || event.channel === "user:" + watch.user)) {
                    busNotice(event.message.title, event.message.body || "");
                } else if (!recovered && channel && event.channel === channel) {
                    assistant?.notify(event.message.type === "activity" && !event.message.finished);
                }
            } catch {
                if (signal.aborted) return;
                watch.unavailable = true;
                syncChatWatch();
                await new Promise(resolve => window.setTimeout(resolve, retry));
                // The next long poll can stay open even after the server
                // is back. Check the web worker alongside the reconnect.
                if (!signal.aborted) probeVersion(1);
                retry = Math.min(15000, retry * 2);
            }
        }
    }

    listen(document, "htmx:afterRequest", event => {
        const expired = event.detail.xhr?.getResponseHeader("X-Cassini-Expired-Undo");
        if (expired && document.getElementById("workspace")?.dataset.draftRevision === expired) {
            document.getElementById("assistant-undo")?.remove();
        }
        const draft = event.detail.xhr?.getResponseHeader("X-Cassini-Draft");
        if (draft) owner.cassiniAssistant.refreshDraft(...draft.split(":"));
    });

    function refreshDraft(workspace, revision, attempts = 0) {
        const panel = document.getElementById("workspace");
        if (!panel || panel.dataset.workspace !== String(workspace) || lifetime.signal.aborted ||
                panel.dataset.draftRevision === revision) return;
        if (panel.matches(".htmx-request") ||
                panel.querySelector(".htmx-request, [data-draft-pending], [data-pending-field-requests]")) {
            if (attempts < 40) window.setTimeout(() => refreshDraft(workspace, revision, attempts + 1), 250);
            return;
        }
        window.htmx.ajax("POST", panel.dataset.interfaceUrl, {
            source: panel, target: panel, swap: "outerHTML",
            headers: {"X-Cassini-Refresh": "draft"},
        }).then(() => {
            const updated = document.getElementById("workspace");
            if (!updated?.dataset.assistantField) return;
            const field = updated.querySelector("#screen-" + CSS.escape(updated.dataset.assistantTab) +
                " [data-field=" + CSS.escape(updated.dataset.assistantField) + "]");
            if (!field) return;
            field.scrollIntoView({block: "nearest"});
            if (updated.dataset.assistantAction === "focus") {
                field.querySelector("input:not([type=hidden]), textarea, select, button")?.focus();
            } else {
                field.animate([{backgroundColor: "rgba(255,185,0,.5)"}, {backgroundColor: "transparent"}],
                    {duration: 2400});
            }
        });
    }

    function syncChatWatch(heartbeat = false) {
        const chat = detached ? null : document.querySelector("[data-chat-poll-url]");
        const id = !document.hidden && chat?.dataset.conversation;
        if (chatWatch && chatWatch.id !== id) {
            window.clearTimeout(chatWatch.timer);
            chatWatch = null;
        }
        if (!detached) syncBus(id ? chat : null);
        if (!id) return;
        if (!chatWatch) chatWatch = {id};
        const watch = chatWatch;
        // A healthy worker sends activity every five seconds. Only check
        // for missed events after prolonged silence, or poll without a bus.
        const subscribed = chat.dataset.chatChannel && !busWatch?.unavailable;
        const delay = subscribed && !watch.pending ? 30000 : 2000;
        if (heartbeat || watch.delay !== delay || watch.refreshing ||
                (!chat.dataset.chatWorking && !watch.pending)) {
            window.clearTimeout(watch.timer);
            watch.timer = null;
        }
        if (!watch.timer && !watch.refreshing && (chat.dataset.chatWorking || watch.pending)) {
            watch.delay = delay;
            watch.timer = window.setTimeout(() => {
                watch.timer = null;
                refreshChat(watch);
            }, delay);
        }
    }

    listen(document, "visibilitychange", () => {
        syncChatWatch();
        if (chatWatch) refreshChat(chatWatch);
    });

    listen(document, "scroll", ({target}) => {
        if (target.classList?.contains("vs-resizable-dialog")) {
            target.style.setProperty("--vs-grip-offset", target.scrollLeft + "px " + target.scrollTop + "px");
        }
    }, {capture: true, passive: true});

    // The browser supplies the bottom-right grip. Keep that corner fixed
    // while dragging the opposite one, including after a native resize.
    listen(document, "pointerdown", start => {
        const dialog = start.target;
        if (!start.isPrimary || start.button !== 0 || !dialog.classList.contains("vs-resizable-dialog")) return;
        const style = getComputedStyle(dialog);
        if (style.resize === "none") return;
        const box = dialog.getBoundingClientRect();
        if (start.clientX - box.left + start.clientY - box.top > 18) return;
        start.preventDefault();
        dialog.setPointerCapture(start.pointerId);
        const gap = parseFloat(style.marginRight);
        const right = parseFloat(style.marginLeft) - gap + box.width;
        const bottom = parseFloat(style.marginTop) - gap + box.height;
        const minWidth = parseFloat(style.minWidth);
        const minHeight = parseFloat(style.minHeight);
        function resize(event) {
            if (event.pointerId !== start.pointerId) return;
            const width = Math.max(minWidth, Math.min(right, box.width + start.clientX - event.clientX));
            const height = Math.max(minHeight, Math.min(bottom, box.height + start.clientY - event.clientY));
            dialog.style.width = width + "px";
            dialog.style.height = height + "px";
            dialog.style.setProperty("--vs-dialog-x", (right - width) + "px");
            dialog.style.setProperty("--vs-dialog-y", (bottom - height) + "px");
        }
        dialog.addEventListener("pointermove", resize);
        dialog.addEventListener("lostpointercapture", () => {
            dialog.removeEventListener("pointermove", resize);
        }, {once: true});
    });

    function dismissDialog(host) {
        const backdrop = host?.querySelector(":scope > .vs-modal-backdrop");
        if (!backdrop || reducedMotion.matches) {
            host?.replaceChildren();
            return;
        }
        // Release input immediately. A subsequent dialog can replace this
        // one without waiting for its animation or being removed with it.
        backdrop.inert = true;
        backdrop.querySelector(".vs-modal")?.animate(
            [{translate: "0 0"}, {translate: "0 .75rem"}], 120);
        const fade = backdrop.animate([{opacity: 1}, {opacity: 0}], 120);
        fade.onfinish = () => backdrop.remove();
    }

    function closeModal() {
        const nested = document.getElementById("relation-modal");
        if (nested && nested.childElementCount) {
            dismissDialog(nested);
            return;
        }
        const modal = document.getElementById("modal");
        if (modal) {
            const content = modal.querySelector("[data-close-url]");
            if (content) {
                actionFetch(content.dataset.closeUrl, {
                    method: "POST",
                    credentials: "same-origin",
                    headers: {"HX-Request": "true"},
                }).catch(() => {}); // actionFetch already reports disconnection.
            }
            dismissDialog(modal);
        }
    }

    function cancelTopModal() {
        const backdrops = Array.from(document.querySelectorAll(
            ".vs-modal-backdrop")).filter(isVisible);
        const backdrop = backdrops.at(-1);
        const cancel = backdrop?.querySelector(
            "[data-modal-cancel], [data-close-relation-modal], " +
            "[data-close-modal]");
        if (cancel && !cancel.disabled) {
            cancel.click();
            return true;
        }
        if (backdrop) {
            closeModal();
            return true;
        }
        return false;
    }

    function showShortcutHelp() {
        const host = document.getElementById("modal");
        if (!host) {
            return false;
        }
        const backdrop = document.createElement("div");
        backdrop.className = "vs-modal-backdrop";
        const dialog = document.createElement("section");
        dialog.className = "vs-modal vs-shortcut-dialog";
        dialog.setAttribute("role", "dialog");
        dialog.setAttribute("aria-modal", "true");
        dialog.setAttribute("aria-labelledby", "shortcut-help-title");
        const title = document.createElement("h2");
        title.id = "shortcut-help-title";
        title.textContent = tr("Keyboard shortcuts");
        const columns = document.createElement("div");
        columns.className = "vs-shortcut-columns";
        for (const [scope, heading] of [
            ["global", tr("Global shortcuts")],
            ["tab", tr("Tab shortcuts")],
        ]) {
            const section = document.createElement("section");
            const subtitle = document.createElement("h3");
            subtitle.textContent = heading;
            const list = document.createElement("dl");
            list.className = "vs-shortcut-list";
            for (const definition of shortcutDefinitions.filter(
                    item => item.scope === scope)) {
                const term = document.createElement("dt");
                if (definition.action === "help" && hasAssistantPanel()) {
                    term.textContent = tr(
                        "Cycle between expanded view, menu and help");
                } else if (definition.action === "global-search" &&
                        hasAssistantPanel()) {
                    term.textContent = tr(
                        "Global search or start a new assistant conversation");
                } else {
                    term.textContent = definition.label;
                }
                const description = document.createElement("dd");
                const key = document.createElement("kbd");
                key.textContent = definition.shortcut;
                description.append(key);
                list.append(term, description);
            }
            section.append(subtitle, list);
            columns.append(section);
        }
        const actions = document.createElement("div");
        actions.className = "vs-dialog-actions";
        const close = document.createElement("button");
        close.type = "button";
        close.className = "vs-button vs-button-primary";
        close.dataset.closeModal = "true";
        close.textContent = tr("Close");
        actions.append(close);
        dialog.append(title, columns, actions);
        backdrop.append(dialog);
        backdrop.addEventListener("click", function (event) {
            if (event.target === backdrop) {
                closeModal();
            }
        });
        host.replaceChildren(backdrop);
        close.focus();
        return true;
    }

    function hasAssistantPanel() {
        return Boolean(document.querySelector(
            "[data-panel-option='help']"));
    }

    function cycleShellPanel() {
        const app = document.getElementById("cassini");
        if (!app || !hasAssistantPanel()) {
            return false;
        }
        const states = ["none", "menu", "help"];
        const current = states.indexOf(app.dataset.panel);
        const next = states[current < 0 ? 0 : (current + 1) % states.length];
        const button = app.querySelector(
            `[data-panel-option="${next}"]`);
        if (!button || button.disabled) {
            return false;
        }
        captureSidebarWidth(false);
        window.clearTimeout(sidebarWidthTimer);
        sidebarWidthTimer = null;
        window.htmx.ajax("POST", button.getAttribute("hx-post"), {
            source: button,
            target: "#sidebar-host",
            swap: "outerHTML",
        });
        return true;
    }

    function matchesShortcut(event, definition) {
        return event.key.toLowerCase() === definition.key &&
            event.ctrlKey === Boolean(definition.ctrl) &&
            event.altKey === Boolean(definition.alt) &&
            event.shiftKey === Boolean(definition.shift) &&
            !event.metaKey;
    }

    function moveWorkspaceTab(direction) {
        const tabs = Array.from(document.querySelectorAll(
            "#workspace-tabs .vs-tab"));
        if (tabs.length < 2) {
            return false;
        }
        const active = tabs.findIndex(tab =>
            tab.classList.contains("vs-tab-active"));
        const index = (
            active + direction + tabs.length
        ) % tabs.length;
        tabs[index].querySelector(".vs-tab-title")?.click();
        return true;
    }

    function activateShortcut(action) {
        if (action === "help") {
            return cycleShellPanel() || showShortcutHelp();
        }
        if (action === "accesskeys") {
            document.documentElement.classList.toggle("vs-accesskeys");
            return true;
        }
        if (action === "global-search") {
            const search = document.querySelector(
                "[data-global-search-input]");
            search?.focus({preventScroll: true});
            return Boolean(search);
        }
        if (action === "previous-tab" || action === "next-tab") {
            return moveWorkspaceTab(action === "previous-tab" ? -1 : 1);
        }
        if (action === "close") {
            const close = document.querySelector(
                "#workspace-tabs .vs-tab-active .vs-tab-close");
            close?.click();
            return Boolean(close);
        }
        const screen = document.querySelector(
            ".vs-active-panel > .vs-screen");
        if (!screen) {
            return false;
        }
        if (action === "search") {
            const search = screen.querySelector(".vs-search-input");
            if (search) {
                revealSearch(search);
                return true;
            }
            const switchView = screen.querySelector(
                "[data-search-view-switch]");
            if (switchView) {
                focusSearchAfterSwap = screen.dataset.tab;
                switchView.click();
                return true;
            }
            return false;
        }
        if (action === "save" && screen.contains(document.activeElement)) {
            updatePendingSave(document.activeElement);
        }
        const target = (
            screen.querySelector(
                `.vs-toolbar-actions ` +
                `[data-shortcut-action="${action}"]`) ||
            screen.querySelector(
                `[data-shortcut-action="${action}"]`));
        if (!target || target.disabled ||
                target.closest("[disabled]")) {
            return false;
        }
        target.click();
        return true;
    }

    function focusPendingSearch() {
        if (!focusSearchAfterSwap) {
            return;
        }
        const search = document.querySelector(
            ".vs-active-panel > .vs-screen .vs-search-input");
        if (search && search.closest(".vs-screen").dataset.tab === focusSearchAfterSwap) {
            focusSearchAfterSwap = false;
            revealSearch(search);
        }
    }

    function requestConfirmation(message, {discardChanges, warning, error} = {}) {
        return new Promise(function (resolve) {
            const host = document.createElement("div");
            host.className = "vs-confirm-host";
            const backdrop = document.createElement("div");
            backdrop.className = "vs-modal-backdrop";
            const dialog = document.createElement("section");
            dialog.className = "vs-modal vs-confirm-dialog";
            dialog.setAttribute("role", "alertdialog");
            dialog.setAttribute("aria-modal", "true");
            dialog.setAttribute("aria-labelledby", "vs-confirm-title");
            dialog.setAttribute(
                "aria-describedby", "vs-confirm-description");
            const heading = document.createElement("div");
            heading.className = "vs-confirm-heading";
            const icon = document.createElement("span");
            icon.className = "vs-confirm-symbol";
            icon.setAttribute("aria-hidden", "true");
            icon.textContent = "!";
            const title = document.createElement("h2");
            title.id = "vs-confirm-title";
            title.textContent = tr(error ? "Error" : "Confirm action");
            heading.append(icon, title);
            const description = document.createElement("p");
            description.id = "vs-confirm-description";
            description.textContent = message;
            const actions = document.createElement("div");
            actions.className = "vs-dialog-actions";
            const cancel = document.createElement("button");
            cancel.type = "button";
            cancel.className = "vs-button";
            cancel.textContent = tr(error ? "Close" : discardChanges ? "Keep editing" : "Cancel");
            const accept = document.createElement("button");
            accept.type = "button";
            accept.className = "vs-button vs-button-primary";
            accept.textContent = tr(discardChanges ? "Discard" : "Continue");
            actions.append(cancel);
            if (!error) actions.append(accept);
            dialog.append(heading, description);
            let always;
            if (warning) {
                const label = document.createElement("label");
                label.className = "vs-warning-always";
                always = document.createElement("input");
                always.type = "checkbox";
                label.append(always, tr("Don't show again"));
                dialog.append(label);
            }
            dialog.append(actions);
            backdrop.append(dialog);
            host.append(backdrop);
            document.body.append(host);

            let completed = false;
            const finish = function (accepted) {
                if (completed) {
                    return;
                }
                completed = true;
                host.remove();
                resolve(accepted);
            };
            cancel.addEventListener("click", () => finish(false));
            accept.addEventListener("click", () => finish(always?.checked ? "always" : "once"));
            backdrop.addEventListener("click", function (event) {
                if (event.target === backdrop) {
                    finish(false);
                }
            });
            dialog.addEventListener("keydown", function (event) {
                if (event.key === "Escape") {
                    event.preventDefault();
                    event.stopPropagation();
                    finish(false);
                }
            });
            cancel.focus();
        });
    }

    function loadExternalScript(source, integrity) {
        const existing = document.querySelector(
            "script[src=\"" + CSS.escape(source) + "\"]");
        if (existing?.dataset.loaded === "true") {
            return Promise.resolve();
        }
        return new Promise(function (resolve, reject) {
            const script = existing || document.createElement("script");
            script.addEventListener("load", function () {
                script.dataset.loaded = "true";
                resolve();
            }, {once: true});
            script.addEventListener("error", function () {
                script.remove();
                reject(new Error(tr("The requested JavaScript library could not be loaded.")));
            }, {once: true});
            if (!existing) {
                if (integrity) {
                    script.crossOrigin = "anonymous";
                    script.integrity = integrity;
                }
                script.src = source;
                document.head.append(script);
            }
        });
    }

    function decodeBase64Text(value) {
        let encoded = String(value || "")
            .replaceAll("-", "+").replaceAll("_", "/");
        encoded += "=".repeat((4 - encoded.length % 4) % 4);
        const binary = window.atob(encoded);
        const bytes = Uint8Array.from(binary, character =>
            character.charCodeAt(0));
        return new TextDecoder("utf-8").decode(bytes);
    }

    function loadPlotly() {
        const version = "4.3.1";
        if (window.Plotly?.newPlot && window.Plotly.version === version) {
            return Promise.resolve(window.Plotly);
        }
        if (!plotlyPromise) {
            plotlyPromise = loadExternalScript(
                `https://cdn.plot.ly/plotly-${version}.min.js`,
                "sha384-2dY9TdhIWbG8s33TJPPNN2Yo8Bn2ix8Ju4MmH3wjMYGsISIpKhitUz5QB1NO15i4")
                .then(function () {
                    if (!window.Plotly?.newPlot || window.Plotly.version !== version) {
                        throw new Error(tr("Plotly could not be initialized."));
                    }
                    return window.Plotly;
                }).catch(error => {
                    plotlyPromise = null;
                    throw error;
                });
        }
        return plotlyPromise;
    }

    const chartSizes = new ResizeObserver(entries => {
        for (const {target, contentRect} of entries) {
            if (target.isConnected && contentRect.width > 0) {
                window.Plotly.Plots?.resize(target);
            }
        }
    });

    function initializeCharts(root=document) {
        for (const node of root.querySelectorAll(
                "[data-cassini-chart]:not([data-chart-initialized])")) {
            node.dataset.chartInitialized = "true";
            let chart;
            try {
                chart = JSON.parse(decodeBase64Text(
                    node.dataset.chartPayload));
            } catch (error) {
                node.textContent = tr("The chart data is not valid.");
                node.classList.add("vs-chart-error");
                continue;
            }
            if (!chart?.data?.length) {
                continue;
            }
            renderChart(node, chart).catch(error => {
                node.textContent = error.message;
                node.classList.add("vs-chart-error");
            });
        }
    }

    function chartTheme(node, layout) {
        const style = getComputedStyle(node);
        const color = name => style.getPropertyValue("--vs-" + name).trim();
        const ink = color("ink");
        const panel = color("panel");
        const line = color("line");
        const dark = {
            paper_bgcolor: panel, plot_bgcolor: panel, "font.color": ink,
            "title.font.color": ink, "legend.font.color": ink, "legend.bgcolor": panel,
            "modebar.bgcolor": panel, "modebar.color": color("muted"),
            "modebar.activecolor": color("primary"),
            "hoverlabel.bgcolor": color("panel-soft"), "hoverlabel.font.color": ink,
        };
        const axes = new Set(["xaxis", "yaxis",
            ...Object.keys(layout).filter(key => /^[xy]axis[0-9]+$/.test(key))]);
        for (const axis of axes) {
            dark[axis + ".gridcolor"] = line;
            dark[axis + ".zerolinecolor"] = color("muted");
            dark[axis + ".linecolor"] = line;
            dark[axis + ".tickfont.color"] = ink;
            dark[axis + ".title.font.color"] = ink;
        }
        return dark;
    }

    async function renderChart(node, chart) {
        const information = chart.data[0] || {};
        if (information.type === "value") {
            const value = document.createElement("strong");
            value.className = "vs-chart-value";
            value.textContent = information.value ?? "";
            node.replaceChildren(value);
            return;
        }
        if (information.type === "error") {
            const error = document.createElement("p");
            error.className = "vs-chart-error";
            error.textContent = information.message || "";
            node.replaceChildren(error);
            return;
        }
        const Plotly = await loadPlotly();
        if (!node.isConnected) return;
        const layout = Object.assign({}, chart.layout || {}, {
            autosize: true,
            separators: ",.",
            margin: Object.assign({
                t: 40, l: 40, r: 40, b: 40,
            }, chart.layout?.margin || {}),
        });
        const config = Object.assign({showSendToCloud: false}, chart.config || {}, {
            displaylogo: false,
            watermark: false,
            responsive: true,
        });
        if (node.closest(".vs-chat-content")) {
            const legend = {
                name: "toggleLegend",
                title: tr("Show/Hide legend"),
                icon: {
                    width: 24, height: 24,
                    path: "M2 3h4v4H2zM9 4h13v2H9zM2 10h4v4H2zM9 11h13v2H9z" +
                        "M2 17h4v4H2zM9 18h13v2H9z",
                },
                click: graph => Plotly.relayout(graph, {showlegend: !graph.layout.showlegend}),
            };
            config.displayModeBar = true;
            if (Array.isArray(config.modeBarButtons)) {
                config.modeBarButtons = [...config.modeBarButtons, [legend]];
            } else {
                config.modeBarButtonsToAdd = [...(config.modeBarButtonsToAdd || []), legend];
            }
        }
        // Change only colour attributes so zoom, traces and legend visibility survive.
        // Null restores Plotly defaults when the source omitted a colour.
        let light;
        const applyTheme = initial => {
            if (document.documentElement.dataset.theme !== "dark") {
                if (light) return Plotly.relayout(node, light);
                return;
            }
            const dark = chartTheme(node, layout);
            light ??= {};
            for (const [path, color] of Object.entries(dark)) {
                const keys = path.split(".");
                const key = keys.pop();
                let target = layout;
                for (const part of keys) {
                    if (initial && (!target[part] || typeof target[part] !== "object")) {
                        target[part] = typeof target[part] === "string" ? {text: target[part]} : {};
                    }
                    target = target?.[part];
                }
                light[path] = target?.[key] ?? null;
                if (initial) target[key] = color;
            }
            if (!initial) return Plotly.relayout(node, dark);
        };
        const initialTheme = document.documentElement.dataset.theme;
        applyTheme(true);
        await Plotly.newPlot(node, chart.data, layout, config);
        if (node.dataset.graphActions && node.on) {
            const actions = JSON.parse(node.dataset.graphActions);
            node.on("plotly_click", event => {
                const point = event.points[0];
                const action = actions[point.pointNumber ?? point.i];
                if (action) {
                    window.htmx.ajax("POST", action.url, {
                        target: "#workspace", swap: "outerHTML",
                        values: {selection: JSON.stringify(action.selection)},
                    });
                }
            });
        }
        if (node.isConnected) {
            node._cassiniTheme = () => applyTheme(false);
            if (initialTheme !== document.documentElement.dataset.theme) await node._cassiniTheme();
        }
        if (!node.isConnected) {
            Plotly.purge(node);
        } else if (node.closest(".vs-chat-content")) {
            chartSizes.observe(node);
        }
    }

    function loadMonaco() {
        if (window.CassiniMonaco?.editor) {
            return Promise.resolve(window.CassiniMonaco);
        }
        if (!document.querySelector("link[data-monaco-icons]")) {
            const stylesheet = document.createElement("link");
            stylesheet.rel = "stylesheet";
            stylesheet.href = "https://cdn.jsdelivr.net/npm/" +
                "vscode-codicons@0.0.17/dist/codicon.min.css";
            stylesheet.dataset.monacoIcons = "true";
            document.head.append(stylesheet);
        }
        if (!monacoPromise) {
            monacoPromise = import(
                "https://cdn.jsdelivr.net/npm/monaco-editor-core@0.55.1/+esm");
        }
        return monacoPromise;
    }

    function initializeCodeEditors(root=document) {
        for (const widget of root.querySelectorAll(
                "[data-code-widget]:not([data-code-initialized])")) {
            widget.dataset.codeInitialized = "true";
            const source = widget.querySelector("[data-code-source]");
            const host = widget.querySelector("[data-code-editor]");
            if (!source || !host) {
                continue;
            }
            loadMonaco().then(function (monaco) {
                if (!widget.isConnected) {
                    return;
                }
                const editor = monaco.editor.create(host, {
                    value: source.value || "",
                    language: widget.dataset.codeLanguage || "plaintext",
                    theme: document.documentElement.dataset.theme === "dark"
                        ? "vs-dark" : "vs",
                    readOnly: widget.dataset.codeReadonly === "true",
                    automaticLayout: true,
                });
                widget._cassiniEditor = editor;
                source.classList.add("vs-code-source-ready");
                editor.getModel().onDidChangeContent(function () {
                    source.value = editor.getValue();
                    source.dispatchEvent(new Event("input", {bubbles: true}));
                });
                editor.onDidBlurEditorText(function () {
                    if (source.value !== (
                            source.dataset.serverValue ?? source.defaultValue)) {
                        source.dispatchEvent(new Event(
                            "change", {bubbles: true}));
                    }
                });
                if (monaco.KeyMod && monaco.KeyCode) {
                    editor.addCommand(
                        monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS,
                        function () {
                            if (source.value !== (source.dataset.serverValue ?? source.defaultValue)) {
                                source.dispatchEvent(new Event("change", {bubbles: true}));
                            }
                            window.setTimeout(function () {
                                document.querySelector(
                                    "[data-shortcut-action='save']" +
                                    ":not([disabled])")?.click();
                            }, 0);
                        });
                }
            }).catch(function (error) {
                widget.dataset.codeInitialized = "error";
                host.textContent = error.message;
                host.classList.add("vs-code-error");
            });
        }
    }

    function initializePane(handle) {
        const pane = handle.parentElement;
        const horizontal = pane.classList.contains("vs-hpaned");
        const axis = horizontal ? "clientX" : "clientY";
        const size = horizontal ? "clientWidth" : "clientHeight";
        const key = "cassini.pane." + pane.dataset.pane;
        const direction = horizontal && getComputedStyle(pane).direction === "rtl" ? -1 : 1;
        let ratio;
        function setRatio(value, save=false) {
            ratio = Math.min(.9, Math.max(.1, value));
            pane.style.setProperty("--vs-split", ratio);
            handle.setAttribute("aria-valuenow", Math.round(ratio * 100));
            if (save) {
                try { sessionStorage.setItem(key, ratio); } catch {}
            }
        }

        let saved;
        try { saved = Number(sessionStorage.getItem(key)); } catch {}
        const position = pane.dataset.position;
        const available = pane[size] - handle[size];
        // Tryton specifies the initial divider position in pixels.
        if (!saved && position && available <= 0) return;
        setRatio(saved || (position && Number.isFinite(Number(position))
            ? Number(position) / available : .5));

        let drag;
        handle.addEventListener("pointerdown", event => {
            if (event.button !== 0 || drag) return;
            event.preventDefault();
            handle.setPointerCapture(event.pointerId);
            drag = {id: event.pointerId, start: event[axis], ratio,
                size: pane[size] - handle[size]};
        });
        handle.addEventListener("pointermove", event => {
            if (drag?.id !== event.pointerId) return;
            setRatio(drag.ratio + direction * (event[axis] - drag.start) / drag.size);
        });
        handle.addEventListener("pointercancel", event => {
            if (drag?.id !== event.pointerId) return;
            setRatio(drag.ratio);
            drag = null;
        });
        handle.addEventListener("lostpointercapture", event => {
            if (drag?.id !== event.pointerId) return;
            setRatio(ratio, true);
            drag = null;
        });
        handle.addEventListener("dblclick", () => setRatio(.5, true));
        handle.addEventListener("keydown", event => {
            const step = direction * (event.shiftKey ? .01 : .05);
            if (event.key === (horizontal ? "ArrowLeft" : "ArrowUp")) {
                setRatio(ratio - step, true);
            } else if (event.key === (horizontal ? "ArrowRight" : "ArrowDown")) {
                setRatio(ratio + step, true);
            } else if (event.key === "Home") setRatio(0, true);
            else if (event.key === "End") setRatio(1, true);
            else return;
            event.preventDefault();
            event.stopPropagation();
        });
    }

    document.addEventListener("click", event => {
        const tool = event.target.closest("[data-richtext-tag]");
        if (!tool) return;
        const tag = tool.dataset.richtextTag;
        const source = tool.closest(".vs-richtext")?.querySelector("textarea");
        if (!source || source.disabled || !["b", "i", "u", "s"].includes(tag)) return;
        const start = source.selectionStart;
        const end = source.selectionEnd;
        const text = source.value.slice(start, end);
        // Keep the source as text. Never insert record markup into the page.
        source.setRangeText(`<${tag}>${text}</${tag}>`, start, end);
        source.focus();
        source.setSelectionRange(start + 3, end + 3);
        source.dispatchEvent(new Event("input", {bubbles: true}));
    });

    function initializeDynamicWidgets(root=document) {
        initializeMarkdownBlocks(root, "[data-document-markdown]");
        root.querySelectorAll(".vs-pane-handle:not([aria-valuenow])").forEach(initializePane);
        // HTMX's intersect trigger keeps the detached table alive when
        // the user opens a form before scrolling to the last row.
        for (const loader of root.querySelectorAll(".vs-tree-loader")) {
            if (loader._cassiniObserver) continue;
            const observer = new IntersectionObserver(entries => {
                if (!loader.isConnected || !entries.some(entry => entry.isIntersecting)) return;
                observer.disconnect();
                window.htmx.trigger(loader, "cassini-tree-visible");
            }, {root: loader.closest(".vs-main")});
            loader._cassiniObserver = observer;
            observer.observe(loader);
        }
        initializeCharts(root);
        initializeCodeEditors(root);
    }

    function cassiniDatabasePrefix() {
        const database = window.location.pathname.split("/")
            .filter(Boolean)[0] || "";
        return "/" + database;
    }

    function configureQZ(qz) {
        if (!qzConfigured) {
            qz.security.setCertificatePromise(
                function (resolve, reject) {
                    fetch("/cassini-qz/certificate.txt", {
                        cache: "no-store",
                    }).then(function (response) {
                        if (!response.ok) {
                            throw new Error(response.statusText);
                        }
                        return response.text();
                    }).then(resolve, reject);
                });
            qz.security.setSignatureAlgorithm("SHA512");
            qz.security.setSignaturePromise(function (toSign) {
                return function (resolve, reject) {
                    fetch(cassiniDatabasePrefix() +
                            "/printer/sign_message", {
                        method: "POST",
                        cache: "no-cache",
                        credentials: "same-origin",
                        headers: {"Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"},
                        body: JSON.stringify({request: toSign}),
                    }).then(function (response) {
                        if (!response.ok) {
                            throw new Error(response.statusText);
                        }
                        return response.text();
                    }).then(resolve, reject);
                };
            });
            qzConfigured = true;
        }
        return qz;
    }

    function loadQZ() {
        if (window.qz?.print) {
            return Promise.resolve(configureQZ(window.qz));
        }
        if (!qzPromise) {
            qzPromise = loadExternalScript("/cassini-qz/qz-tray.js")
                .then(function () {
                    const qz = window.qz;
                    if (!qz?.print) {
                        throw new Error(tr("QZ Tray could not be initialized."));
                    }
                    return configureQZ(qz);
                });
        }
        return qzPromise;
    }

    function blobToBase64(blob) {
        return new Promise(function (resolve, reject) {
            const reader = new FileReader();
            reader.addEventListener("load", function () {
                resolve(String(reader.result).split(",").pop());
            }, {once: true});
            reader.addEventListener("error", reject, {once: true});
            reader.readAsDataURL(blob);
        });
    }

    async function printWithQZ(blob, reportType, printerName) {
        const qz = await loadQZ();
        const connected = qz.websocket.isActive();
        if (!connected) {
            await qz.websocket.connect();
        }
        try {
            const printer = await qz.printers.find(printerName);
            const configuration = qz.configs.create(printer);
            let data;
            if (reportType === "pdf") {
                data = [{
                    type: "pixel", format: "pdf", flavor: "base64",
                    data: await blobToBase64(blob),
                }];
            } else if (["png", "jpg", "jpeg", "gif", "svg", "webp"]
                    .includes(reportType.toLowerCase())) {
                data = [{
                    type: "pixel", format: "image", flavor: "base64",
                    data: await blobToBase64(blob),
                }];
            } else {
                const buffer = new Uint8Array(await blob.arrayBuffer());
                let text = "";
                for (let offset = 0; offset < buffer.length; offset += 8192) {
                    text += String.fromCharCode(...buffer.slice(
                        offset, offset + 8192));
                }
                if (["zpl", "epl", "tec", "TECSV4_B", "TECFV4_B",
                        "ZEBRA_B"].includes(reportType)) {
                    data = [{
                        type: "raw", format: "command", flavor: "plain",
                        data: text,
                    }];
                } else {
                    data = [{
                        type: "pixel", format: "html", flavor: "plain",
                        data: new TextDecoder("utf-8").decode(buffer),
                    }];
                }
            }
            await qz.print(configuration, data);
        } finally {
            if (!connected && qz.websocket.isActive()) {
                await qz.websocket.disconnect();
            }
        }
    }

    function responseFilename(response, fallback) {
        const disposition = response.headers.get("Content-Disposition") || "";
        const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
        if (encoded) {
            return decodeURIComponent(encoded[1]);
        }
        const plain = disposition.match(/filename="([^"]+)"/i);
        return plain ? plain[1] : fallback;
    }

    function downloadBlob(blob, filename) {
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = filename;
        link.hidden = true;
        document.body.append(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    listen(document, "click", event => {
        const button = event.target.closest("button[data-minairo-download]");
        if (!button) return;
        const code = button.form.querySelector(".vs-wizard-content textarea").value;
        downloadBlob(new Blob([code], {type: "text/plain;charset=utf-8"}), "minairo.txt");
        button.form.querySelector("button[data-modal-cancel]").click();
    });

    async function downloadOrPrint(url, accepted = []) {
        const response = await actionFetch(url, {
            credentials: "same-origin",
            headers: accepted.length ? {"X-Cassini-Warnings": accepted.join(",")} : {},
        });
        if (response.headers.has("X-Cassini-Warning")) {
            const warning = await response.json();
            const message = [warning.message, warning.description].filter(Boolean).join("\n\n");
            const choice = await requestConfirmation(message, {warning: true});
            if (!choice) return;
            const prefix = choice === "always" ? "always:" : "";
            return downloadOrPrint(url, [...accepted, prefix + encodeURIComponent(warning.name)]);
        }
        const reportType = response.headers.get("X-Cassini-Report-Type");
        if (!response.ok || response.redirected || !reportType) {
            const plain = response.headers.get("Content-Type")?.startsWith("text/plain");
            const message = response.status === 400 && plain && !response.redirected
                ? await response.text() : tr("The server could not complete this action.");
            return requestConfirmation(message, {error: true});
        }
        const filename = responseFilename(
            response, "report." + reportType);
        const blob = await response.blob();
        if (response.headers.get("X-Cassini-Direct-Print") !== "true") {
            downloadBlob(blob, filename);
            return;
        }
        let printerName = "";
        try {
            printerName = decodeBase64Text(
                response.headers.get("X-Cassini-Printer") || "");
        } catch (error) {
            printerName = filename.replace(/\.[^.]+$/, "");
        }
        try {
            await printWithQZ(blob, reportType, printerName);
        } catch (error) {
            showClientNotice(tr("Direct printing failed: %(error)s", {
                error: error.message,
            }), true);
            downloadBlob(blob, filename);
        }
    }

    function startDownloads(detail) {
        const urls = detail && detail.urls ? detail.urls : [];
        for (const url of urls) {
            qzPrintQueue = qzPrintQueue
                .catch(() => undefined)
                .then(() => downloadOrPrint(url))
                .catch(error => showClientNotice(error.message, true));
        }
    }

    function openURLs(detail) {
        const urls = detail && detail.urls ? detail.urls : [];
        for (const url of urls) {
            window.open(url, "_blank", "noreferrer,noopener");
        }
    }

    async function shareTab(button) {
        const response = await actionFetch(button.dataset.shareTab, {cache: "no-store"});
        const plain = response.headers.get("content-type")?.startsWith("text/plain");
        if (response.redirected || !response.ok || !plain) {
            throw new Error(plain && [400, 404].includes(response.status)
                ? await response.text() : tr("The server could not complete this action."));
        }
        const url = new URL(await response.text(), window.location.href).href;
        const data = {
            title: button.dataset.shareTitle || document.title,
            url: url,
        };
        if (navigator.share) {
            try {
                await navigator.share(data);
                return;
            } catch (error) {
                if (error.name === "AbortError") {
                    return;
                }
            }
        }
        try {
            await navigator.clipboard.writeText(url);
            showClientNotice(tr("Copied to the clipboard."));
        } catch {
            // Some browsers require a fresh user gesture after the request.
            window.prompt(button.textContent.trim(), url);
        }
    }

    function scheduleNoticeDismissal() {
        const host = document.getElementById("notifications");
        const notice = host && host.lastElementChild;
        if (!notice || notice.classList.contains("vs-copy-pending")) {
            return;
        }
        window.setTimeout(function () {
            if (notice.parentElement === host) {
                notice.remove();
            }
        }, 8000);
    }

    function pushPreference({pushScope, pushUser}) {
        return "cassini.push.dismissed:" + pushScope + pushUser;
    }

    let pushActive = false;
    async function offerPush() {
        const url = document.getElementById("cassini")?.dataset.pushUrl;
        if (!url || !window.Notification || !window.PushManager ||
                !navigator.serviceWorker || document.querySelector(".vs-push-offer")) return;
        const response = await fetch(url, {
            method: "POST", headers: {"X-Cassini-Push": "setup"},
            redirect: "error", cache: "no-store",
        });
        if (!response.ok) return;
        const options = await response.json();
        if (!options || document.querySelector(".vs-push-offer")) return;
        const key = pushPreference(options);
        let preference;
        try { preference = localStorage.getItem(key); } catch {}
        // A Tryton session can outlive the browser subscription or vice versa.
        // Restore only this account's previously granted device opt-in.
        const enabled = options.pushEnabled === "true";
        if (Notification.permission === "granted" &&
                (enabled || preference === "enabled")) {
            const registration = await navigator.serviceWorker.getRegistration(options.pushScope);
            const subscription = registration?.scope === new URL(options.pushScope, location.href).href
                && await registration.pushManager.getSubscription();
            if (enabled && subscription) {
                pushActive = true;
                return;
            }
            const restore = document.createElement("button");
            Object.assign(restore.dataset, options, {pushEnabled: "false"});
            await changePushSubscription(restore, true);
            return;
        }
        // Browser permission is shared by the origin. A new Tryton account
        // still needs its own opt-in through the user menu.
        if (Notification.permission !== "default" || enabled || preference) return;
        const dialog = document.createElement("dialog");
        dialog.className = "vs-push-offer";
        const message = document.createElement("p");
        message.id = "vs-push-question";
        message.textContent = tr("Do you want to receive Tryton notifications on this device?");
        dialog.setAttribute("aria-labelledby", message.id);
        dialog.append(message);
        const cancel = document.createElement("button");
        cancel.className = "vs-button";
        cancel.textContent = tr("Not now");
        cancel.onclick = () => dialog.close();
        dialog.onclose = () => dialog.remove();
        const enable = document.createElement("button");
        enable.className = "vs-button vs-button-primary";
        enable.textContent = tr("Enable notifications on this device");
        Object.assign(enable.dataset, options);
        enable.onclick = () => {
            // Request permission directly in the click, before any await.
            changePushSubscription(enable);
            dialog.close();
        };
        const actions = document.createElement("div");
        actions.className = "vs-dialog-actions";
        actions.append(cancel, enable);
        dialog.append(actions);
        document.body.append(dialog);
        dialog.showModal();
        // Remember the offer even on Escape, reload or a declined permission.
        try { localStorage.setItem(key, "dismissed"); } catch {}
    }

    listen(window, "appinstalled", () => offerPush().catch(() => {}));

    async function changePushSubscription(button, restoring = false) {
        const {pushScope: scope, pushKey: key, pushEnabled} = button.dataset;
        const enable = pushEnabled !== "true";
        button.disabled = true;
        try {
            if (enable && (!window.Notification || !window.PushManager ||
                    !navigator.serviceWorker)) {
                showClientNotice(tr("This browser does not support push notifications."), true);
                return;
            }
            if (enable && Notification.permission === "denied") {
                showClientNotice(tr("To receive notifications, allow them in your browser or device settings."), true);
                return;
            }
            if (enable && Notification.permission !== "granted" &&
                    await Notification.requestPermission() !== "granted") {
                showClientNotice(tr("Notification permission was denied."), true);
                return;
            }
            const registration = enable
                ? await navigator.serviceWorker.register(scope + "push-worker.js", {scope})
                : await navigator.serviceWorker?.getRegistration(scope);
            if (enable) await navigator.serviceWorker.ready;
            const manager = registration?.scope === new URL(scope, location.href).href
                ? registration.pushManager : null;
            let subscription = await manager?.getSubscription();
            const send = data => fetch(scope + "push/device", {
                method: "POST", redirect: "error",
                headers: {"Content-Type": "application/json", "X-Cassini-Push": "1"},
                body: JSON.stringify(data),
            });
            let result;
            if (enable) {
                if (subscription) result = await send(subscription);
                if (!subscription || result.status === 409) {
                    if (subscription) await subscription.unsubscribe();
                    const bytes = atob(key.replaceAll("-", "+").replaceAll("_", "/"));
                    subscription = await manager.subscribe({
                        userVisibleOnly: true,
                        applicationServerKey: Uint8Array.from(bytes, c => c.charCodeAt(0)),
                    });
                    result = await send(subscription);
                    if (!result.ok) await subscription.unsubscribe();
                }
            } else {
                result = await send({enabled: false});
                if (result.ok) await subscription?.unsubscribe();
            }
            if (result.status !== 204) throw new Error("Push subscription");
            try {
                const key = pushPreference(button.dataset);
                localStorage.setItem(key, enable ? "enabled" : "dismissed");
            } catch {}
            pushActive = enable;
            button.dataset.pushEnabled = String(enable);
            if (button.matches('[role="switch"]')) {
                button.setAttribute("aria-checked", String(enable));
            }
            if (!restoring) showClientNotice(enable ? tr("Notifications enabled on this device.")
                : tr("Notifications disabled on this device."));
            return true;
        } catch {
            if (!restoring) showClientNotice(tr("Could not change push notifications."), true);
        } finally {
            button.disabled = false;
        }
    }

    function openPushNotification(id) {
        const shell = document.getElementById("cassini")?.dataset.shellUrl;
        if (!shell || !Number.isSafeInteger(id) || id < 1) return;
        const url = new URL(shell, location.href);
        url.pathname = url.pathname.replace(/\/app$/, "/notification/" + id + "/open");
        window.htmx.ajax("POST", url.pathname, {target: "#cassini", swap: "outerHTML"});
    }

    if (window.isSecureContext && "serviceWorker" in navigator) {
        try {
            listen(navigator.serviceWorker, "message", event => {
                if (event.origin === location.origin &&
                        event.data?.type === "cassini-notification") {
                    openPushNotification(event.data.id);
                }
            });
        } catch (error) {
            // Browsers can deny service worker access in private sessions.
            if (error.name !== "SecurityError") throw error;
        }
    }

    function showClientNotice(message, error) {
        const host = document.getElementById("notifications");
        if (!host) {
            return;
        }
        const notice = document.createElement("div");
        notice.className = "vs-notice" +
            (error ? " vs-notice-error" : "");
        notice.textContent = message;
        host.replaceChildren(notice);
        scheduleNoticeDismissal();
    }

    let mermaidPromise;
    let diagramNumber = 0;
    let tabulatorPromise;

    async function renderAssistantBlock(code) {
        const source = code.parentElement;
        const text = code.textContent.trim();
        const widget = document.createElement("div");
        try {
            if (code.classList.contains("language-screen")) {
                if (!code.closest("[data-document-markdown]") || code.closest(".vs-document-preview") ||
                        text.length > 65536) return;
                await window.htmx.ajax("POST", cassiniDatabasePrefix() + "/cassini/document/screen", {
                    source, target: source, swap: "outerHTML",
                    values: {definition: text, owner: source.dataset.owner,
                        slot: source.dataset.slot},
                });
                return;
            }
            if (code.classList.contains("language-mermaid")) {
                // Do not let a reply override Mermaid's security settings.
                if (!text || /^(---|\s*%%\{)/m.test(text)) return;
                if (!mermaidPromise) {
                    mermaidPromise = loadExternalScript(
                        "https://cdn.jsdelivr.net/npm/mermaid@11.12.2/dist/mermaid.min.js"
                    ).then(() => {
                        window.mermaid.initialize({
                            startOnLoad: false,
                            securityLevel: "strict",
                            suppressErrorRendering: true,
                        });
                        return window.mermaid;
                    }).catch(error => {
                        mermaidPromise = null;
                        throw error;
                    });
                }
                const mermaid = await mermaidPromise;
                if (!source.isConnected) return;
                const {svg} = await mermaid.render(
                    "cassini-diagram-" + ++diagramNumber, text);
                const image = new Image();
                image.className = "vs-chat-diagram";
                image.alt = text;
                image.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
                await image.decode();
                source.replaceWith(image);
                return;
            }

            const payload = JSON.parse(text);
            if (code.classList.contains("language-chart")) {
                if (!Array.isArray(payload?.data) || !payload.data[0]) return;
                payload.layout = {showlegend: false, ...payload.layout};
                delete payload.layout.width;
                widget.className = "vs-chart";
                widget.dataset.cassiniChart = "true";
                widget.dataset.chartInitialized = "true";
                source.replaceWith(widget);
                await renderChart(widget, payload);
                return;
            }

            const {columns, data} = payload;
            if (!Array.isArray(columns) || !columns.length || !Array.isArray(data)
                    || !columns.every(column => typeof column?.title === "string"
                        && typeof column.field === "string" && column.field)
                    || !data.every(row => row && typeof row === "object"
                        && !Array.isArray(row))) return;

            // Keep field paths, formatters and other options out of model control.
            const rows = data.map(row => {
                const values = {};
                columns.forEach(({field}, index) => {
                    const value = Object.hasOwn(row, field) ? row[field] : null;
                    if (value !== null && typeof value === "object") {
                        throw new TypeError("Expected a scalar table cell");
                    }
                    values["col" + index] = value;
                });
                return values;
            });
            if (!tabulatorPromise) {
                const link = document.createElement("link");
                link.rel = "stylesheet";
                const base = "https://cdn.jsdelivr.net/npm/tabulator-tables@6.3.1/dist/";
                link.crossOrigin = "anonymous";
                link.integrity = "sha384-p6hY5g6BjbrEVoCLwj4gZMkotMaHdQrPkd4S0vRpErDxL9/kvjyaUIq/S9RAPQfL";
                link.href = base + "css/tabulator.min.css";
                const styles = new Promise((resolve, reject) => {
                    link.onload = resolve;
                    link.onerror = reject;
                    document.head.append(link);
                });
                tabulatorPromise = Promise.all([
                    styles,
                    loadExternalScript(base + "js/tabulator.min.js",
                        "sha384-SKSq3cuuVWdfrjtLz9wNlqE0bMc903yMS5zGnFtwvfddplgxa1hywtiLyw1CbSHO"),
                ]).catch(error => {
                    link.remove();
                    tabulatorPromise = null;
                    throw error;
                });
            }
            await tabulatorPromise;
            if (!source.isConnected) return;
            source.replaceWith(widget);
            widget._cassiniTable = new window.Tabulator(widget, {
                data: rows,
                layout: "fitColumns",
                maxHeight: "60vh",
                columns: columns.map(({title}, index) => ({
                    title,
                    field: "col" + index,
                    titleFormatter: "plaintext",
                    formatter: "plaintext",
                    headerFilter: "input",
                    headerFilterPlaceholder: "",
                    minWidth: 100,
                })),
            });
        } catch {
            // Incomplete replies and failed library loads remain readable.
            if (widget.classList.contains("js-plotly-plot")) {
                window.Plotly.purge(widget);
            }
            widget.replaceWith(source);
        }
    }

    // Handle both Markdown links and the grouped references rendered by Tryton.
    listen(document, "click", event => {
        const link = event.target.closest("#assistant-chat a[href]:not([hx-post]):not([download])");
        if (!link || event.defaultPrevented || event.button !== 0 ||
                event.altKey || event.shiftKey || event.ctrlKey || event.metaKey) return;
        const chat = link.closest("#assistant-chat");
        const url = new URL(link.href);
        if (!["http:", "https:"].includes(url.protocol) ||
                (url.origin !== location.origin && url.host !== chat.dataset.trytonHost)) return;
        const match = /^#([^/]+)\/model\/([\w.-]+)(?:\/(\d+))?(?:;(.*))?$/.exec(url.hash);
        if (!match || match[1] !== encodeURIComponent(chat.dataset.database)) return;
        const [, , model, record, query] = match;
        const params = new URLSearchParams(query);
        const path = owner.document.getElementById("cassini").dataset.shellUrl
            .replace(/app$/, "open/" + model);
        event.preventDefault();
        owner.htmx.ajax("POST", record ? path + "/" + record : path, {
            target: "#workspace", swap: "outerHTML",
            values: record ? {} : {
                domain: params.get("domain") || "[]",
                search_value: params.get("search_value") || "[]",
            },
        });
    });

    function initializeMarkdownBlocks(panel, selector = "[data-chat-markdown]") {
        for (const code of panel.querySelectorAll(selector + " pre > code[class]")) {
            if (code.dataset.initialized) continue;
            code.dataset.initialized = "true";
            renderAssistantBlock(code);
        }
    }

    function openCobrowsingPopup() {
        const host = document.getElementById("modal");
        if (!host) {
            return;
        }
        const backdrop = document.createElement("div");
        backdrop.className = "vs-modal-backdrop";
        const dialog = document.createElement("section");
        dialog.className = "vs-modal vs-cobrowsing-modal";
        dialog.setAttribute("role", "dialog");
        dialog.setAttribute("aria-modal", "true");
        dialog.setAttribute("aria-labelledby", "cobrowsing-title");
        const title = document.createElement("h2");
        title.id = "cobrowsing-title";
        title.textContent = tr("Support");
        const message = document.createElement("p");
        message.textContent = tr(
            "Start a support session by sharing the current browser tab.");
        const actions = document.createElement("div");
        actions.className = "vs-dialog-actions vs-cobrowsing-actions";
        const cancel = document.createElement("button");
        cancel.type = "button";
        cancel.className = "vs-button";
        cancel.dataset.closeModal = "true";
        cancel.textContent = tr("Cancel");
        const accept = document.createElement("button");
        accept.type = "button";
        accept.className = "vs-button vs-button-primary";
        accept.dataset.startCobrowse = "true";
        accept.textContent = tr("OK");
        actions.append(cancel, accept);
        dialog.append(title, message, actions);
        backdrop.append(dialog);
        host.replaceChildren(backdrop);
        cancel.focus();
    }

    function initializeSurfly() {
        if (window.Surfly &&
                typeof window.Surfly.session === "function") {
            return Promise.resolve(window.Surfly);
        }
        if (surflyPromise) {
            return surflyPromise;
        }
        surflyPromise = new Promise(function (resolve, reject) {
            const initialize = function () {
                if (!window.Surfly ||
                        typeof window.Surfly.init !== "function") {
                    reject(new Error(tr(
                        "Remote assistance did not load.")));
                    return;
                }
                window.Surfly.init({
                    widget_key: "1030e18fa0f34d1f87fbdcdefb7ee4fd",
                    private_session: true,
                    require_password: false,
                    key_combo_to_start: false,
                }, function (result) {
                    if (result && result.success) {
                        resolve(window.Surfly);
                    } else {
                        reject(new Error(tr(
                            "Remote assistance could not be initialized.")));
                    }
                });
            };
            const existing = document.querySelector(
                "script[data-cassini-surfly]");
            if (existing) {
                existing.addEventListener("load", initialize, {once: true});
                existing.addEventListener(
                    "error",
                    () => reject(new Error(tr(
                        "Remote assistance did not load."))),
                    {once: true});
                return;
            }
            const script = document.createElement("script");
            script.src = "https://surfly.com/surfly.js";
            script.async = true;
            script.dataset.cassiniSurfly = "true";
            script.addEventListener("load", initialize, {once: true});
            script.addEventListener(
                "error",
                () => reject(new Error(tr(
                    "Remote assistance did not load."))),
                {once: true});
            document.head.append(script);
        }).catch(function (error) {
            surflyPromise = null;
            throw error;
        });
        return surflyPromise;
    }

    function chatFileInput(button) {
        return button.closest("[data-chat-form]")?.querySelector(
            "[data-chat-files]");
    }

    function addChatFiles(input, files) {
        if (!input || !files?.length) {
            return;
        }
        const transfer = new DataTransfer();
        for (const file of Array.from(input.files || [])) {
            transfer.items.add(file);
        }
        for (const file of Array.from(files)) {
            if (transfer.files.length >= 30) {
                showClientNotice(tr(
                    "A maximum of 30 attachments is allowed."), true);
                break;
            }
            transfer.items.add(file);
        }
        input.files = transfer.files;
        renderChatFiles(input);
    }

    function renderChatFiles(input) {
        const container = input.closest("[data-chat-form]")?.querySelector(
            "[data-uploaded-files]");
        if (!container) {
            return;
        }
        container.replaceChildren();
        Array.from(input.files || []).forEach(function (file, index) {
            const item = document.createElement("span");
            item.className = "vs-uploaded-file";
            item.append(document.createTextNode(file.name));
            const remove = document.createElement("button");
            remove.type = "button";
            remove.dataset.removeChatFile = String(index);
            remove.setAttribute("aria-label", tr(
                "Remove %(file)s", {file: file.name}));
            remove.textContent = "×";
            item.append(remove);
            container.append(item);
        });
    }

    function removeChatFile(button) {
        const input = chatFileInput(button);
        if (!input) {
            return;
        }
        const removed = Number(button.dataset.removeChatFile);
        const transfer = new DataTransfer();
        Array.from(input.files || []).forEach(function (file, index) {
            if (index !== removed) {
                transfer.items.add(file);
            }
        });
        input.files = transfer.files;
        renderChatFiles(input);
    }

    async function captureScreenshot(button) {
        if (!navigator.mediaDevices?.getDisplayMedia) {
            showClientNotice(tr(
                "Screen capture is not available."), true);
            return;
        }
        let stream;
        try {
            stream = await navigator.mediaDevices.getDisplayMedia({
                video: true,
            });
            const video = document.createElement("video");
            video.srcObject = stream;
            await video.play();
            const canvas = document.createElement("canvas");
            canvas.width = video.videoWidth;
            canvas.height = video.videoHeight;
            canvas.getContext("2d").drawImage(video, 0, 0);
            const blob = await new Promise(resolve => {
                canvas.toBlob(resolve, "image/png");
            });
            if (blob) {
                addChatFiles(chatFileInput(button), [
                    new File(
                        [blob], "screenshot-" + Date.now() + ".png",
                        {type: "image/png"}),
                ]);
            }
        } catch (error) {
            if (error.name !== "NotAllowedError") {
                showClientNotice(tr(
                    "The screenshot could not be captured."), true);
            }
        } finally {
            stream?.getTracks().forEach(track => track.stop());
        }
    }

    async function toggleScreenRecording(button) {
        const active = chatRecorders.get(button);
        if (active) {
            active.recorder.stop();
            return;
        }
        if (!navigator.mediaDevices?.getDisplayMedia ||
                !window.MediaRecorder) {
            showClientNotice(tr(
                "Screen recording is not available."), true);
            return;
        }
        try {
            const stream = await navigator.mediaDevices.getDisplayMedia({
                video: true,
                audio: true,
            });
            const chunks = [];
            const recorder = new MediaRecorder(stream);
            chatRecorders.set(button, {recorder, stream});
            button.classList.add("vs-recording");
            recorder.addEventListener("dataavailable", event => {
                if (event.data.size) {
                    chunks.push(event.data);
                }
            });
            recorder.addEventListener("stop", function () {
                stream.getTracks().forEach(track => track.stop());
                chatRecorders.delete(button);
                button.classList.remove("vs-recording");
                if (chunks.length) {
                    const blob = new Blob(chunks, {
                        type: recorder.mimeType || "video/webm",
                    });
                    addChatFiles(chatFileInput(button), [
                        new File(
                            [blob], "recording-" + Date.now() + ".webm",
                            {type: blob.type}),
                    ]);
                }
            }, {once: true});
            stream.getVideoTracks()[0]?.addEventListener(
                "ended", () => {
                    if (recorder.state !== "inactive") {
                        recorder.stop();
                    }
                });
            recorder.start();
        } catch (error) {
            if (error.name !== "NotAllowedError") {
                showClientNotice(tr(
                    "The recording could not be started."), true);
            }
        }
    }

    listen(document, "submit", event => {
        const button = event.target.querySelector("[data-help-voice]");
        const capture = voiceRecorders.get(button);
        if (capture) {
            event.preventDefault();
            event.stopImmediatePropagation();
            if (capture.recorder.state === "recording") {
                capture.send = true;
                capture.recorder.stop();
            }
        }
    }, true);

    async function toggleVoiceRecording(button) {
        const active = voiceRecorders.get(button);
        if (active) {
            if (active.recorder.state === "recording") {
                active.recorder.stop();
            }
            return;
        }
        if (!navigator.mediaDevices?.getUserMedia ||
                !window.MediaRecorder) {
            showClientNotice(tr(
                "Speech recognition is not available."), true);
            return;
        }
        let stream, audio, frame, waveform;
        button.disabled = true;
        try {
            stream = await navigator.mediaDevices.getUserMedia({
                audio: true,
            });
            if (!button.isConnected) {
                stream.getTracks().forEach(track => track.stop());
                return;
            }
            const chunks = [];
            const recorder = new MediaRecorder(stream);
            const capture = {recorder, send: false};
            voiceRecorders.set(button, capture);
            waveform = document.createElement("canvas");
            waveform.className = "vs-voice-waveform";
            waveform.setAttribute("role", "img");
            waveform.setAttribute("aria-label", tr("Listening to the microphone"));
            const form = button.closest("form");
            const message = form.querySelector("#message");
            message.before(waveform);
            const canvas = waveform.getContext("2d");
            if (window.AudioContext && canvas) {
                audio = new AudioContext();
                const analyser = audio.createAnalyser();
                analyser.fftSize = 512;
                audio.createMediaStreamSource(stream).connect(analyser);
                const samples = new Uint8Array(analyser.fftSize);
                canvas.strokeStyle = getComputedStyle(message).color;
                canvas.lineWidth = 3;
                function draw() {
                    if (!button.isConnected) {
                        if (recorder.state === "recording") {
                            recorder.stop();
                        }
                        return;
                    }
                    analyser.getByteTimeDomainData(samples);
                    canvas.clearRect(0, 0, waveform.width, waveform.height);
                    canvas.beginPath();
                    samples.forEach((value, i) => canvas.lineTo(
                        i * waveform.width / samples.length,
                        value * waveform.height / 256));
                    canvas.stroke();
                    frame = requestAnimationFrame(draw);
                }
                frame = requestAnimationFrame(draw);
            }
            const send = form.querySelector("[data-chat-send]");
            const controls = [button, send];
            const titles = controls.map(control => control.title);
            function setRecording(recording) {
                form.classList.toggle("vs-voice-active", recording);
                button.classList.toggle("vs-recording", recording);
                controls.forEach((control, index) => {
                    control.title = recording ?
                        control.dataset.recordingTitle : titles[index];
                    control.setAttribute("aria-label", control.title);
                });
            }
            recorder.addEventListener("dataavailable", event => {
                if (event.data.size) {
                    chunks.push(event.data);
                }
            });
            recorder.addEventListener("stop", async function () {
                stream.getTracks().forEach(track => track.stop());
                cancelAnimationFrame(frame);
                waveform.remove();
                audio?.close();
                setRecording(false);
                const url = form.closest("#help-panel")?.dataset.transcribeUrl;
                if (!chunks.length || !message.isConnected || !url) {
                    voiceRecorders.delete(button);
                    return;
                }
                button.disabled = send.disabled = true;
                form.setAttribute("aria-busy", "true");
                let text;
                try {
                    const data = new FormData();
                    data.append("audio", new Blob(chunks, {
                        type: recorder.mimeType || "audio/webm",
                    }), "voice.webm");
                    const response = await actionFetch(url, {
                        method: "POST",
                        credentials: "same-origin",
                        body: data,
                    });
                    if (!response.ok) {
                        throw new Error(await response.text());
                    }
                    text = (await response.json()).text?.trim();
                } catch (error) {
                    showClientNotice(tr(
                        "The audio could not be transcribed."), true);
                    return;
                } finally {
                    voiceRecorders.delete(button);
                    button.disabled = send.disabled = false;
                    form.removeAttribute("aria-busy");
                }
                if (!message.isConnected) return;
                if (text) {
                    message.value = [message.value.trim(), text].filter(Boolean).join(" ");
                    message.dispatchEvent(new Event("input", {bubbles: true}));
                }
                if (capture.send && text) {
                    form.requestSubmit();
                } else {
                    message.focus();
                }
            }, {once: true});
            recorder.start();
            setRecording(true);
        } catch (error) {
            stream?.getTracks().forEach(track => track.stop());
            cancelAnimationFrame(frame);
            audio?.close();
            waveform?.remove();
            button.classList.remove("vs-recording");
            voiceRecorders.delete(button);
            if (error.name !== "NotAllowedError") {
                showClientNotice(tr(
                    "The microphone could not be started."), true);
            }
        } finally {
            button.disabled = false;
        }
    }

    async function speakAssistant(panel, force) {
        if (!panel || (!speechEnabled && !force)) {
            return;
        }
        const messages = panel.querySelectorAll(
            ".vs-chat-assistant [data-chat-markdown]");
        const text = messages.length ?
            messages[messages.length - 1].textContent.trim() : "";
        if (!text || (!force && text === lastSpokenText)) {
            return;
        }
        try {
            const data = new FormData();
            data.set("text", text);
            const response = await fetch(panel.dataset.speechUrl, {
                method: "POST",
                credentials: "same-origin",
                body: data,
            });
            if (!response.ok) {
                throw new Error(await response.text());
            }
            const audio = new Audio(URL.createObjectURL(
                await response.blob()));
            audio.addEventListener("ended", function () {
                URL.revokeObjectURL(audio.src);
            }, {once: true});
            await audio.play();
            lastSpokenText = text;
        } catch (error) {
            speechEnabled = false;
            panel.querySelector("[data-help-speech]")?.classList.remove(
                "vs-recording");
            showClientNotice(tr(
                "The assistant voice is not available."), true);
        }
    }

    const chatPositions = new Map();
    let chatScroll;

    function trackChatScroll(chat, sent) {
        const output = chat.querySelector("#chat-output");
        const id = chat.dataset.conversation;
        if (!output || !id) return;
        const key = chatPositionKey(chat);
        const items = Array.from(output.querySelectorAll("[data-chat-item]"));
        let saved = chatPositions.get(key);
        if (!chatPositions.has(key)) {
            try {
                saved = JSON.parse(sessionStorage.getItem(key));
            } catch {
                // In-memory positions still work when storage is disabled.
            }
        }
        // A missing anchor means follow the latest reply.
        let anchor = !sent && saved && items.find(item => item.dataset.chatItem === saved.id);
        let offset = saved?.offset || 0;
        let lastTop;

        // The temporary padding compensating for the sliding mobile header
        // belongs to the viewport, not to the stored message position.
        function readingTop() {
            return output.getBoundingClientRect().top +
                (mobileScreen?.screen === output ? mobileScreen.offset : 0);
        }

        function remember() {
            if (!output.clientHeight || output.scrollTop === lastTop) return;
            lastTop = output.scrollTop;
            if (output.scrollHeight - output.clientHeight - lastTop <= 2) {
                anchor = null;
                return;
            }
            const top = readingTop();
            anchor = items.find(item => item.getBoundingClientRect().bottom > top);
            if (anchor) offset = anchor.getBoundingClientRect().top - top;
        }

        function restore() {
            if (!output.clientHeight) return;
            output.scrollTop = anchor ? output.scrollTop +
                anchor.getBoundingClientRect().top - readingTop() - offset
                : output.scrollHeight;
            lastTop = output.scrollTop;
            // Restoring the reading position is not a swipe.
            scrollStarts.set(output, lastTop);
        }

        function save() {
            if (lastTop === undefined) return;
            remember();
            const position = anchor ? {id: anchor.dataset.chatItem, offset} : null;
            chatPositions.set(key, position);
            try {
                if (position) sessionStorage.setItem(key, JSON.stringify(position));
                else sessionStorage.removeItem(key);
            } catch {
                // Never store message content.
            }
        }

        // Markdown, charts, fonts and the sidebar width can settle later.
        const observer = new ResizeObserver(restore);
        observer.observe(output);
        for (const child of output.children) observer.observe(child);
        output.addEventListener("scroll", remember, {passive: true});
        chatScroll = {chat, observer, save};
        restore();
    }

    listen(window, "pagehide", () => chatScroll?.save());
    listen(document, "htmx:beforeCleanupElement", event => {
        if (!chatScroll || event.detail.elt !== chatScroll.chat) return;
        chatScroll.save();
        chatScroll.observer.disconnect();
        chatScroll = null;
    });

    // On iOS browser controls and the keyboard can shrink and pan the
    // visual viewport independently of the fixed layout viewport.
    function fitMobileViewport() {
        const viewport = window.visualViewport;
        if (!viewport || viewport.scale !== 1) return;
        const style = document.documentElement.style;
        style.setProperty("--vs-viewport-top", viewport.offsetTop + "px");
        style.setProperty("--vs-viewport-height", viewport.height + "px");
    }
    if (window.visualViewport) {
        listen(window.visualViewport, "resize", fitMobileViewport);
        listen(window.visualViewport, "scroll", fitMobileViewport);
        fitMobileViewport();
    }

    // Measure wrapped lines at the available width, without a scrollbar
    // narrowing the text or the placeholder expanding an empty composer.
    function sizeChatInput(input) {
        if (!input) return;
        input.rows = 1;
        if (!input.value) return;
        input.style.overflowY = "hidden";
        const extra = input.scrollHeight - input.clientHeight;
        if (extra > 0) {
            const line = parseFloat(getComputedStyle(input).lineHeight);
            input.rows = Math.min(4, 1 + Math.round(extra / line));
        }
        input.style.removeProperty("overflow-y");
    }

    function initializeHelp(sent = false) {
        const panel = document.getElementById("help-panel");
        if (!panel) {
            return;
        }
        const chat = panel.querySelector("#assistant-chat");
        if (!chat || chat.dataset.initialized) return;
        if (detached) {
            const other = popup?.document.getElementById("assistant-chat");
            if (other && other.dataset.conversation !== chat.dataset.conversation) {
                popup.cassiniAssistant.reloadHelp();
            }
            return;
        }
        if (pendingDraft) {
            if (pendingDraft.key === chatPositionKey(chat)) restoreChat(pendingDraft);
            pendingDraft = null;
        }
        chat.dataset.initialized = "true";
        sizeChatInput(chat.querySelector(".vs-chat-message-input"));
        initializeMarkdownBlocks(panel);
        trackChatScroll(chat, sent);
        const speech = panel.querySelector("[data-help-speech]");
        speech?.classList.toggle("vs-recording", speechEnabled);
        if (speechEnabled) {
            speakAssistant(panel, false);
        }
        if (!compactLayout.matches && !document.activeElement?.matches(
                "input, textarea, select, [contenteditable=true]")) {
            panel.querySelector("#message")?.focus({preventScroll: true});
        }
    }

    function createCalendarEvent(day, y) {
        const values = {};
        if (day.dataset.timed && y != null) {
            const origin = day.querySelector(".vs-calendar-hour").getBoundingClientRect().top;
            values.minute = Math.floor((y - origin) / 15) * 15;
            if (values.minute < 0 || values.minute >= 1440) return;
        }
        window.htmx.ajax("POST", day.dataset.newSlot, {
            source: day, target: day.closest(".vs-calendar").dataset.newTarget,
            swap: "outerHTML", values,
        });
    }

    listen(document, "dblclick", event => {
        const day = event.target.closest("[data-new-slot]");
        if (!day || event.target.closest("article, button")) return;
        createCalendarEvent(day, event.target.closest("h3") ? null : event.clientY);
    });

    // Touch browsers do not consistently synthesize dblclick.
    let calendarTap;
    listen(document, "touchend", event => {
        const previous = calendarTap;
        calendarTap = null;
        const day = event.target.closest("[data-new-slot]");
        if (!day || event.touches.length || !event.cancelable ||
                event.target.closest("article, button")) return;
        const {clientX: x, clientY: y} = event.changedTouches[0];
        if (previous?.day === day && event.timeStamp - previous.time < 350 &&
                Math.hypot(x - previous.x, y - previous.y) < 20) {
            event.preventDefault();
            createCalendarEvent(day, event.target.closest("h3") ? null : y);
        } else {
            calendarTap = {day, x, y, time: event.timeStamp};
        }
    }, {passive: false});

    listen(document, "keydown", event => {
        if (event.key === "Enter" && !event.repeat && event.target.matches("[data-new-slot]")) {
            event.preventDefault();
            createCalendarEvent(event.target);
        }
    });

    // The grid uses wall-clock days. The server applies the user's timezone
    // and validates the resulting instant before writing the record.
    function changeCalendarEvent(card, resize, days, minutes) {
        const url = resize ? card.dataset.resizeUrl : card.dataset.dropUrl;
        if (!url || (!days && !minutes)) return;
        window.htmx.ajax("POST", url, {
            source: card, target: card.closest(".vs-calendar").dataset.eventTarget,
            swap: "outerHTML", values: {days, minutes},
        });
    }

    listen(document, "keydown", event => {
        const handle = event.target.closest(".vs-calendar-resize");
        if (!handle || !["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
        event.preventDefault();
        const step = ["ArrowLeft", "ArrowUp"].includes(event.key) ? -1 : 1;
        const timed = handle.closest("[data-timed]") && ["ArrowUp", "ArrowDown"].includes(event.key);
        changeCalendarEvent(handle.closest(".vs-calendar-event"), true,
            timed ? 0 : step, timed ? step * 15 : 0);
    });

    listen(document, "pointerdown", event => {
        const card = event.target.closest(".vs-calendar-event[data-drop-url]");
        if (!card || !event.isPrimary || event.button !== 0) return;
        const resize = Boolean(event.target.closest(".vs-calendar-resize"));
        const requireHold = compactLayout.matches && !resize;
        const source = card.closest("[data-calendar-day]");
        const grid = source.parentElement;
        const ghost = document.createElement("div");
        ghost.className = "vs-calendar-ghost";
        const startY = event.clientY - source.getBoundingClientRect().top;
        let target, days, minutes;
        function move(e) {
            if (e.pointerId !== event.pointerId) return;
            if (!ghost.isConnected) {
                if (requireHold) {
                    if (rowPress?.row !== card || !rowPress.held || !rowPress.moved) return;
                } else if (Math.hypot(e.clientX - event.clientX, e.clientY - event.clientY) < 5) {
                    return;
                }
                // Release a drag on the card, never on its title button.
                card.setPointerCapture(e.pointerId);
                document.body.append(ghost);
            }
            target?.classList.remove("vs-calendar-target");
            target = document.elementFromPoint(e.clientX, e.clientY)?.closest("[data-calendar-day]");
            ghost.style.left = e.clientX + 10 + "px";
            ghost.style.top = e.clientY + 10 + "px";
            if (!target || target.parentElement !== grid) {
                target = null;
                ghost.textContent = "×";
                return;
            }
            target.classList.add("vs-calendar-target");
            days = (Date.parse(target.dataset.calendarDay) - Date.parse(source.dataset.calendarDay)) / 86400000;
            minutes = source.dataset.timed ?
                Math.round((e.clientY - target.getBoundingClientRect().top - startY) / 15) * 15 : 0;
            const delta = minutes ? " " + (minutes > 0 ? "+" : "") + minutes + " min" : "";
            ghost.textContent = (resize ? "↕ " : "→ ") + target.dataset.calendarDay + delta;
        }
        function finish(e) {
            if (e.pointerId !== event.pointerId) return;
            document.removeEventListener("pointermove", move);
            document.removeEventListener("pointerup", finish);
            document.removeEventListener("pointercancel", finish);
            if (!ghost.isConnected) return;
            ghost.remove();
            target?.classList.remove("vs-calendar-target");
            if (e.type === "pointerup" && target) {
                changeCalendarEvent(card, resize, days, minutes);
            }
        }
        document.addEventListener("pointermove", move);
        document.addEventListener("pointerup", finish);
        document.addEventListener("pointercancel", finish);
    });

    function treeRowFromEvent(event, allowFieldControls) {
        if (event.target.closest(
                ".vs-select-column, .vs-drag-column, " +
                "button, a, summary, details") ||
                (!allowFieldControls && event.target.closest(
                    "input, select, textarea, label, " +
                    "[contenteditable='true']"))) {
            return null;
        }
        return event.target.closest(".vs-row");
    }

    // Stop native range selection before the browser paints it. Ordinary
    // drags and text selection inside editors keep their default behaviour.
    listen(document, "mousedown", event => {
        if (event.button !== 0 ||
                !(event.shiftKey || event.ctrlKey || event.metaKey)) return;
        const row = treeRowFromEvent(event, false);
        if (!row?.dataset.rowSelectionKind && !row?.hasAttribute("data-relation-search-row")) return;
        event.preventDefault();
        window.getSelection()?.removeAllRanges();
    });

    function syncTreeSelection(root) {
        for (const input of root.querySelectorAll("input[data-partial-selection]")) {
            input.indeterminate = true;
            delete input.dataset.partialSelection;
        }
        const heading = root.matches?.("[data-selected-count]") ? root :
            root.querySelector?.(".vs-window-heading[data-selected-count]");
        if (!heading) return;
        const table = heading.closest(".vs-screen[data-view='tree']")?.querySelector(
            ".vs-table-wrap > table");
        const all = table?.querySelector("thead input[name='selected']");
        if (!all) return;
        const count = Number(heading.dataset.selectedCount);
        const pageCount = Number(heading.dataset.pageSelected);
        all.checked = pageCount > 0 && pageCount === Number(heading.dataset.selectionSize);
        all.indeterminate = count > 0 && !all.checked;
        const copy = table.querySelector("[data-copy-selected-records]");
        if (copy) copy.disabled = !count;
    }

    function selectTreeRow(row, event, delay) {
        const selectionKind = row.dataset.rowSelectionKind;
        const multipleSelection =
            selectionKind === "screen" || selectionKind === "relation";
        const selection = markTreeRowSelected(
            row, event, multipleSelection);
        window.clearTimeout(rowClickTimer);
        rowClickTimer = window.setTimeout(function () {
            if (row.dataset.rowSelectUrl) {
                const values = {};
                if (multipleSelection && selection) {
                    values.selection = JSON.stringify(selection.records);
                    values.current = selection.current;
                    if (selectionKind === "relation") {
                        values.item = row.dataset.record;
                        values.mode = "row";
                    } else if (!event.shiftKey && (event.ctrlKey || event.metaKey)) {
                        values.keep_unloaded = true;
                    }
                }
                window.htmx.ajax("POST", row.dataset.rowSelectUrl, {
                    source: row,
                    target: row.dataset.rowSelectTarget,
                    swap: row.dataset.rowSelectSwap,
                    values,
                }).then(() => {
                    // The sticky actions can land under the pointer between
                    // clicks. Keep the row reachable for the double-click.
                    if (selectionKind !== "screen" || event.type !== "click" ||
                            !row.dataset.rowOpenUrl || !row.isConnected) return;
                    const actions = row.closest(".vs-table-wrap")?.querySelector(
                        ":scope > .vs-tree-multiple-actions");
                    if (!actions || !actions.contains(
                            document.elementFromPoint(event.clientX, event.clientY))) return;
                    actions.style.visibility = "hidden";
                    window.setTimeout(() => actions.style.removeProperty("visibility"), 400);
                });
            }
            rowClickTimer = null;
        }, delay);
    }

    function markTreeRowSelected(row, event, multiple, checkbox=null) {
        const tree = row.closest(".vs-table-wrap");
        if (!tree) {
            return null;
        }
        const table = row.closest("table");
        const picker = table.classList.contains("vs-relation-search-table");
        const selector = picker ? "td.vs-select-column input[name='value']" :
            "td.vs-select-column input[name='selected']";
        const rows = Array.from(table?.tBodies[0]?.rows || []).filter(
            candidate => candidate.matches(".vs-row"));
        let current = rows.find(
            candidate => candidate.classList.contains("vs-row-current"));
        let selected = new Set(rows.filter(candidate => {
            const checkbox = candidate.querySelector(selector);
            return checkbox?.checked;
        }));
        if (checkbox) {
            if (checkbox.closest("thead")) {
                selected = new Set(checkbox.checked ? rows : []);
                current = checkbox.checked ? rows[0] : null;
            } else {
                current = checkbox.checked ? row : rows.find(item => selected.has(item));
            }
        } else if (multiple && event.shiftKey) {
            current = current || rows[0];
            const start = rows.indexOf(current);
            const end = rows.indexOf(row);
            const first = Math.min(start, end);
            const last = Math.max(start, end);
            selected = new Set(rows.slice(first, last + 1));
        } else if (multiple && (event.ctrlKey || event.metaKey)) {
            if (selected.has(row)) {
                selected.delete(row);
                current = rows.find(candidate => selected.has(candidate));
            } else {
                selected.add(row);
                current = row;
            }
        } else {
            selected = new Set([row]);
            current = row;
        }
        for (const candidate of rows) {
            const isSelected = selected.has(candidate);
            candidate.classList.toggle("vs-row-selected", isSelected);
            candidate.classList.toggle("vs-row-current", candidate === current);
            if (candidate.classList.contains("vs-x2many-row")) {
                candidate.classList.toggle("vs-x2many-row-current", candidate === current);
            }
            const checkbox = candidate.querySelector(selector);
            if (checkbox) {
                checkbox.checked = isSelected;
            }
        }
        if (row.dataset.rowSelectionKind === "relation" && !checkbox) {
            const toolbar = tree.closest(".vs-x2many-panel")?.querySelector(
                ":scope > .vs-x2many-menu .vs-x2many-toolbar");
            const badge = toolbar?.querySelector(".vs-x2many-badge");
            const position = rows.indexOf(current) + 1;
            if (badge) {
                const index = current?.dataset.treePosition ?? (position || "_");
                const size = badge.dataset.treeSize ?? rows.length;
                badge.textContent = badge.title = index + " / " + size;
            }
            const previous = toolbar?.querySelector("[data-x2many-action='previous']");
            const next = toolbar?.querySelector("[data-x2many-action='next']");
            const restore = toolbar?.querySelector("[data-restore-selection]");
            if (restore) restore.disabled = !rows.some(candidate =>
                selected.has(candidate) && candidate.hasAttribute("data-pending-relation"));
            if (previous) previous.disabled = position <= 1;
            if (next) next.disabled = !position || position >= rows.length;
        }
        const header = table.closest(".vs-o2m-dialog")?.querySelector(".vs-relation-dialog-header");
        if (header?.querySelector("[data-relation-switch]")) {
            header.querySelector("[data-relation-switch]").disabled =
                !current || current.hasAttribute("data-pending-relation");
            for (const action of header.querySelectorAll("[data-picker-action]")) {
                action.disabled = !rows.some(candidate => selected.has(candidate) &&
                    candidate.hasAttribute("data-pending-relation") ===
                        (action.dataset.pickerAction === "undelete"));
            }
        }
        const copy = table.querySelector("[data-copy-selected-records]");
        if (copy) copy.disabled = !selected.size;
        const selectAll = table.querySelector(picker ? "[data-relation-select-all]" :
            "thead .vs-select-column input[name='selected']");
        if (selectAll) {
            selectAll.checked = Boolean(rows.length) &&
                selected.size === rows.length;
            selectAll.indeterminate = Boolean(selected.size) &&
                selected.size < rows.length;
        }
        return {
            records: rows.filter(candidate => selected.has(candidate)).map(
                candidate => candidate.dataset.record),
            current: current?.dataset.record || "",
        };
    }

    let treeDragState = null;

    function clearTreeDropState() {
        if (!treeDragState) {
            return;
        }
        treeDragState.target?.classList.remove(
            "vs-row-drop-" + treeDragState.position);
        treeDragState.row.classList.remove("vs-row-dragging");
        treeDragState = null;
    }

    listen(document, "dragstart", function (event) {
        const handle = event.target.closest?.("[data-tree-drag-handle]");
        const row = handle?.closest(".vs-row");
        const tree = row?.closest("[data-tree-reorder]");
        if (!handle || !row || !tree || !event.dataTransfer) {
            return;
        }
        treeDragState = {tree: tree, row: row, target: null, position: null};
        row.classList.add("vs-row-dragging");
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", row.dataset.record || "");
        event.dataTransfer.setDragImage(row, 8, 8);
    });

    function markTreeDrop(target, y, inside) {
        const state = treeDragState;
        if (target === state.row ||
                target?.closest("[data-tree-reorder]") !== state.tree) target = null;
        const rect = target?.getBoundingClientRect();
        const position = !target ? null :
            inside && state.tree.dataset.treeChildren === "true" ? "inside" :
            y < rect.top + rect.height / 2 ? "before" : "after";
        if (state.target !== target || state.position !== position) {
            state.target?.classList.remove("vs-row-drop-" + state.position);
            target?.classList.add("vs-row-drop-" + position);
            state.target = target;
            state.position = position;
        }
    }

    listen(document, "dragover", function (event) {
        if (!treeDragState) return;
        markTreeDrop(event.target.closest?.(".vs-row"), event.clientY,
            event.ctrlKey || event.metaKey);
        if (!treeDragState.target) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
    });

    function moveTreeRow() {
        const state = treeDragState;
        if (!state?.target) return clearTreeDropState();
        const action = state.tree.querySelector("[data-tree-move-action]");
        const source = state.row.dataset.record;
        const target = state.target.dataset.record;
        const position = state.position;
        clearTreeDropState();
        if (!action || !source || !target || !position) {
            return;
        }
        const values = {target: target, position: position};
        values[
            action.dataset.treeMoveKind === "relation" ? "item" : "record"
        ] = source;
        action.setAttribute("hx-vals", JSON.stringify(values));
        action.click();
    }

    listen(document, "drop", event => {
        if (!treeDragState?.target) return;
        event.preventDefault();
        moveTreeRow();
    });

    // Touch browsers do not reliably start an HTML drag. Capture only the
    // handle so swiping the rest of the row still scrolls the list.
    listen(document, "pointerdown", start => {
        if (start.pointerType !== "touch" || !start.isPrimary) return;
        const handle = start.target.closest("[data-tree-drag-handle]");
        const row = handle?.closest(".vs-row");
        const tree = row?.closest("[data-tree-reorder]");
        if (!tree) return;
        start.preventDefault();
        if (handle.hasPointerCapture(start.pointerId) ||
                start.target.hasPointerCapture(start.pointerId)) {
            handle.setPointerCapture(start.pointerId);
        }
        const controller = new AbortController();
        const options = {signal: controller.signal};
        let frame, point;
        const scrollers = [];
        for (let node = tree; node; node = node.parentElement) {
            if (node.scrollHeight > node.clientHeight &&
                    /auto|scroll/.test(getComputedStyle(node).overflowY)) scrollers.push(node);
        }
        function update() {
            frame = null;
            if (!tree.isConnected || treeDragState?.row !== row) return finish();
            const {clientX: x, clientY: y} = point;
            for (const node of scrollers) {
                const rect = node.getBoundingClientRect();
                const distance = y - Math.max(0, rect.top) < 44 ?
                    y - Math.max(0, rect.top) - 44 : Math.max(0, y - Math.min(innerHeight, rect.bottom) + 44);
                if (!distance) continue;
                const top = node.scrollTop;
                node.scrollTop += Math.sign(distance) * Math.min(14, Math.ceil(Math.abs(distance) / 3));
                if (node.scrollTop !== top) {
                    frame = requestAnimationFrame(update);
                    break;
                }
            }
            markTreeDrop(document.elementFromPoint(x, y)?.closest(".vs-row"), y,
                x - start.clientX > 64);
        }
        function finish(event) {
            if (event && event.pointerId !== start.pointerId) return;
            controller.abort();
            cancelAnimationFrame(frame);
            if (treeDragState?.row !== row) return;
            if (event?.type === "pointerup" && tree.isConnected) {
                markTreeDrop(document.elementFromPoint(event.clientX, event.clientY)
                    ?.closest(".vs-row"), event.clientY, event.clientX - start.clientX > 64);
                moveTreeRow();
            } else clearTreeDropState();
        }
        document.addEventListener("pointermove", event => {
            if (event.pointerId !== start.pointerId) return;
            if (!point) {
                if (Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) < 5) return;
                treeDragState = {tree, row};
                row.classList.add("vs-row-dragging");
            }
            point = event;
            if (!frame) frame = requestAnimationFrame(update);
        }, options);
        document.addEventListener("pointerup", finish, options);
        document.addEventListener("pointercancel", finish, options);
        handle.addEventListener("lostpointercapture", finish, options);
        window.addEventListener("blur", () => finish(), options);
    });

    listen(document, "dragend", clearTreeDropState);

    function addCSVSelectedField(list, field, label) {
        if (!list || !field || Array.from(list.children).some(
                item => item.dataset.csvSelectedField === field)) {
            return;
        }
        const item = document.createElement("li");
        item.className = "vs-csv-selected-field";
        item.draggable = true;
        item.dataset.csvSelectedField = field;
        const handle = document.createElement("span");
        handle.className = "vs-csv-drag-handle";
        handle.textContent = "⋮⋮";
        handle.setAttribute("aria-hidden", "true");
        const text = document.createElement("span");
        text.textContent = label || field;
        const input = document.createElement("input");
        input.type = "hidden";
        input.name = "fields";
        input.value = field;
        item.append(handle, text, input);
        list.append(item);
    }

    function applyCSVExportProfile(button) {
        const form = button.closest("[data-csv-dialog='export']");
        const list = form?.querySelector("[data-csv-selected-list]");
        if (!form || !list) {
            return;
        }
        let profile;
        try {
            profile = JSON.parse(button.dataset.csvProfile || "{}");
        } catch (error) {
            return;
        }
        form.querySelectorAll("[data-csv-profile]").forEach(candidate => {
            candidate.classList.toggle("vs-selected", candidate === button);
        });
        list.replaceChildren();
        (profile.fields || []).forEach(field => {
            addCSVSelectedField(list, field.name, field.label);
        });
        const id = form.querySelector("[name='profile_id']");
        const name = form.querySelector("[name='export_name']");
        const records = form.querySelector("[name='records']");
        const header = form.querySelector("[name='header']");
        const ignore = form.querySelector("[name='ignore_search_limit']");
        if (id) {
            id.value = profile.id || "";
        }
        if (name) {
            name.value = profile.name || "";
        }
        if (records) {
            records.value = profile.records || "selected";
        }
        if (header) {
            header.checked = Boolean(profile.header);
        }
        if (ignore) {
            ignore.checked = Boolean(profile.ignore_search_limit);
        }
    }

    listen(document, "click", function (event) {
        const expand = event.target.closest?.("[data-csv-expand]");
        if (expand) {
            const target = expand.getAttribute("hx-target");
            const host = target ? document.querySelector(target) :
                expand.closest(".vs-csv-field")?.querySelector(
                    ":scope > .vs-csv-field-children");
            if (host) {
                host.hidden = !host.hidden;
                expand.classList.toggle("vs-expanded", !host.hidden);
            }
            return;
        }
        const choice = event.target.closest?.("[data-csv-field-choice]");
        if (choice) {
            const allFields = choice.closest(".vs-csv-all-fields");
            if (!(event.ctrlKey || event.metaKey)) {
                allFields?.querySelectorAll(
                    "[data-csv-field-choice].vs-selected").forEach(
                    selected => selected.classList.remove("vs-selected"));
            }
            choice.classList.toggle("vs-selected");
            return;
        }
        const add = event.target.closest?.("[data-csv-add]");
        if (add) {
            const form = add.closest("[data-csv-dialog]");
            const list = form?.querySelector("[data-csv-selected-list]");
            form?.querySelectorAll(
                "[data-csv-field-choice].vs-selected").forEach(choice => {
                addCSVSelectedField(
                    list, choice.dataset.csvField,
                    choice.dataset.csvLabel || choice.textContent.trim());
                choice.classList.remove("vs-selected");
            });
            return;
        }
        const selected = event.target.closest?.(
            "[data-csv-selected-field]");
        if (selected) {
            const list = selected.closest("[data-csv-selected-list]");
            if (!(event.ctrlKey || event.metaKey)) {
                list?.querySelectorAll(
                    "[data-csv-selected-field].vs-selected").forEach(
                    item => item.classList.remove("vs-selected"));
            }
            selected.classList.toggle("vs-selected");
            return;
        }
        const remove = event.target.closest?.("[data-csv-remove]");
        if (remove) {
            remove.closest("[data-csv-dialog]")?.querySelectorAll(
                "[data-csv-selected-field].vs-selected").forEach(
                item => item.remove());
            return;
        }
        const clear = event.target.closest?.("[data-csv-clear]");
        if (clear) {
            clear.closest("[data-csv-dialog]")?.querySelector(
                "[data-csv-selected-list]")?.replaceChildren();
            return;
        }
        const profile = event.target.closest?.("[data-csv-profile]");
        if (profile) {
            applyCSVExportProfile(profile);
        }
    });

    listen(document, "dblclick", function (event) {
        const choice = event.target.closest?.("[data-csv-field-choice]");
        if (!choice) {
            return;
        }
        const list = choice.closest("[data-csv-dialog]")?.querySelector(
            "[data-csv-selected-list]");
        addCSVSelectedField(
            list, choice.dataset.csvField,
            choice.dataset.csvLabel || choice.textContent.trim());
        choice.classList.remove("vs-selected");
    });

    let csvDraggedField = null;
    listen(document, "dragstart", function (event) {
        const item = event.target.closest?.("[data-csv-selected-field]");
        if (!item || !event.dataTransfer) {
            return;
        }
        csvDraggedField = item;
        item.classList.add("vs-dragging");
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData(
            "text/plain", item.dataset.csvSelectedField || "");
    });
    listen(document, "dragover", function (event) {
        if (!csvDraggedField) {
            return;
        }
        const target = event.target.closest?.("[data-csv-selected-field]");
        if (!target || target === csvDraggedField ||
                target.parentElement !== csvDraggedField.parentElement) {
            return;
        }
        event.preventDefault();
        const rectangle = target.getBoundingClientRect();
        target.parentElement.insertBefore(
            csvDraggedField,
            event.clientY < rectangle.top + rectangle.height / 2
                ? target : target.nextSibling);
    });
    listen(document, "drop", function (event) {
        if (csvDraggedField) {
            event.preventDefault();
        }
    });
    listen(document, "dragend", function () {
        csvDraggedField?.classList.remove("vs-dragging");
        csvDraggedField = null;
    });
    listen(document.body, "cassini-csv-autodetected", function () {
            const skip = document.querySelector(
                "[data-csv-dialog='import'] [name='skip']");
            if (skip) {
                skip.value = "1";
            }
        });

    function attachmentDropTarget(event) {
        return event.target.closest?.("[data-attachment-drop]");
    }

    listen(document, 'dragenter', function (event) {
        const target = attachmentDropTarget(event);
        if (!target || !Array.from(
                event.dataTransfer?.types || []).includes("Files")) {
            return;
        }
        event.preventDefault();
        target.classList.add("vs-attachment-drop-active");
    });

    listen(document, 'dragover', function (event) {
        const target = attachmentDropTarget(event);
        if (!target || !Array.from(
                event.dataTransfer?.types || []).includes("Files")) {
            return;
        }
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
        target.classList.add("vs-attachment-drop-active");
    });

    listen(document, 'dragleave', function (event) {
        const target = attachmentDropTarget(event);
        if (target && !target.contains(event.relatedTarget)) {
            target.classList.remove("vs-attachment-drop-active");
        }
    });

    listen(document, 'drop', function (event) {
        const target = attachmentDropTarget(event);
        if (!target || !event.dataTransfer?.files?.length) {
            return;
        }
        event.preventDefault();
        target.classList.remove("vs-attachment-drop-active");
        const input = target.querySelector("[data-attachment-input]");
        if (!input) {
            return;
        }
        input.files = event.dataTransfer.files;
        input.dispatchEvent(new Event("change", {bubbles: true}));
    });

    function setTableColumnPixels(table) {
        const columns = Array.from(table.querySelectorAll(
            ":scope > colgroup > col"));
        // Measure before writing so earlier columns cannot redistribute
        // space or trigger a layout for each subsequent column.
        const widths = columns.map(column => column.getBoundingClientRect().width);
        columns.forEach((column, index) => {
            column.style.width = widths[index] + "px";
        });
        table.style.width = widths.reduce((sum, width) => sum + width, 0) + "px";
        return columns;
    }

    function buttonWidthKey(column) {
        return "cassini.buttonWidth." + column.dataset.columnButton + "." +
            Math.round(window.screen.width || window.innerWidth);
    }

    function persistTableColumnWidths(table) {
        const url = table.dataset.columnResizeUrl;
        const model = table.dataset.columnModel;
        if (!url || !model) {
            return;
        }
        // Tryton only stores widths for model fields, never for actions.
        for (const column of table.querySelectorAll(":scope > colgroup > col[data-column-button]")) {
            const width = Math.round(column.getBoundingClientRect().width);
            try { localStorage.setItem(buttonWidthKey(column), width); } catch {}
        }
        const widths = {};
        for (const column of table.querySelectorAll(
                ":scope > colgroup > col[data-column-field]")) {
            const name = column.dataset.columnField;
            const occurrence = Number(column.dataset.columnOccurrence || 1);
            if (!name || !Number.isInteger(occurrence) || occurrence < 1) {
                continue;
            }
            if (!widths[name]) {
                widths[name] = [];
            }
            while (widths[name].length < occurrence) {
                widths[name].push(null);
            }
            widths[name][occurrence - 1] = Math.round(
                column.getBoundingClientRect().width);
        }
        const data = new FormData();
        data.set("model", model);
        data.set("widths", JSON.stringify(widths));
        data.set(
            "screen_width",
            Math.round(window.screen.width || window.innerWidth));
        actionFetch(url, {
            method: "POST",
            body: data,
            credentials: "same-origin",
            headers: {"HX-Request": "true"},
        }).then(function (response) {
            if (!response.ok) {
                throw new Error(tr(
                    "Could not save the column widths."));
            }
        }).catch(function () {
            showClientNotice(tr(
                "Could not save the column widths."), true);
        });
    }

    // Measure only the hovered cell, using its current column width.
    listen(document, "pointerover", event => {
        if (event.pointerType === "touch") return;
        const content = event.target.closest?.(".vs-tree-content, .vs-rec-name");
        if (!content || content.hasAttribute("title") ||
                content.querySelector(":scope > .vs-field > .vs-x2many-panel")) return;
        const value = content.querySelector(
            ":scope > .vs-value, .vs-field-compact :is(input[type=text], textarea)") || content;
        if (content.scrollWidth <= content.clientWidth &&
                value.scrollWidth <= value.clientWidth &&
                value.scrollHeight <= value.clientHeight) return;
        const text = treeCellText(content);
        if (!text) return;
        content.title = text;
        content.addEventListener("pointerleave", () => {
            content.removeAttribute("title");
        }, {once: true});
    });

    function treeCellText(cell) {
        // innerText omits text whose layout is deferred by content-visibility.
        const panel = cell.querySelector(".vs-field-compact > .vs-x2many-panel");
        if (panel) {
            const rows = panel.querySelectorAll(
                ":scope > .vs-x2many-content > .vs-table-wrap > table > tbody > tr[data-rec-name]");
            return Array.from(rows, row => row.dataset.recName).join(", ");
        }
        const text = cell.querySelector(".vs-tree-text:only-child");
        if (text) return text.textContent;
        const field = cell.querySelector(".vs-field-compact");
        if (!field) {
            const content = cell.querySelector(".vs-tree-content");
            return (cell.hasAttribute("data-name-cell") && content ? content : cell).innerText;
        }
        const controls = field.querySelectorAll(
            "input:not([type=hidden], [type=password], .vs-password input, [type=file]), textarea, select");
        const values = [];
        for (const control of controls) {
            if (!control.getClientRects().length &&
                    !cell.closest('.vs-table[data-layout="name"]')) continue;
            if (control.type === "checkbox") {
                values.push(control.checked ? "✓" : "");
            } else if (control instanceof HTMLSelectElement) {
                values.push(Array.from(control.selectedOptions,
                    option => option.text).join(", "));
            } else {
                values.push(control.value);
            }
        }
        return values.length ? values.join(" ") : cell.innerText;
    }

    // A row click need not focus anything, and selecting rows can replace
    // the whole relation panel. Keep its stable ID across that swap.
    let copyPanelId;
    listen(document, "pointerdown", event => {
        copyPanelId = event.target.closest(
            ".vs-x2many-panel, .vs-document-preview .vs-screen")?.id;
    }, true);

    let copyingTreeRecords = false;

    async function copySelectedTreeRecords(action) {
        action.closest("details")?.removeAttribute("open");
        const table = action.closest(".vs-resizable-table");
        if (!table || copyingTreeRecords) {
            return;
        }
        const fields = Array.from(table.querySelectorAll(
            ":scope > colgroup > col")).map(
                column => Boolean(column.dataset.columnField));
        const rows = Array.from(table.tBodies[0].rows).filter(
            row => row.querySelector(":scope > .vs-select-column input:checked"));
        const heading = table.closest(".vs-screen")?.querySelector(
            ".vs-window-heading[data-selected-count]");
        const count = Number(heading?.dataset.selectedCount);
        const remote = table.dataset.clipboardUrl && count > rows.length;
        const total = remote ? count : rows.length;
        const namesOnly = table.dataset.layout === "name";
        copyingTreeRecords = true;
        const notice = document.createElement("div");
        notice.className = "vs-notice vs-copy-pending";
        notice.setAttribute("role", "status");
        const timer = window.setTimeout(function () {
            notice.textContent = tr("Copying %(count)s records to the clipboard…", {
                count: total,
            });
            document.getElementById("notifications")?.append(notice);
        }, 150);
        try {
            let data;
            if (remote) {
                const url = new URL(table.dataset.clipboardUrl, location.href);
                if (namesOnly) url.searchParams.set("layout", "name");
                const response = await actionFetch(url);
                if (!response.ok || !response.headers.get("content-type")
                        ?.startsWith("text/plain")) {
                    throw new Error();
                }
                data = await response.text();
            } else if (namesOnly) {
                data = rows.map(row => row.dataset.recName).join("\n");
            } else {
                data = rows.map(function (row) {
                    return Array.from(row.children).reduce(
                        function (values, cell, index) {
                            if (fields[index]) {
                                const value = treeCellText(cell);
                                values.push('"' + value.replaceAll('"', '""') + '"');
                            }
                            return values;
                        }, []).join("\t");
                }).join("\n");
            }
            await navigator.clipboard.writeText(data);
            notice.classList.replace("vs-copy-pending", "vs-notice-success");
            notice.textContent = total === 1
                ? tr("Copied 1 record to the clipboard.")
                : tr("Copied %(count)s records to the clipboard.", {count: total});
            if (!notice.isConnected) document.getElementById("notifications")?.append(notice);
            window.setTimeout(() => notice.remove(), 2000);
        } catch {
            notice.remove();
            showClientNotice(tr(
                "Failed to copy selected records to the clipboard."), true);
        } finally {
            window.clearTimeout(timer);
            copyingTreeRecords = false;
        }
    }

    function resetTableColumnWidths(action) {
        const table = action.closest(".vs-resizable-table");
        const url = table?.dataset.columnResizeUrl;
        const model = table?.dataset.columnModel;
        if (!table || !url || !model) {
            return;
        }
        const data = new FormData();
        data.set("model", model);
        data.set("reset", "true");
        data.set(
            "screen_width",
            Math.round(window.screen.width || window.innerWidth));
        actionFetch(url, {
            method: "POST",
            body: data,
            credentials: "same-origin",
            headers: {"HX-Request": "true"},
        }).then(function (response) {
            if (!response.ok) {
                throw new Error(tr("Could not save the column widths."));
            }
            for (const column of table.querySelectorAll(
                    ":scope > colgroup > col:is([data-column-field], [data-column-button])")) {
                if (column.dataset.columnButton) {
                    try { localStorage.removeItem(buttonWidthKey(column)); } catch {}
                }
                const width = column.dataset.columnDefaultWidth;
                column.style.width = width ? width + "px" : "";
            }
            table.style.width = "";
            action.closest("details")?.removeAttribute("open");
        }).catch(function () {
            showClientNotice(tr(
                "Could not save the column widths."), true);
        });
    }

    function setRowHeight(row, height) {
        row.classList.toggle("vs-row-sized", !!height);
        row.style.setProperty("--vs-row-size", height ? height + "px" : "");
    }

    function beginRowResize(handle) {
        const row = handle.closest("tr");
        const scope = row.closest("table").dataset.rowScope;
        const heights = rowHeights.get(scope) || new Map();
        const original = heights.get(row.dataset.record);
        const start = row.getBoundingClientRect().height;
        let height;
        return {
            resize(delta) {
                height = Math.max(64, Math.round(start + delta));
                setRowHeight(row, height);
            },
            restore() {
                setRowHeight(row, original);
            },
            save() {
                heights.set(row.dataset.record, height);
                rowHeights.set(scope, heights);
            },
            reset() {
                heights.delete(row.dataset.record);
                if (!heights.size) rowHeights.delete(scope);
                setRowHeight(row, null);
            },
        };
    }

    function beginColumnResize(resizer) {
        const header = resizer.closest("th");
        const table = resizer.closest(".vs-resizable-table");
        if (!header || !table) {
            return;
        }
        const column = setTableColumnPixels(table)[header.cellIndex];
        if (!column) {
            return;
        }
        const startWidth = column.getBoundingClientRect().width;
        const startTableWidth = table.getBoundingClientRect().width;
        return {
            table,
            startWidth,
            resize(delta) {
                const width = Math.max(48, startWidth + delta);
                column.style.width = width + "px";
                table.style.width = startTableWidth + width - startWidth + "px";
            },
            restore() {
                column.style.width = startWidth + "px";
                table.style.width = startTableWidth + "px";
            },
        };
    }

    listen(document, "dblclick", function (event) {
        const rowHandle = event.target.closest(".vs-row-resizer");
        if (rowHandle) {
            event.preventDefault();
            event.stopPropagation();
            beginRowResize(rowHandle).reset();
            return;
        }
        const resizer = event.target.closest("[data-column-resizer]");
        if (!resizer) return;
        event.preventDefault();
        event.stopPropagation();
        const column = beginColumnResize(resizer);
        if (!column) return;
        const {table, startWidth} = column;
        const header = resizer.closest("th");
        const limit = Math.floor(table.parentElement.clientWidth / 2);
        const cells = [header, ...table.querySelectorAll(
            `:scope > tbody > tr.vs-row > td:nth-child(${header.cellIndex + 1})`)];
        // Expose intrinsic sizes together so the browser lays out the
        // loaded cells just once, including icons and deferred text tails.
        for (const cell of cells) cell.classList.add("vs-measure-column");
        const measureInputs = !CSS.supports("field-sizing", "content");
        let width = 0;
        for (const cell of cells) {
            const content = cell.firstElementChild;
            if (!content) continue;
            const style = getComputedStyle(cell);
            let size = content.getBoundingClientRect().width +
                parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
            if (measureInputs) {
                for (const input of content.querySelectorAll(
                        ".vs-field-compact :is(input[type=text], textarea)")) {
                    size += input.scrollWidth - input.clientWidth;
                }
            }
            width = Math.max(width, Math.ceil(size) + 8);
            if (width >= limit) break;
        }
        for (const cell of cells) cell.classList.remove("vs-measure-column");
        column.resize(Math.min(width, limit) - startWidth);
        persistTableColumnWidths(table);
    });

    listen(document, "pointerdown", function (event) {
        const resizer = event.target.closest("[data-column-resizer], .vs-row-resizer");
        if (!resizer || (event.button !== undefined && event.button !== 0)) {
            return;
        }
        const table = resizer.closest(".vs-resizable-table");
        if (!table) return;
        let drag;
        event.preventDefault();
        event.stopPropagation();
        const vertical = resizer.classList.contains("vs-row-resizer");
        const axis = vertical ? "clientY" : "clientX";
        const start = event[axis];
        table.classList.add("vs-column-resizing");
        resizer.classList.add("vs-column-resizing");
        resizer.setPointerCapture?.(event.pointerId);

        function move(moveEvent) {
            const delta = moveEvent[axis] - start;
            if (!drag && !delta) return;
            drag ??= vertical ? beginRowResize(resizer) : beginColumnResize(resizer);
            drag?.resize(delta);
        }

        function finish(finishEvent) {
            document.removeEventListener("pointermove", move);
            document.removeEventListener("pointerup", finish);
            document.removeEventListener("pointercancel", cancel);
            resizer.releasePointerCapture?.(finishEvent.pointerId);
            table.classList.remove("vs-column-resizing");
            resizer.classList.remove("vs-column-resizing");
            if (drag && finishEvent.type === "pointerup") {
                if (vertical) drag.save();
                else persistTableColumnWidths(table);
            }
        }

        function cancel(cancelEvent) {
            drag?.restore();
            finish(cancelEvent);
        }

        document.addEventListener("pointermove", move);
        document.addEventListener("pointerup", finish);
        document.addEventListener("pointercancel", cancel);
    });

    listen(document, "input", function (event) {
        if (event.target.matches(".vs-chat-message-input")) {
            sizeChatInput(event.target);
            return;
        }
        const urlInput = event.target.closest("[data-url-input]");
        if (urlInput) {
            syncURLWidget(urlInput.closest("[data-url-widget]"));
        }
        const search = event.target.closest("[data-search-autocomplete]");
        if (search) {
            completingSearch.add(search);
            updateSearchCompletion(search);
        }
        const globalSearch = event.target.closest(
            "[data-global-search-input]");
        if (globalSearch) {
            updateGlobalSearchAssistantTip(globalSearch);
        }
        const welcome = event.target.closest("[data-welcome-search]");
        if (!welcome) {
            return;
        }
        const global = document.querySelector("[data-global-search-input]");
        if (!global) {
            return;
        }
        global.value = welcome.value;
        global.dispatchEvent(new Event("input", {bubbles: true}));
        global.focus({preventScroll: true});
        const end = global.value.length;
        if (global.setSelectionRange) {
            global.setSelectionRange(end, end);
        }
        welcome.value = "";
    });

    listen(document, "change", function (event) {
        const popup = event.target.closest(
            ".vs-column-popup .vs-column-option");
        if (popup) {
            pendingColumnPopup = popup.closest(
                ".vs-column-popup")?.dataset.columnPopup || null;
        }
    });

    listen(document, "pointerdown", function (event) {
        const numericDisplay = event.target.closest?.(
            "[data-numeric-display]");
        if (activateNumericEditor(numericDisplay)) {
            event.preventDefault();
        }
    });

    listen(document, "focusin", function (event) {
        const numericDisplay = event.target.closest?.(
            "[data-numeric-display]");
        activateNumericEditor(numericDisplay, true);
        const search = event.target.closest("[data-search-autocomplete]");
        if (search) {
            updateSearchCompletion(search);
        }
        const globalSearch = event.target.closest(
            "[data-global-search-input]");
        if (globalSearch) {
            updateGlobalSearchAssistantTip(globalSearch);
        }
    });

    listen(document, "focusout", function (event) {
        const numericEditor = event.target.closest?.(
            "[data-numeric-editor]");
        if (numericEditor && numericEditor.checkValidity()) {
            const widget = numericEditor.closest("[data-numeric-widget]");
            const display = widget?.querySelector("[data-numeric-display]");
            if (display) {
                const value = numericEditor.value;
                if (!value) {
                    display.value = value;
                } else {
                    const configuredDigits = widget.dataset.numericDigits;
                    const fraction = value.match(/\.(\d+)/)?.[1].length || 0;
                    const digits = configuredDigits === undefined
                        ? fraction : Number(configuredDigits);
                    display.value = new Intl.NumberFormat(
                        document.documentElement.lang || undefined, {
                            useGrouping:
                                widget.dataset.numericGrouping !== "false",
                            minimumFractionDigits: digits,
                            maximumFractionDigits: digits,
                        }).format(Number(value));
                }
                numericEditor.hidden = true;
                display.hidden = false;
            }
        }
        const globalSearch = event.target.closest(
            "[data-global-search-input]");
        if (globalSearch) {
            globalSearch.closest(".vs-global-search-entry")?.classList.remove(
                "vs-global-search-assistant-tip-visible");
        }
    });

    listen(document, "click", function (event) {
        const copySelected = event.target.closest(
            "[data-copy-selected-records]");
        if (copySelected) {
            copySelectedTreeRecords(copySelected);
            return;
        }
        const resetWidths = event.target.closest(
            "[data-reset-column-widths]");
        if (resetWidths) {
            resetTableColumnWidths(resetWidths);
            return;
        }
        const relation = event.target.closest("[data-relation-open]");
        if (!relation || (!event.ctrlKey && !event.metaKey)) {
            return;
        }
        event.preventDefault();
        event.stopPropagation();
        if (relation.dataset.relationLabel) {
            showTreeRelation(relation);
            return;
        }
        const url = relation.dataset.openTabUrl;
        if (!url) {
            return;
        }
        relation.closest(".vs-tree-relation-dialog")?.close();
        window.htmx.ajax("POST", url, {
            target: "#workspace",
            swap: "outerHTML",
            pushUrl: true,
        });
    }, true);
    listen(document, "click", function (event) {
        const popupAction = event.target.closest(
            "[data-dismiss-popup-client]");
        if (popupAction) {
            const container = popupAction.closest(
                "[data-dismissible-popup-container]");
            const popup = container?.querySelector(
                "[data-dismissible-popup]");
            popup?.remove();
            container?.querySelector("[aria-expanded]")?.setAttribute(
                "aria-expanded", "false");
        }
        dismissPopupsOutside(event.target);
        const searchToggle = event.target.closest(".vs-mobile-search");
        if (searchToggle?.getAttribute("aria-expanded") === "true") {
            expandedSearchTab = null;
            searchToggle.setAttribute("aria-expanded", "false");
        } else if (searchToggle || event.target.closest(".vs-window-menu [data-shortcut-action='search']")) {
            activateShortcut("search");
        }
        if (event.target.closest("[data-close-relation-modal]")) {
            dismissDialog(document.getElementById("relation-modal"));
            return;
        }
        const relationSearchRow = event.target.closest(
            "[data-relation-search-row]");
        const selectAll = event.target.closest("[data-relation-select-all]");
        if (selectAll || (relationSearchRow &&
                !event.target.closest("[data-relation-select-action]"))) {
            const row = relationSearchRow || selectAll.closest("tr");
            const input = selectAll || row.querySelector('input[name="value"]');
            const multiple = input.type === "checkbox";
            const range = multiple && event.shiftKey && !selectAll;
            if (!selectAll && !range && (event.target !== input || event.detail > 1)) {
                input.checked = !multiple || event.detail > 1 || !input.checked;
            }
            const selection = markTreeRowSelected(row, event, multiple, range ? null : input);
            const confirm = row.closest(".vs-relation-selection-form")
                .querySelector("[data-relation-search-confirm]");
            if (confirm) confirm.disabled = !selection.records.length;
            return;
        }
        const notebookTab = event.target.closest(
            "[data-notebook][data-notebook-page][role='tab']");
        if (notebookTab) {
            const notebook = notebookTab.closest(".vs-notebook");
            const notebookId = notebookTab.dataset.notebook;
            const page = notebookTab.dataset.notebookPage;
            const wasSelected =
                notebookTab.getAttribute("aria-selected") === "true";
            let selectedPanel = null;
            for (const button of notebook.querySelectorAll(
                    "[data-notebook][data-notebook-page][role='tab']")) {
                if (button.dataset.notebook !== notebookId) {
                    continue;
                }
                const selected =
                    button.dataset.notebookPage === page;
                button.setAttribute(
                    "aria-selected", selected ? "true" : "false");
                button.closest(".vs-local-tab")?.classList.toggle(
                    "vs-local-tab-active", selected);
            }
            for (const panel of notebook.querySelectorAll(
                    "[data-notebook][data-notebook-page][role='tabpanel']")) {
                if (panel.dataset.notebook === notebookId) {
                    panel.hidden = panel.dataset.notebookPage !== page;
                    if (!panel.hidden) {
                        selectedPanel = panel;
                    }
                }
            }
            if (!wasSelected && notebookTab.dataset.notebookSwitchUrl &&
                    !selectedPanel?.querySelector(
                        ":scope > [hx-get][hx-trigger~='intersect']")) {
                window.htmx.ajax(
                    "POST", notebookTab.dataset.notebookSwitchUrl, {
                        source: notebookTab,
                        target: notebookTab,
                        swap: "none",
                    });
            }
        }
        for (const popup of document.querySelectorAll(
                "details.vs-popup[open]")) {
            if (!popup.contains(event.target)) {
                popup.open = false;
            }
        }
        const searchCompletion = event.target.closest(
            "[data-search-completion-option]");
        if (searchCompletion) {
            const form = searchCompletion.closest(".vs-search-form");
            const input = form?.querySelector(
                "[data-search-autocomplete]");
            if (input) {
                event.preventDefault();
                input.value =
                    searchCompletion.dataset.searchCompletionOption || "";
                closeSearchCompletion(input);
                input.focus({preventScroll: true});
                const end = input.value.length;
                if (input.setSelectionRange) {
                    input.setSelectionRange(end, end);
                }
                input.dispatchEvent(new Event("input", {bubbles: true}));
                // A field name starts the next completion (its values).
                if (!input.value.endsWith(": ")) closeSearchCompletion(input);
            }
            return;
        }
        if (!event.target.closest(".vs-search-form")) {
            for (const input of document.querySelectorAll(
                    "[data-search-autocomplete]")) {
                closeSearchCompletion(input);
            }
        }
        const globalSearchResult = event.target.closest(
            "[data-global-search-result]");
        if (globalSearchResult) {
            const search = globalSearchResult.closest("#global-search");
            const input = search?.querySelector(
                "[data-global-search-input]");
            if (input) {
                window.htmx.trigger(input, "htmx:abort");
                input.value = "";
            }
            const results = search?.querySelector(".vs-search-results");
            // Hide the popup immediately but keep the clicked HTMX element
            // connected until its request and target swap have completed.
            if (results) {
                results.hidden = true;
                globalSearchResult.addEventListener(
                    "htmx:afterRequest", () => results.remove(),
                    {once: true});
            }
        }
        const userItem = event.target.closest(
            ".vs-user-menu :is([role='menuitem'], [data-push-scope])");
        if (userItem?.hasAttribute("data-push-scope")) {
            changePushSubscription(userItem);
            return;
        }
        if (userItem) {
            const menu = userItem.closest(".vs-user-menu");
            if (menu) {
                menu.hidden = true;
            }
        }
        if (event.target.closest("[data-close-modal]")) {
            focusSearchAfterSwap = false;
            closeModal();
        }
        const fullscreen = event.target.closest("[data-toggle-fullscreen]");
        if (fullscreen) {
            if (document.fullscreenElement) {
                document.exitFullscreen();
            } else {
                document.documentElement.requestFullscreen();
            }
        }
        const menuItem = event.target.closest(".vs-popup-item");
        if (menuItem) {
            const popup = menuItem.closest("details");
            if (popup) {
                popup.open = false;
            }
        }
        const share = event.target.closest("[data-share-tab]");
        if (share) {
            event.preventDefault();
            shareTab(share).catch(error => {
                showClientNotice(error.message, true);
            });
        }
        const toolbarPopupItem = event.target.closest(
            "[data-open-toolbar-popup]");
        if (toolbarPopupItem) {
            const screen = toolbarPopupItem.closest(".vs-screen");
            const category =
                toolbarPopupItem.dataset.openToolbarPopup;
            const popup = screen?.querySelector(
                `details.vs-action-popup[data-action-category="${category}"]`);
            if (popup) {
                popup.open = true;
                popup.querySelector("summary")?.focus({preventScroll: true});
            }
        }
        const row = treeRowFromEvent(event, true);
        if (row) selectTreeRow(row, event, 220);
    });
    listen(document, "dblclick", function (event) {
        const relationSearchRow = event.target.closest(
            "[data-relation-search-row]");
        if (relationSearchRow) {
            event.preventDefault();
            const form = relationSearchRow.closest(
                ".vs-relation-selection-form");
            if (form?.dataset.relationOperation) {
                return;
            }
            const input = relationSearchRow.querySelector(
                'input[name="value"]');
            if (input) {
                input.checked = true;
            }
            const confirm = form?.querySelector(
                "[data-relation-search-confirm]");
            if (confirm) {
                confirm.disabled = false;
                window.htmx.trigger(form, "submit");
            }
            return;
        }
        const row = treeRowFromEvent(event, true);
        if (!row) {
            return;
        }
        event.preventDefault();
        window.clearTimeout(rowClickTimer);
        rowClickTimer = null;
        if (row.dataset.rowOpenUrl) {
            row.classList.add("vs-row-opening");
            window.htmx.ajax("POST", row.dataset.rowOpenUrl, {
                source: row,
                target: row.dataset.rowOpenTarget,
                swap: "outerHTML",
            }).finally(() => row.classList.remove("vs-row-opening"));
        }
    }, true);
    listen(document, "keydown", function (event) {
        const temporal = event.target.closest?.("[data-temporal-input]");
        if (temporal && !temporal.disabled && !temporal.readOnly &&
                !event.ctrlKey && !event.altKey && !event.metaKey &&
                !event.isComposing) {
            const operators = {
                S: ["second", -1], s: ["second", 1],
                I: ["minute", -1], i: ["minute", 1],
                H: ["hour", -1], h: ["hour", 1],
                D: ["day", -1], d: ["day", 1],
                W: ["week", -1], w: ["week", 1],
                M: ["month", -1], m: ["month", 1],
                Y: ["year", -1], y: ["year", 1],
            };
            if (event.key === "Enter") {
                const parsed = temporalParse(temporal);
                if (parsed) {
                    event.preventDefault();
                    setTemporalValue(temporal, parsed);
                    temporal.dispatchEvent(new Event(
                        "change", {bubbles: true}));
                }
                return;
            }
            if (event.key === "=" || operators[event.key]) {
                event.preventDefault();
                let value = (
                    event.key === "=" ? new Date() :
                    temporalParse(temporal) || new Date());
                if (operators[event.key]) {
                    value = adjustTemporal(
                        value,
                        operators[event.key][0],
                        operators[event.key][1]);
                }
                setTemporalValue(temporal, value);
                temporal.dispatchEvent(new CustomEvent("change", {
                    bubbles: true,
                    detail: event.key === "=" ? {now: temporalISO(value, "datetime")} : null,
                }));
                return;
            }
        }
        if (event.target.matches?.(".vs-row-resizer") &&
                ["ArrowUp", "ArrowDown", "Home"].includes(event.key)) {
            event.preventDefault();
            const row = beginRowResize(event.target);
            if (event.key === "Home") row.reset();
            else {
                row.resize(event.key === "ArrowUp" ? -16 : 16);
                row.save();
            }
            return;
        }
        const resizer = event.target.closest?.("[data-column-resizer]");
        if (resizer && (event.key === "ArrowLeft"
                || event.key === "ArrowRight")) {
            event.preventDefault();
            const column = beginColumnResize(resizer);
            if (column) {
                column.resize(event.key === "ArrowLeft" ? -16 : 16);
                persistTableColumnWidths(column.table);
            }
            return;
        }
        const searchOption = event.target.closest("[data-search-completion-option]");
        const search = searchOption
            ? searchOption.closest(".vs-search-form").querySelector("[data-search-autocomplete]")
            : event.target.closest("[data-search-autocomplete]");
        if (search && !event.isComposing && !event.shiftKey && !event.ctrlKey &&
                !event.altKey && !event.metaKey) {
            const list = document.getElementById(search.getAttribute("aria-controls"));
            if (list && !list.hidden) {
                if (event.key === "Escape") {
                    event.preventDefault();
                    search.focus({preventScroll: true});
                    closeSearchCompletion(search);
                    return;
                }
                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                    const options = Array.from(list.querySelectorAll(
                        "[data-search-completion-option]:not([hidden]):enabled"));
                    if (options.length) {
                        event.preventDefault();
                        const step = event.key === "ArrowDown" ? 1 : -1;
                        const index = searchOption ? options.indexOf(searchOption)
                            : step > 0 ? -1 : 0;
                        const next = options[(index + step + options.length) % options.length];
                        next.focus({preventScroll: true});
                        next.scrollIntoView({block: "nearest", inline: "nearest"});
                        return;
                    }
                }
            }
        }
        if (event.key === "Escape") {
            const columns = document.querySelector("details.vs-column-popup[open]");
            if (columns) {
                columns.open = false;
                columns.querySelector("summary").focus({preventScroll: true});
                event.preventDefault();
                return;
            }
            const tools = compactLayout.matches &&
                document.querySelector('.vs-mobile-tools[aria-expanded="true"]');
            if (tools) {
                closeTools(tools);
                tools.focus({preventScroll: true});
                event.preventDefault();
                return;
            }
            const menu = compactLayout.matches &&
                document.querySelector(".vs-window-menu[open]");
            if (menu) {
                menu.open = false;
                document.querySelector(".vs-tab-actions")?.focus({preventScroll: true});
                event.preventDefault();
                return;
            }
            if (cancelTopModal()) {
                event.preventDefault();
                event.stopImmediatePropagation();
            }
        }
    });
    listen(document, "change", function (event) {
        const picker = event.target.closest?.(
            "[data-temporal-picker-input]");
        if (picker) {
            const input = picker.closest("[data-temporal-widget]")
                ?.querySelector("[data-temporal-input]");
            if (!input) {
                return;
            }
            if (!picker.value) {
                setTemporalValue(input, null);
                input.dispatchEvent(new Event("change", {bubbles: true}));
                return;
            }
            const parts = picker.value.split(/[T:-]/).map(Number);
            let value;
            if (input.dataset.temporalKind === "date") {
                value = new Date(parts[0], parts[1] - 1, parts[2]);
            } else if (input.dataset.temporalKind === "time") {
                const now = new Date();
                value = new Date(
                    now.getFullYear(), now.getMonth(), now.getDate(),
                    parts[0], parts[1], parts[2] || 0);
            } else {
                value = new Date(
                    parts[0], parts[1] - 1, parts[2],
                    parts[3], parts[4], parts[5] || 0);
            }
            setTemporalValue(input, value);
            input.dispatchEvent(new Event("change", {bubbles: true}));
            return;
        }
        const input = event.target.closest?.("[data-temporal-input]");
        if (input) {
            const value = temporalParse(input);
            if (value || !input.value.trim()) {
                setTemporalValue(input, value);
            }
        }
    }, true);
    listen(document, "keydown", function (event) {
        if (event.defaultPrevented || event.isComposing || event.repeat) {
            return;
        }
        if (matchesShortcut(event, {key: "n", alt: true})) {
            const modal = Array.from(document.querySelectorAll(".vs-modal-backdrop"))
                .filter(isVisible).at(-1);
            const button = modal?.querySelector("[data-relation-new]");
            if (button) {
                event.preventDefault();
                button.click();
                return;
            }
        }
        if (matchesShortcut(event, {key: "c", ctrl: true})) {
            const target = event.target;
            if (target.isContentEditable || !window.getSelection().isCollapsed ||
                    (target.matches("input, textarea, select") &&
                        !target.closest(".vs-select-column"))) {
                return;
            }
            const scope = Array.from(document.querySelectorAll(".vs-modal-backdrop"))
                .filter(isVisible).at(-1) || document.querySelector(".vs-active-panel");
            if (!scope) return;
            const panel = copyPanelId && document.getElementById(copyPanelId);
            const table = target.closest(".vs-resizable-table") ||
                (panel && scope.contains(panel) && isVisible(panel)
                    ? panel.querySelector(".vs-resizable-table")
                    : scope.querySelector(".vs-resizable-table:not(.vs-x2many-table)"));
            if (!table || !scope.contains(table) || !isVisible(table)) return;
            const action = table.tHead?.querySelector("[data-copy-selected-records]");
            if (action && !action.disabled) {
                event.preventDefault();
                copySelectedTreeRecords(action);
            }
            return;
        }
        const definition = shortcutDefinitions.find(
            item => matchesShortcut(event, item));
        if (!definition ||
                document.querySelector(".vs-modal-backdrop")) {
            return;
        }
        event.preventDefault();
        event.stopImmediatePropagation();
        activateShortcut(definition.action);
    });
    listen(document, "change", function (event) {
        const input = event.target.closest("[data-relation-input]");
        if (input) {
            const list = document.getElementById(input.getAttribute("list"));
            const hidden = document.getElementById(
                input.dataset.relationValue);
            if (!list || !hidden) {
                return;
            }
            const match = Array.from(list.options).find(
                option => option.value === input.value);
            hidden.value = match ? match.dataset.id : "";
            hidden.dispatchEvent(new Event("change", {bubbles: true}));
        }
        const x2manyInput = event.target.closest("[data-x2many-input]");
        if (x2manyInput) {
            const list = document.getElementById(
                x2manyInput.getAttribute("list"));
            const hidden = document.getElementById(
                x2manyInput.dataset.x2manyValue);
            if (!list || !hidden) {
                return;
            }
            const match = Array.from(list.options).find(
                option => option.value === x2manyInput.value);
            hidden.value = match ? match.dataset.id : "";
        }
    });
    listen(document, "click", function (event) {
        const choice = event.target.closest("[data-relation-choice]");
        if (choice) {
            const widget = choice.closest("[data-relation-widget]");
            const input = widget?.querySelector("[data-relation-input]");
            const hidden = widget?.querySelector("[data-relation-hidden]");
            if (!input || !hidden) {
                return;
            }
            input.value = choice.dataset.relationTitle || choice.textContent;
            input.dataset.relationSelectedTitle = input.value;
            const completion = widget.querySelector(
                ".vs-relation-completion");
            if (completion) {
                completion.dataset.open = "false";
            }
            setRelationValue(hidden, choice.dataset.relationChoice || "");
            input.focus();
            return;
        }
        const clear = event.target.closest("[data-relation-clear]");
        if (clear) {
            const widget = clear.closest("[data-relation-widget]");
            const input = widget?.querySelector("[data-relation-input]");
            const hidden = widget?.querySelector("[data-relation-hidden]");
            if (!input || !hidden) {
                return;
            }
            input.value = "";
            input.dataset.relationSelectedTitle = "";
            setRelationValue(hidden, "");
            input.focus();
            return;
        }
    });
    listen(document, "keydown", function (event) {
        if (event.key === "Escape") {
            const widget = event.target.closest("[data-x2many-add-widget]");
            if (widget) {
                const list = widget.querySelector(".vs-relation-completion");
                list.dataset.open = "false";
                if (list.popover) list.hidePopover();
                const input = widget.querySelector("[data-x2many-add-input]");
                input.value = "";
                input.focus({preventScroll: true});
                return;
            }
        }
        const completionOption = event.target.closest?.(
            ".vs-relation-option, .vs-relation-completion-action");
        if (completionOption && [
                "ArrowDown", "ArrowUp", "Home", "End",
            ].includes(event.key)) {
            const completion = completionOption.closest(
                ".vs-relation-completion");
            const options = Array.from(completion?.querySelectorAll(
                ".vs-relation-option:not(:disabled), " +
                ".vs-relation-completion-action:not(:disabled)") || []);
            if (options.length) {
                event.preventDefault();
                let index = options.indexOf(completionOption);
                if (event.key === "Home") {
                    index = 0;
                } else if (event.key === "End") {
                    index = options.length - 1;
                } else {
                    index += event.key === "ArrowDown" ? 1 : -1;
                    index = (index + options.length) % options.length;
                }
                options[index].focus({preventScroll: true});
                options[index].scrollIntoView({block: "nearest", inline: "nearest"});
            }
            return;
        }
        const input = event.target.closest("[data-x2many-add-input]");
        if (!input) {
            return;
        }
        const widget = input.closest("[data-x2many-add-widget]");
        const completion = widget?.querySelector(
            ".vs-relation-completion");
        if (event.key === "F3") {
            event.preventDefault();
            completion?.querySelector(
                ".vs-relation-completion-action[hx-post]")?.click();
            return;
        }
        if (event.key === "F2") {
            event.preventDefault();
            input.closest(".vs-x2many-toolbar")?.querySelector(
                "[data-x2many-add]")?.click();
            return;
        }
        if (event.key === "ArrowDown") {
            const option = completion?.querySelector(
                ".vs-relation-option, .vs-relation-completion-action");
            if (option) {
                event.preventDefault();
                option.focus();
            }
            return;
        }
        if (event.key === "Enter" && input.value) {
            event.preventDefault();
            const option = completion?.querySelector(
                ".vs-relation-option");
            if (option) {
                option.click();
            } else {
                input.closest(".vs-x2many-toolbar")?.querySelector(
                    "[data-x2many-add]")?.click();
            }
        }
    });
    listen(document, "keydown", moveEditableRow);
    listen(document, "keydown", function (event) {
        const input = event.target.closest("[data-relation-input]");
        if (!input || event.defaultPrevented) {
            return;
        }
        const widget = input.closest("[data-relation-widget]");
        const hidden = widget?.querySelector("[data-relation-hidden]");
        if (!hidden) {
            return;
        }
        if (event.key === "F3") {
            event.preventDefault();
            widget.querySelector(
                ".vs-relation-completion-action[hx-post]")?.click();
            return;
        }
        if (event.key === "F2") {
            event.preventDefault();
            if (hidden.value) {
                widget.querySelector(
                    ".vs-relation-icon-primary")?.click();
            } else {
                widget.querySelector(
                    ".vs-relation-icon-secondary, " +
                    ".vs-relation-completion-action")?.click();
            }
            return;
        }
        if (event.key === "Escape") {
            input.value = input.dataset.relationSelectedTitle || "";
            if (input.closest(".vs-company-dialog")) input.setCustomValidity("");
            const completion = widget.querySelector(
                ".vs-relation-completion");
            if (completion) {
                completion.dataset.open = "false";
            }
            return;
        }
        if (event.key === "ArrowDown") {
            const option = widget.querySelector(
                ".vs-relation-option, .vs-relation-completion-action");
            if (option) {
                event.preventDefault();
                option.focus();
            }
            return;
        }
        if ((event.key === "Backspace" || event.key === "Delete")
                && hidden.value && input.value
                && input.value === input.dataset.relationSelectedTitle) {
            input.value = "";
            input.dataset.relationSelectedTitle = "";
            setRelationValue(hidden, "");
        }
    });
    listen(document, "keydown", function (event) {
        const filename = event.target.closest?.("[data-binary-filename]");
        if (!filename) {
            return;
        }
        const widget = filename.closest(".vs-binary-widget");
        if (event.key === "F3" && !filename.disabled && !filename.readOnly) {
            event.preventDefault();
            widget?.querySelector("[data-binary-select] input")?.click();
            return;
        }
        if (event.key === "F2") {
            event.preventDefault();
            widget?.querySelector(".vs-binary-actions a")?.click();
        }
    });
    listen(document, "keydown", function (event) {
        if (event.key !== "Enter" || event.defaultPrevented ||
                event.isComposing || event.shiftKey || event.ctrlKey ||
                event.altKey || event.metaKey) {
            return;
        }
        const input = event.target.closest?.(
            "[data-editable-tree='true'] .vs-row input, " +
            "[data-editable-tree='true'] .vs-row select");
        if (!input || input.matches(
                "[data-relation-input], [data-x2many-add-input], " +
                "[data-temporal-input], input[type='checkbox'], " +
                "input[type='radio'], input[type='file']")) {
            return;
        }
        const table = input.closest("[data-editable-tree='true']");
        const create = function () {
            const embedded = table.querySelector(
                "[data-editable-tree-new]");
            const main = table.closest(".vs-screen")?.querySelector(
                "[data-shortcut-action='new']");
            (embedded || main)?.click();
        };
        event.preventDefault();
        event.stopPropagation();
        let completed = false;
        const finish = function () {
            if (completed) {
                return;
            }
            completed = true;
            document.body.removeEventListener(
                "htmx:afterRequest", afterRequest);
            window.clearTimeout(timeout);
            create();
        };
        const afterRequest = function (requestEvent) {
            if (requestEvent.detail?.elt === input) {
                finish();
            }
        };
        document.body.addEventListener("htmx:afterRequest", afterRequest);
        const timeout = window.setTimeout(finish, 650);
        input.dispatchEvent(new Event("change", {bubbles: true}));
        if (!input.hasAttribute("hx-post")) {
            finish();
        }
    });
    listen(document, "click", function (event) {
        const shortcutHelp = event.target.closest("[data-shortcut-help]");
        if (shortcutHelp) {
            event.preventDefault();
            showShortcutHelp();
            return;
        }
        const chatTool = event.target.closest(".vs-chat-actions-left button");
        if (chatTool) chatTool.closest("details").open = false;
        const upload = event.target.closest("[data-help-upload]");
        if (upload) {
            chatFileInput(upload)?.click();
            return;
        }
        const remove = event.target.closest("[data-remove-chat-file]");
        if (remove) {
            removeChatFile(remove);
            return;
        }
        const capture = event.target.closest("[data-help-capture]");
        if (capture) {
            captureScreenshot(capture);
            return;
        }
        const recording = event.target.closest("[data-help-record]");
        if (recording) {
            toggleScreenRecording(recording);
            return;
        }
        const voice = event.target.closest("[data-help-voice]");
        if (voice) {
            toggleVoiceRecording(voice);
            return;
        }
        const speech = event.target.closest("[data-help-speech]");
        if (speech) {
            speechEnabled = !speechEnabled;
            speech.classList.toggle("vs-recording", speechEnabled);
            if (speechEnabled) {
                speakAssistant(speech.closest("#help-panel"), true);
            }
            return;
        }
        const cobrowse = event.target.closest("[data-help-cobrowse]");
        if (cobrowse) {
            cobrowse.closest("[popover]")?.hidePopover();
            if (typeof window.cobrowsingPopup === "function") {
                window.cobrowsingPopup();
            } else {
                openCobrowsingPopup();
            }
            return;
        }
        const startCobrowse = event.target.closest("[data-start-cobrowse]");
        if (startCobrowse) {
            startCobrowse.disabled = true;
            initializeSurfly().then(function (surfly) {
                surfly.session().startLeader();
                closeModal();
            }).catch(function (error) {
                startCobrowse.disabled = false;
                showClientNotice(error.message, true);
            });
        }
    });
    listen(document, "change", function (event) {
        const input = event.target.closest("[data-chat-files]");
        if (input) {
            renderChatFiles(input);
        }
    });
    function updateGlobalSearchAssistantTip(input) {
        const entry = input?.closest(".vs-global-search-entry");
        if (!entry) {
            return;
        }
        entry.classList.toggle(
            "vs-global-search-assistant-tip-visible",
            input.matches("[data-global-search-assistant]")
            && input === document.activeElement
            && /\S\s+\S/.test(input.value));
    }

    function sendGlobalSearchToAssistant(input) {
        const text = input?.value.trim();
        if (!text || !/\S\s+\S/.test(text)) {
            return false;
        }
        window.htmx.trigger(input, "htmx:abort");
        if (waitForDraft(input, () => sendGlobalSearchToAssistant(input))) return true;
        const search = input.closest("#global-search");
        window.htmx.ajax("POST", input.dataset.globalSearchAssistant, {
            source: search,
            target: "#sidebar-host",
            swap: "outerHTML",
            values: {content: text, response: "global-search"},
        }).then(() => {
            if (input.value.trim() === text && document.querySelector("#help-sidebar")) {
                // Debounced search may have started while flushing the form.
                window.htmx.trigger(input, "htmx:abort");
                input.value = "";
                updateGlobalSearchAssistantTip(input);
                search.querySelector("#global-search-results")?.replaceChildren();
            }
        });
        return true;
    }

    listen(document, "mousedown", function (event) {
        if (event.target.closest("[data-global-search-assistant-tip]")) {
            event.preventDefault();
        }
    });
    listen(document, "click", function (event) {
        const tip = event.target.closest("[data-global-search-assistant-tip]");
        if (!tip) {
            return;
        }
        const input = tip.closest("#global-search")?.querySelector(
            "[data-global-search-input]");
        if (sendGlobalSearchToAssistant(input)) {
            event.preventDefault();
        }
    });
    listen(document, "keydown", function (event) {
        const globalSearch = event.target.closest(
            "[data-global-search-input]");
        const globalSearchResult = event.target.closest("[data-global-search-result]");
        if ((globalSearch || globalSearchResult) &&
                (event.key === "ArrowDown" || event.key === "ArrowUp") &&
                !event.isComposing && !event.shiftKey && !event.ctrlKey &&
                !event.altKey && !event.metaKey) {
            const search = event.target.closest("#global-search");
            const results = Array.from(search.querySelectorAll("[data-global-search-result]"));
            if (!results.length) return;
            event.preventDefault();
            const step = event.key === "ArrowDown" ? 1 : -1;
            const index = globalSearchResult ? results.indexOf(globalSearchResult)
                : step > 0 ? -1 : results.length;
            const next = results[index + step] || search.querySelector("[data-global-search-input]");
            next.focus({preventScroll: true});
            next.scrollIntoView({block: "nearest", inline: "nearest"});
            return;
        }
        if (globalSearch && event.key === "Enter" &&
                !event.isComposing && !event.shiftKey &&
                !event.ctrlKey && !event.altKey && !event.metaKey) {
            if (!globalSearch.matches("[data-global-search-assistant]")
                    || !sendGlobalSearchToAssistant(globalSearch)) {
                return;
            }
            event.preventDefault();
            event.stopImmediatePropagation();
            return;
        }
        const input = event.target.closest(
            "[data-chat-form] #message");
        if (!input || event.isComposing) {
            return;
        }
        if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            if (input.value.trim() || chatFileInput(input)?.files.length) {
                input.closest("form").querySelector(
                    "[data-chat-send]")?.click();
            }
        }
    });
    listen(document, "dragover", function (event) {
        const input = event.target.closest(
            "[data-chat-form] #message");
        if (input && event.dataTransfer?.types.includes("Files")) {
            event.preventDefault();
            input.classList.add("vs-dragging");
        }
    });
    listen(document, "dragleave", function (event) {
        event.target.closest(
            "[data-chat-form] #message")?.classList.remove("vs-dragging");
    });
    listen(document, "drop", function (event) {
        const message = event.target.closest(
            "[data-chat-form] #message");
        if (!message || !event.dataTransfer?.files.length) {
            return;
        }
        event.preventDefault();
        message.classList.remove("vs-dragging");
        addChatFiles(
            message.closest("form").querySelector("[data-chat-files]"),
            event.dataTransfer.files);
    });
    listen(document, "paste", function (event) {
        const message = event.target.closest(
            "[data-chat-form] #message");
        if (!message) {
            return;
        }
        const files = Array.from(event.clipboardData?.items || [])
            .filter(item => item.kind === "file")
            .map(item => item.getAsFile())
            .filter(Boolean);
        if (files.length) {
            addChatFiles(
                message.closest("form").querySelector("[data-chat-files]"),
                files);
        }
    });
    listen(document, "click", function (event) {
        event.target.closest?.(".vs-help-heading-actions:popover-open button")
            ?.closest("[popover]").hidePopover();
        const option = event.target.closest?.("[data-panel-option]");
        if (!option) return;
        if (compactLayout.matches && document.querySelector("#workspace-tabs .vs-tab")) {
            const panel = option.dataset.panelOption;
            if (panel === "none" ||
                    panel === document.getElementById("sidebar-host")?.dataset.panel) {
                event.preventDefault();
                event.stopPropagation();
                showCompactPanel(option.getAttribute("aria-pressed") === "true"
                    ? "none" : panel);
                return;
            }
        }
        captureSidebarWidth(false);
        window.clearTimeout(sidebarWidthTimer);
        sidebarWidthTimer = null;
    }, true);
    // Suppress native autoscroll on press, then close only on a completed click.
    for (const type of ["mousedown", "auxclick"]) {
        listen(document, type, event => {
            if (event.button !== 1) return;
            const tab = event.target.closest("#workspace-tabs .vs-tab");
            if (!tab) return;
            event.preventDefault();
            if (type === "auxclick") tab.querySelector(".vs-tab-close")?.click();
        });
    }

    // HTMX queues requests on their original elements. A closing window
    // replaces the entire strip, so resolve subsequent clicks by tab ID.
    let closingTabRequest;
    listen(document, "click", event => {
        if (!closingTabRequest) return;
        const button = event.target.closest(".vs-tab-close");
        if (!button) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        const id = button.closest(".vs-tab").dataset.tabId;
        closingTabRequest.addEventListener("loadend", () => {
            if (document.querySelector(".vs-unsaved-dialog")) return;
            document.querySelector(
                '#workspace-tabs [data-tab-id="' + CSS.escape(id) + '"] .vs-tab-close'
            )?.click();
        }, {once: true});
    }, true);

    // Paint the previous form immediately, but only allow interaction
    // with the server response. Keep previews out of HTMX processing.
    const formPreviews = new Map();
    listen(document, "htmx:beforeSend", event => {
        const {elt, xhr, requestConfig} = event.detail;
        const path = requestConfig.path;
        if (/\/(save|delete|button|logout|company)(\/|$)/.test(path)) {
            formPreviews.clear();
            return;
        }
        if (elt.matches(".vs-tab-close")) {
            formPreviews.delete(elt.closest(".vs-tab").dataset.tabId);
            return;
        }
        const title = elt.matches("#workspace-tabs .vs-tab-title");
        if (!title && !path.includes("/open/menu/")) return;
        const panel = document.getElementById("active-panel");
        const screen = panel?.firstElementChild;
        if (!screen || panel.inert || panel.style.display === "none") return;
        formPreviews.delete(screen.dataset.tab);
        if (screen.dataset.view === "form" &&
                document.querySelector(".vs-tab-active .vs-tab-close[data-clean-tab]") &&
                !panel.querySelector('iframe, video, canvas, .vs-password, input[type="password"], .vs-record-chat')) {
            const copy = panel.cloneNode(true);
            copy.removeAttribute("id");
            copy.inert = true;
            copy.setAttribute("hx-disable", "");
            formPreviews.set(screen.dataset.tab, copy);
            if (formPreviews.size > 5) formPreviews.delete(formPreviews.keys().next().value);
        }
        if (!title || requestConfig.formData.has("new_tab")) return;
        const id = elt.closest(".vs-tab").dataset.tabId;
        const preview = formPreviews.get(id);
        if (!preview || id === screen.dataset.tab) return;
        formPreviews.delete(id);
        panel.style.display = "none";
        panel.after(preview);
        xhr.addEventListener("loadend", () => {
            preview.remove();
            panel.style.removeProperty("display");
        }, {once: true});
    });

    listen(document, "htmx:beforeSend", function (event) {
        const {elt, xhr} = event.detail;
        if (!elt.matches('.vs-tab-close, [data-shortcut-action="close"]')) return;
        closingTabRequest = xhr;
        xhr.addEventListener("loadend", () => {
            closingTabRequest = null;
        }, {once: true});
        if (!elt.matches(".vs-tab-close")) return;
        const tab = elt.closest(".vs-tab");
        const active = tab.classList.contains("vs-tab-active");
        const screen = active && document.getElementById("active-panel");
        let departure;
        if (elt.dataset.cleanTab) {
            if (!reducedMotion.matches) {
                // A background close can finish in 204 without a swap. Keep
                // only the visual label, never a second interactive tab.
                const box = tab.getBoundingClientRect();
                const label = document.createElement("div");
                label.className = "vs-tab-leaving";
                label.inert = true;
                label.dataset.title = tab.querySelector(".vs-tab-title").innerText;
                Object.assign(label.style, {
                    left: box.left + "px", top: box.top + "px",
                    width: box.width + "px", height: box.height + "px",
                });
                document.body.append(label);
                const exit = label.animate([
                    {opacity: 1}, {opacity: 0, translate: "0 -.6rem", scale: ".92"},
                ], {duration: 125, easing: "ease-out"});
                exit.onfinish = () => label.remove();
            }
            tab.style.display = "none";
            if (screen) {
                screen.inert = true;
                if (reducedMotion.matches) {
                    screen.style.visibility = "hidden";
                } else {
                    departure = screen.animate([
                        {opacity: 1}, {opacity: 0, translate: "0 .55rem"},
                    ], {duration: 120, easing: "ease-out", fill: "forwards"});
                }
            }
        }
        xhr.addEventListener("loadend", () => {
            if (xhr.status === 204 && xhr.getResponseHeader("X-Cassini-Closed")) {
                tab.remove();
                syncChatWindows();
            } else {
                tab.style.removeProperty("display");
            }
            if (screen && elt.dataset.cleanTab) {
                departure?.cancel();
                screen.inert = false;
                screen.style.removeProperty("visibility");
            }
        }, {once: true});
    });
    listen(document, "htmx:beforeRequest", function () {
        rememberFocus();
    });
    listen(document, "htmx:confirm", function (event) {
        const message = event.detail && event.detail.question;
        if (!message) {
            return;
        }
        event.preventDefault();
        if (event.detail.etc?.headers?.["X-Cassini-Warnings"]) {
            // The original button confirmation has already been accepted.
            event.detail.issueRequest(true);
            return;
        }
        const discardChanges = event.detail.elt.dataset.shortcutAction === "reload";
        requestConfirmation(message, {discardChanges}).then(function (accepted) {
            if (accepted) {
                event.detail.issueRequest(true);
            }
        });
    });
    function showSaveError(error, message, source) {
        const screen = document.getElementById("screen-" + error.tab);
        if (!error.validation || !screen) {
            requestConfirmation(message, {error: true});
            return;
        }
        if (source.closest(".vs-unsaved-dialog")) closeModal();
        screen.querySelector(":scope > .vs-save-error > button")?.click();
        const alert = document.createElement("div");
        alert.className = "vs-save-error";
        alert.setAttribute("role", "alert");
        const close = document.createElement("button");
        close.type = "button";
        close.setAttribute("aria-label", tr("Close"));
        close.textContent = "×";
        function dismiss() {
            screen.removeEventListener("input", dismiss);
            screen.removeEventListener("change", dismiss);
            alert.remove();
        }
        close.addEventListener("click", dismiss);
        screen.addEventListener("input", dismiss);
        screen.addEventListener("change", dismiss);
        alert.append(message, close);
        screen.append(alert);
        const invalid = Array.from(screen.querySelectorAll(".vs-field :invalid")).find(isVisible);
        if (invalid) {
            invalid.focus({preventScroll: true});
            invalid.scrollIntoView({block: "center", inline: "nearest"});
        }
    }

    listen(document, "htmx:beforeOnLoad", async event => {
        const {xhr, requestConfig: request, target} = event.detail;
        const saveError = xhr.getResponseHeader("X-Cassini-Save-Error");
        if (!saveError && !xhr.getResponseHeader("X-Cassini-Warning")) return;
        event.preventDefault();
        const warning = JSON.parse(xhr.responseText);
        const message = [warning.message, warning.description].filter(Boolean).join("\n\n");
        if (saveError) return showSaveError(warning, message, request.elt);
        const choice = await requestConfirmation(message, {warning: true});
        if (!choice || !target.isConnected) return;
        // Replay the original URL (including the record and button kind),
        // form data and swap target without replacing the underlying dialog.
        const prefix = choice === "always" ? "always:" : "";
        const accepted = [request.headers["X-Cassini-Warnings"], prefix + encodeURIComponent(warning.name)];
        window.htmx.ajax(request.verb, request.path, {
            source: request.elt, target, values: request.formData,
            headers: {...request.headers, "X-Cassini-Warnings": accepted.filter(Boolean).join(",")},
        });
    });
    listen(document, "htmx:oobBeforeSwap", event => {
        const {target, fragment} = event.detail;
        if (!target.matches('.vs-field[data-widget="document"]:not(.vs-hidden)')) return;
        const field = fragment.firstElementChild;
        const selector = ".vs-document-widget > iframe.vs-document-content[src]";
        const current = target.querySelector(selector);
        const next = field?.querySelector(selector);
        if (!current || !next || current.src !== next.src ||
                field.classList.contains("vs-hidden")) return;

        // Moving a live iframe reloads it. Load its replacement in place
        // and keep the last rendered document visible until it is ready.
        event.detail.shouldSwap = false;
        target.classList.toggle("vs-field-modified",
            field.classList.contains("vs-field-modified"));
        current.parentElement.querySelector("iframe[data-loading-preview]")?.remove();
        next.dataset.loadingPreview = "true";
        next.addEventListener("load", () => {
            if (!next.isConnected) return;
            // Use the latest position, including scrolling during the download.
            const previous = current.contentDocument?.scrollingElement;
            const replacement = next.contentDocument?.scrollingElement;
            if (previous && replacement) {
                replacement.scrollTo({
                    left: previous.scrollLeft, top: previous.scrollTop, behavior: "instant",
                });
            }
            delete next.dataset.loadingPreview;
            current.remove();
        }, {once: true});
        current.after(next);
    });
    listen(document, "htmx:beforeSwap", prepareFocusedPreservation);
    listen(document, "htmx:beforeSwap", function (event) {
        // The delayed draft response may arrive after keyboard navigation started.
        const list = event.detail.target;
        // HTMX replaces the list on every query. Only animate a fresh opening.
        if (event.detail.shouldSwap && list?.matches(
                ".vs-relation-completion, #global-search-results") &&
                !isVisible(list.id === "global-search-results" ? list.firstElementChild : list)) {
            event.detail.xhr.openingCompletion = list.id;
        }
        if (event.detail.shouldSwap && list?.matches("[data-search-completion-list]") &&
                list.contains(document.activeElement)) {
            event.detail.xhr.focusedSuggestion = document.activeElement.dataset.searchCompletionOption;
        }
        const responseURL = event.detail?.xhr?.responseURL;
        if (event.detail.shouldSwap && responseURL &&
                new URL(responseURL).pathname.endsWith("/reload")) {
            event.detail.xhr.fieldScroll = fieldScrollPositions();
        }
        if (responseURL && /\/help\/chat(?:\/refresh)?$/.test(new URL(responseURL).pathname)) {
            const chat = document.getElementById("assistant-chat");
            event.detail.xhr.previousChat = chat?.dataset.conversation;
            event.detail.xhr.previousArtifact = Number(chat?.dataset.latestArtifact || 0);
            const source = event.detail.requestConfig?.elt;
            event.detail.xhr.chatUpload = source?.matches("[data-chat-form]") &&
                Boolean(source.querySelector("[data-chat-files]")?.files.length);
        }
        const refresh = responseURL &&
            new URL(responseURL).pathname.endsWith("/help/chat/refresh");
        if (refresh && (event.detail.target !== document.getElementById("assistant-chat") ||
                event.detail.target.querySelector(".htmx-request"))) {
            event.detail.shouldSwap = false;
            return;
        }
        if (refresh || event.detail.requestConfig?.elt?.matches(".vs-chat-stop")) {
            const form = document.querySelector("[data-chat-form]");
            if (form && event.detail.shouldSwap) {
                const template = document.createElement("template");
                template.innerHTML = event.detail.serverResponse;
                const replacement = template.content.querySelector("[data-chat-form]");
                if (replacement) {
                    replacement.setAttribute("hx-preserve", "true");
                    for (const group of template.content.querySelectorAll(".vs-chat-thinking details[id]")) {
                        group.open = Boolean(document.getElementById(group.id)?.open);
                    }
                    // Preserve live charts, table filters and selections only
                    // while the same message still has the same source.
                    for (const node of template.content.querySelectorAll("[data-chat-markdown][id], [data-chat-plain][id]")) {
                        const current = document.getElementById(node.id);
                        const unchanged = node.dataset.chatPlain
                            ? current?.dataset.chatPlain && current.textContent === node.textContent
                            : current?.dataset.markdownKey && current.dataset.markdownKey === node.dataset.markdownKey;
                        if (unchanged) {
                            node.setAttribute("hx-preserve", "true");
                        }
                    }
                    event.detail.serverResponse = template.innerHTML;
                }
            }
        }
        if (!responseURL || !document.querySelector("#cassini")) {
            return;
        }
        const url = new URL(responseURL, window.location.href);
        if (url.pathname.endsWith("/cassini/login")) {
            event.detail.shouldSwap = false;
            window.location.replace(url.href);
        }
    });
    const seenMessages = new IntersectionObserver(entries => {
        for (const entry of entries) {
            const log = entry.target.parentElement;
            if (entry.isIntersecting && log?.dataset.seenUrl && !document.hidden) {
                seenMessages.unobserve(entry.target);
                window.htmx.ajax("POST", log.dataset.seenUrl, {
                    source: log, swap: "none", values: {content: log.dataset.lastMessage},
                });
            }
        }
    });
    function setMenuExpanded(row, expanded) {
        const toggle = row.querySelector(".vs-menu-toggle");
        const title = (expanded ? "Collapse " : "Expand ") + toggle.dataset.menuLabel;
        toggle.title = title;
        toggle.setAttribute("aria-label", title);
        row.querySelectorAll("[aria-expanded]").forEach(button => {
            button.setAttribute("aria-expanded", String(expanded));
        });
        row.classList.toggle("vs-hierarchy-expanded", expanded);
        row.parentElement.classList.toggle("vs-menu-item-expanded", expanded);
        row.nextElementSibling.hidden = !expanded;
    }

    let workspaceUrl = location.href;

    // The path alone identifies the tab. Describe the current record in
    // the fragment without adding history entries or sending it to Tryton.
    function syncWorkspaceUrl() {
        if (location.pathname.includes("/cassini/share/") ||
                (location.hash && !location.hash.startsWith("#model="))) return;
        const heading = document.querySelector(
            "#active-panel > .vs-screen > .vs-toolbar .vs-window-heading");
        const {model, recordId} = heading?.dataset || {};
        let hash = model ? "#model=" + encodeURIComponent(model) : "";
        if (recordId) hash += "&id=" + recordId;
        if (hash !== location.hash) {
            history.replaceState(history.state, "", location.pathname + location.search + hash);
        }
        workspaceUrl = location.href;
    }

    // Mobile Back must not replay old workspace fragments. Replace the
    // current entry and ignore HTMX entries left by a wider viewport.
    listen(document, "htmx:beforeHistoryUpdate", event => {
        const change = event.detail.history;
        workspaceUrl = new URL(change.path, location.href).href;
        if (change.type === "push" && (compactLayout.matches ||
                workspaceUrl === location.href.split("#")[0])) {
            change.type = "replace";
        }
    });
    listen(window, "popstate", event => {
        if (!compactLayout.matches || !event.state?.htmx) return;
        event.stopImmediatePropagation();
        history.replaceState(event.state, "", workspaceUrl);
    }, true);
    listen(document, "change", event => {
        const select = event.target;
        if (!select.matches(".vs-chat-notify")) return;
        select.parentElement.dataset.notify = select.value;
        select.title = select.selectedOptions[0].textContent;
    }, true);

    listen(document, "htmx:beforeRequest", event => {
        const select = event.detail.elt;
        if (!select.matches(".vs-chat-notify")) return;
        select.disabled = true;
        select.addEventListener("htmx:afterRequest", result => {
            select.disabled = false;
            if (result.detail.xhr.status === 204) {
                for (const option of select.options) {
                    option.defaultSelected = option.selected;
                }
            } else {
                select.value = select.querySelector("[selected]").value;
                select.parentElement.dataset.notify = select.value;
                select.title = select.selectedOptions[0].textContent;
            }
        }, {once: true});
    });

    listen(document, "htmx:configRequest", event => {
        if (floating) event.detail.headers["X-Cassini-Assistant"] = "1";
        event.detail.headers["X-Requested-With"] = "XMLHttpRequest";
        // HTMX includes the fragment in its custom current URL header.
        if (location.hash.startsWith("#model=")) {
            event.detail.headers["HX-Current-URL"] = location.href.split("#")[0];
        }
        const log = event.detail.elt;
        // Send the desired state so a lost response cannot toggle it back.
        if (log.matches("[data-panel-option]") && event.detail.path.endsWith("/shell/panel")) {
            event.detail.path = event.detail.path.replace(/panel$/,
                log.getAttribute("aria-pressed") === "true" ? "none" : "menu");
        }
        const click = event.detail.triggeringEvent;
        if (click?.type === "click" && (click.ctrlKey || click.metaKey || click.shiftKey) &&
                log.matches('#workspace-tabs .vs-tab-title, [hx-post*="/open/menu/"]')) {
            event.detail.parameters.new_tab = "true";
        }
        if (log.matches("[data-picker-action]")) {
            const rows = log.closest(".vs-screen").querySelectorAll(
                ".vs-x2many-table > tbody > tr.vs-row-selected");
            window.clearTimeout(rowClickTimer);
            event.detail.parameters.selection = JSON.stringify(
                Array.from(rows, row => row.dataset.record));
        }
        if (log.matches("[data-relation-switch]")) {
            const row = log.closest(".vs-screen").querySelector(".vs-row-current");
            if (row) event.detail.parameters.item = row.dataset.record;
        }
        // A split datetime displays just one part, but "=" sets both.
        const now = event.detail.triggeringEvent?.detail?.now;
        if (now && event.detail.parameters.temporal_part) {
            event.detail.parameters.value = now;
        }
        if (log.matches("[data-toggle-theme]")) {
            const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
            event.detail.parameters.theme = theme;
            try { localStorage.setItem(document.documentElement.dataset.themeKey, theme); } catch {}
        }
        // The summary click precedes the native details toggle.
        if (log.matches(".vs-nan-popup[open] > .vs-nan-toggle") &&
                event.detail.triggeringEvent?.type === "click") {
            event.preventDefault();
            return;
        }
        if (log.matches(".vs-record-button")) {
            const row = log.closest('.vs-row[data-row-selection-kind="screen"]');
            if (row) {
                // Commit the row selection with the action, after any confirmation.
                window.clearTimeout(rowClickTimer);
                rowClickTimer = null;
                markTreeRowSelected(row, event, false);
                event.detail.parameters.row = true;
            }
        }
        if (log.matches("[data-x2many-action='open']")) {
            // A row selection updates the DOM without replacing the toolbar.
            const row = log.closest(".vs-x2many-panel").querySelector(
                ":scope > .vs-x2many-content > .vs-table-wrap > table > tbody > tr.vs-row-current");
            if (row?.dataset.rowOpenUrl) {
                window.clearTimeout(rowClickTimer);
                rowClickTimer = null;
                event.detail.path = row.dataset.rowOpenUrl;
            }
        }
        if (log.matches("[data-relation-remove], [data-restore-selection], " +
                ".vs-one2many-panel .vs-tree-multiple-button")) {
            // An embedded form can contain its own, unrelated line selection.
            const table = log.closest(".vs-x2many-panel").querySelector(
                ":scope > .vs-x2many-content > .vs-table-wrap > .vs-x2many-table");
            if (table) {
                // A row click may still be waiting for the double-click delay.
                window.clearTimeout(rowClickTimer);
                rowClickTimer = null;
                const rows = table.querySelectorAll(
                    ":scope > tbody > tr.vs-row-selected");
                event.detail.parameters.selection = JSON.stringify(
                    Array.from(rows, row => row.dataset.record));
            }
        }
        if (log.matches(".vs-select-column input[hx-target^='#toolbar-heading-state-'], " +
                ".vs-x2many-table .vs-select-column input[name='selected']")) {
            // Include any pending single click in this checkbox change.
            window.clearTimeout(rowClickTimer);
            rowClickTimer = null;
            const row = log.closest("tr");
            const selection = markTreeRowSelected(row, event, true, log);
            if (row.dataset.record && selection) {
                if (!row.dataset.x2manyRecord) {
                    event.detail.parameters.keep_unloaded = true;
                }
                event.detail.parameters.selection = JSON.stringify(selection.records);
                event.detail.parameters.current = selection.current;
            }
        }
        if (log.matches(".vs-menu-toggle, .vs-menu-group")) {
            const row = log.closest(".vs-menu-row");
            const open = log.getAttribute("aria-expanded") !== "true";
            const mode = !open ? "close" :
                row.nextElementSibling.childElementCount ? "restore" : "load";
            event.detail.headers["X-Cassini-Branch"] = mode;
            event.detail.headers["X-Cassini-Depth"] = String(
                Number(row.style.getPropertyValue("--vs-hierarchy-depth")) + 1);
            if (mode !== "load") setMenuExpanded(row, open);
        }
        if (log.matches(".vs-tab-close")) {
            event.detail.headers["X-Cassini-Owner"] = log.dataset.screenOwner || "";
        }
        if (log.matches(".vs-record-messages")) {
            if (document.hidden) {
                event.preventDefault();
                return;
            }
            const last = log.firstElementChild?.dataset.lastMessage;
            if (last) {
                event.detail.headers["X-Cassini-Last-Message"] = last;
            }
        }
    });
    listen(document, "htmx:afterSwap", function (event) {
        if (event.detail.cassiniRestart) return;
        const xhr = event.detail.xhr;
        if (event.detail.target?.matches(".vs-markdown-loader")) {
            const code = event.detail.target.querySelector("pre > code");
            if (code) renderAssistantBlock(code);
            return;
        }
        if (event.detail.target?.matches(".vs-relation-completion")) {
            positionRelationChoices(document.getElementById(event.detail.target.id));
        }
        if (xhr?.openingCompletion && xhr.openingCompletion === event.detail.elt.id) {
            const list = event.detail.elt;
            unfoldCompletion(list.id === "global-search-results" ? list.firstElementChild : list);
        }
        if (xhr && event.detail.target?.matches(".vs-tree-loader")) {
            // HTMX fires afterSwap for each inserted row. Run the global
            // focus, layout and widget updates once for the whole batch.
            if (xhr.treeRowsInitialized) return;
            xhr.treeRowsInitialized = true;
        }
        syncTreeSelection(event.detail.elt);
        if (xhr && xhr.previousArtifact !== undefined) {
            const chat = document.getElementById("assistant-chat");
            if (chat && (!xhr.previousChat || xhr.previousChat === chat.dataset.conversation) &&
                    (xhr.chatUpload || Number(chat.dataset.latestArtifact) > xhr.previousArtifact)) {
                delete xhr.previousArtifact;
                const artifacts = chat.querySelector("[data-chat-artifacts]");
                window.setTimeout(() => {
                    if (artifacts?.isConnected && !document.querySelector(".vs-modal-backdrop [role=dialog]")) {
                        artifacts.click();
                    }
                }, 0);
            }
        }
        if (event.detail.elt.matches(".vs-hierarchy-children")) {
            setMenuExpanded(event.detail.elt.previousElementSibling, true);
            return;
        }
        const chatAction = xhr?.getResponseHeader("X-Cassini-Chat");
        if (chatAction) {
            const host = event.detail.target;
            if (chatAction === "post") {
                const composer = host.closest(".vs-record-chat")?.querySelector("textarea");
                if (composer && composer.value === event.detail.requestConfig.parameters.content) {
                    composer.value = "";
                }
            }
            host.scrollTop = host.scrollHeight;
            const log = host.firstElementChild;
            if (log?.dataset.seenUrl && log.lastElementChild) {
                seenMessages.observe(log.lastElementChild);
            }
            return;
        }
        if (compactLayout.matches) {
            const target = event.detail.elt;
            if (target.id === "sidebar-host") {
                const workspace = document.getElementById("workspace");
                if (workspace) workspace.dataset.compactPanel = target.dataset.panel;
            } else if (target.id === "workspace") {
                initializeCompactLayout();
            }
        }
        // HTMX has inserted all out-of-band fragments before afterSwap.
        // Selection and panel setup above are per element, the rest is global.
        if (xhr?.cassiniInitialized) return;
        if (xhr) xhr.cassiniInitialized = true;
        restoreFocus();
        if (xhr?.focusedSuggestion != null) {
            const input = event.detail.requestConfig.elt;
            const list = document.getElementById(input.getAttribute("aria-controls"));
            if (list && input.isConnected) {
                updateSearchCompletion(input);
                const option = Array.from(list.querySelectorAll(
                    "[data-search-completion-option]:not([hidden])")).find(
                    item => item.dataset.searchCompletionOption === xhr.focusedSuggestion);
                (option || input).focus();
            }
        }
        initializeSearchCompletions();
        focusPendingSearch();
        scheduleInitialFormFocus();
        syncShellState();
        scheduleWorkspaceStickyOffsets(event);
        syncChatWatch();
        syncOwner();
        initializeHelp(event.detail.requestConfig?.elt?.matches("[data-chat-form]"));
        initializeSeasonalLogo();
        initializeDynamicWidgets();
        if (xhr?.fieldScroll) restoreFieldScroll(xhr.fieldScroll);
        scheduleNoticeDismissal();
        if (pendingColumnPopup) {
            const popup = Array.from(document.querySelectorAll(
                ".vs-column-popup")).find(
                candidate => candidate.dataset.columnPopup
                    === pendingColumnPopup);
            if (popup) {
                // Changing a column keeps the menu open across the table swap.
                popup.dataset.restored = "true";
                popup.open = true;
            }
            pendingColumnPopup = null;
        }
    });
    listen(document, "htmx:beforeCleanupElement", function (event) {
        const root = event.detail?.elt;
        if (!root) {
            return;
        }
        if (root.dataset?.seenUrl && root.lastElementChild) {
            seenMessages.unobserve(root.lastElementChild);
        }
        // HTMX visits each descendant. Scanning each subtree again makes
        // closing large trees expensive and disposes editors repeatedly.
        root._cassiniObserver?.disconnect();
        root._cassiniEditor?.dispose();
        root._cassiniTable?.destroy();
        if (root.dataset?.cassiniChart) {
            chartSizes.unobserve(root);
            window.Plotly?.purge?.(root);
        }
        const capture = voiceRecorders.get(root);
        if (capture?.recorder.state === "recording") {
            capture.recorder.stop();
        }
    });
    listen(document, "htmx:afterRequest", scheduleInitialFormFocus);
    listen(document, "htmx:afterRequest", event => {
        const {elt, xhr, failed} = event.detail;
        if (!elt?.matches(".vs-page > [hx-get][hx-trigger~='intersect']") ||
                (!failed && xhr?.getResponseHeader("HX-Reswap") !== "none")) {
            return;
        }
        // A notice swapped out of band leaves the original loader in place.
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "vs-button";
        retry.textContent = tr("Retry");
        retry.addEventListener("click", () => {
            retry.disabled = true;
            window.htmx.trigger(elt, "intersect");
        });
        elt.replaceChildren(retry);
    });
    const unavailable = new Set([408, 502, 503, 504]);
    let connectionNotice;
    let reconnectTimer;
    let reconnectDelay;

    let latestClick = 0;
    let pendingNavigation;
    let checkAction = false;

    listen(document, "htmx:beforeSend", ({detail}) => {
        if (detail.requestConfig.triggeringEvent?.type !== "click") return;
        detail.requestConfig.clickId = ++latestClick;
        pendingNavigation = null;
    });

    function connectionLost(detail) {
        // Only replay navigation that sets a state or reuses a window.
        // In particular, a menu entry can also launch a wizard or report.
        const config = detail?.requestConfig;
        if (config?.triggeringEvent?.type === "click" &&
                !config.formData.has("new_tab") &&
                detail.elt.matches("[data-panel-option], .vs-menu-toggle, .vs-menu-group, " +
                    "[data-reuse-window], #workspace-tabs .vs-tab-title")) {
            if (config.clickId === latestClick) {
                pendingNavigation = {elt: detail.elt, target: detail.target};
            }
        } else {
            checkAction = true;
        }
        if (connectionNotice || lifetime.signal.aborted) return;
        // Keep this separate from transient HTMX notices and shell swaps.
        document.querySelector(".vs-connection-status")?.remove();
        connectionNotice = document.createElement("div");
        connectionNotice.className = "vs-notice vs-connection-status vs-reconnecting";
        connectionNotice.setAttribute("role", "status");
        document.body.append(connectionNotice);
        connectionNotice.textContent = tr("Trying to reconnect to the server…");
        // Probe a read-only endpoint. The failed action may have committed.
        reconnectDelay = 1000;
        reconnectTimer = window.setTimeout(probeVersion, reconnectDelay);
    }

    function connectionRestored() {
        if (!connectionNotice) return;
        window.clearTimeout(reconnectTimer);
        const notice = connectionNotice;
        connectionNotice = null;
        notice.classList.remove("vs-reconnecting");
        const navigation = pendingNavigation;
        pendingNavigation = null;
        notice.textContent = checkAction
            ? tr("Connection restored. Check whether the action went through.")
            : tr("Connection restored.");
        checkAction = false;
        if (navigation?.elt.isConnected && navigation.target.isConnected) {
            navigation.elt.click();
        }
        window.setTimeout(() => notice.remove(), 5000);
    }

    async function actionFetch(url, options) {
        try {
            const response = await fetch(url, options);
            if (unavailable.has(response.status)) connectionLost();
            return response;
        } catch (error) {
            if (error.name !== "AbortError") connectionLost();
            throw error;
        }
    }

    function requestError(event) {
        const {xhr, requestConfig, elt} = event.detail;
        const headers = requestConfig?.headers;
        if (headers?.["X-Cassini-Refresh"] === "idle" ||
                headers?.["X-Cassini-Conversation"] ||
                elt?.matches(".vs-record-messages, [data-seen-url]")) return;
        if (!xhr?.status || unavailable.has(xhr.status)) {
            connectionLost(event.detail);
            return;
        }
        // Preserve application errors, but never display a proxy's HTML page.
        const text = xhr.responseText?.trim();
        showClientNotice(text && !text.startsWith("<") ? text :
            tr("The server could not complete this action."), true);
    }
    for (const type of ["htmx:sendError", "htmx:timeout", "htmx:responseError"]) {
        listen(document, type, requestError);
    }

    const deferredScreenActions = new Set();
    const pendingFieldRequests = new WeakMap();

    // Show the local change without parsing a partially typed date or
    // number. A save still goes through deferActionUntilFieldsAreStored.
    let pendingSaveTimer;
    function updatePendingSave(editor) {
        if (!editor.matches("[data-record-editor]:enabled") || editor.readOnly) return;
        const screen = editor.closest(".vs-screen");
        if (!screen) return;
        const changed = editor.value !== (editor.dataset.serverValue ?? editor.defaultValue);
        for (const button of screen.querySelectorAll("[data-save-on-input]")) {
            button.disabled = !changed;
        }
    }

    listen(document, "input", event => {
        const editor = event.target;
        if (event.isComposing || !editor.matches?.("[data-record-editor]")) return;
        window.clearTimeout(pendingSaveTimer);
        pendingSaveTimer = window.setTimeout(() => {
            if (editor.isConnected) updatePendingSave(editor);
        }, 300);
    });

    function editorValue(editor) {
        return editor?.value ?? "";
    }

    listen(document, "focusin", function (event) {
        const editor = event.target.closest?.(
            "input[hx-post], textarea[hx-post]");
        if (editor && editor.dataset.serverValue === undefined) {
            editor.dataset.serverValue = editor.defaultValue ?? editorValue(editor);
        }
    });

    listen(document, "htmx:beforeRequest", function (event) {
        const editor = event.detail?.elt;
        if (!editor?.matches?.("input[hx-post], textarea[hx-post]")) {
            return;
        }
        const owner = editor.closest(".vs-screen, .vs-wizard");
        if (!owner) {
            return;
        }
        const pending = Number(owner.dataset.pendingFieldRequests || 0) + 1;
        owner.dataset.pendingFieldRequests = String(pending);
        const request = event.detail?.xhr || editor;
        pendingFieldRequests.set(request, {
            ownerId: owner.id,
            editor: editor,
            value: editorValue(editor),
        });
    });

    // A 204 has no swap and consequently no afterSettle event.
    listen(document, "htmx:afterRequest", function (event) {
        const request = event.detail?.xhr || event.detail?.elt;
        const fieldRequest = request && pendingFieldRequests.get(request);
        if (!fieldRequest) {
            return;
        }
        pendingFieldRequests.delete(request);
        if (event.detail.successful && fieldRequest.editor.isConnected &&
                event.detail.xhr.getResponseHeader("HX-Reswap") !== "none" &&
                editorValue(fieldRequest.editor) === fieldRequest.value) {
            const modified = event.detail.xhr.getResponseHeader("X-Cassini-Modified");
            if (modified !== null) {
                fieldRequest.editor.closest(".vs-field")?.classList.toggle(
                    "vs-field-modified", modified === "1");
            }
            fieldRequest.editor.dataset.serverValue = fieldRequest.value;
            delete fieldRequest.editor.dataset.draftPending;
            retryDelays.delete(fieldRequest.editor);
            updatePendingSave(fieldRequest.editor);
        } else if (fieldRequest.editor.dataset.draftPending === "retry" &&
                (!event.detail.xhr?.status || unavailable.has(event.detail.xhr.status))) {
            fieldRequest.editor.dataset.draftPending = "true";
        }
        const owner = document.getElementById(fieldRequest.ownerId);
        if (!owner) {
            return;
        }
        const pending = Math.max(
            0, Number(owner.dataset.pendingFieldRequests || 0) - 1);
        if (pending) {
            owner.dataset.pendingFieldRequests = String(pending);
        } else {
            delete owner.dataset.pendingFieldRequests;
        }
    });

    function deferActionUntilFieldsAreStored(event) {
        const action = event.target.closest(
            "button[hx-post], button[hx-get], a[hx-post], a[hx-get]");
        if (!action || action.matches("input, textarea, select")) {
            return;
        }
        const screenOwner = action.dataset.screenOwner;
        const owner = action.closest(".vs-screen, .vs-wizard") ||
            (screenOwner ? document.getElementById(screenOwner) : null);
        if (!owner) {
            return;
        }
        const editor = document.activeElement;
        if (editor && editor !== action && owner.contains(editor) &&
                editor.matches("input[hx-post], textarea[hx-post]") &&
                editorValue(editor) !== (
                    editor.dataset.serverValue ?? editor.defaultValue ?? "")) {
            const flush = action.dataset.shortcutAction === "save" &&
                editor.dataset.draftPending && editor.matches("[data-record-editor]");
            editor.dispatchEvent(new Event(flush ? "cassini-flush" : "change", {bubbles: true}));
        }
        if (!owner.querySelector(".htmx-request") &&
                !owner.dataset.pendingFieldRequests) {
            return;
        }
        event.preventDefault();
        event.stopImmediatePropagation();
        const ownerId = owner.id;
        const method = action.hasAttribute("hx-post") ? "hx-post" : "hx-get";
        const url = action.getAttribute(method);
        const shortcut = action.getAttribute("data-shortcut-action");
        const key = ownerId + "\n" + method + "\n" + url;
        if (deferredScreenActions.has(key)) {
            return;
        }
        deferredScreenActions.add(key);
        const started = Date.now();
        const resume = function () {
            const currentOwner = document.getElementById(ownerId);
            if (!currentOwner) {
                deferredScreenActions.delete(key);
                return;
            }
            if (currentOwner.querySelector(".htmx-request") ||
                    currentOwner.dataset.pendingFieldRequests) {
                if (Date.now() - started < 10000) {
                    window.setTimeout(resume, 25);
                } else {
                    deferredScreenActions.delete(key);
                }
                return;
            }
            let currentAction = null;
            if (shortcut) {
                currentAction = currentOwner.querySelector(
                    "[data-shortcut-action=\"" +
                    CSS.escape(shortcut) + "\"]");
            }
            if (!currentAction) {
                currentAction = Array.from(currentOwner.querySelectorAll(
                    "[" + method + "]")).find(
                        candidate => candidate.getAttribute(method) === url);
            }
            if (!currentAction && action.dataset.screenOwner) {
                currentAction = Array.from(document.querySelectorAll(
                    "[data-screen-owner=\"" + CSS.escape(ownerId) +
                    "\"][" + method + "]")).find(
                        candidate => candidate.getAttribute(method) === url);
            }
            deferredScreenActions.delete(key);
            // An invalid edit must not retry indefinitely or save the old value.
            if (shortcut === "save" && editor?.isConnected &&
                    editor.matches("[data-record-editor]") &&
                    editor.value !== editor.dataset.serverValue) return;
            if (currentAction && !currentAction.disabled) {
                currentAction.click();
            }
        };
        window.setTimeout(resume, 25);
    }

    listen(document, "click", deferActionUntilFieldsAreStored, true);

    // Snapshot the last keystroke too, even during a debounced on_change.
    function waitForDraft(source, send) {
        const screen = document.querySelector("#active-panel > .vs-screen");
        if (!screen) return false;
        const pending = () => screen.dataset.pendingFieldRequests ||
            screen.querySelector(".htmx-request, [data-draft-pending]");
        if (!pending()) return false;
        if (source.dataset.waitingForDraft) return true;
        source.dataset.waitingForDraft = "true";
        const started = Date.now();
        const resume = () => {
            if (source.isConnected && screen.isConnected && pending() && Date.now() - started < 10000) {
                window.setTimeout(resume, 30);
                return;
            }
            delete source.dataset.waitingForDraft;
            if (source.isConnected && screen.isConnected && !pending()) send();
        };
        for (const field of screen.querySelectorAll('[data-draft-pending="true"]:not(.htmx-request)')) {
            field.dispatchEvent(new Event("cassini-flush", {bubbles: true}));
        }
        window.setTimeout(resume, 0);
        return true;
    }

    listen(document, "submit", event => {
        const form = event.target;
        if (form.matches("[data-chat-form]") && owner.cassiniAssistant.waitForDraft(form, () => form.requestSubmit())) {
            event.preventDefault();
            event.stopImmediatePropagation();
        }
    }, true);

    listen(document, "mousedown", function (event) {
        const option = event.target.closest(
            ".vs-field[data-widget='multiselection'] " +
            "select[multiple] option");
        if (!option || option.disabled) {
            return;
        }
        event.preventDefault();
        const select = option.closest("select");
        const scrollTop = select.scrollTop;
        option.selected = !option.selected;
        select.focus();
        select.dispatchEvent(new Event("change", {bubbles: true}));
        window.requestAnimationFrame(function () {
            select.scrollTop = scrollTop;
        });
    });
    listen(document, "click", function (event) {
        if (!event.target.closest?.("[hx-post], [hx-get]")) {
            return;
        }
        for (const delay of [75, 200, 500, 1000]) {
            window.setTimeout(() => focusInitialForm(true), delay);
        }
    });

    const versionMeta = document.querySelector('meta[name="cassini-version"]');
    let clientVersion = versionMeta?.content;
    let pageLoaded = Number(document.querySelector('meta[name="cassini-loaded"]')?.content);
    let upgradePending = false;
    let checkingVersion = false;
    let lastInput = -Infinity;
    const editing = "input, textarea, select, [contenteditable=true]";
    const scrollAreas = ".vs-main, #workspace-tabs .vs-tab-list, #main-menu, .vs-wide-tree, .vs-x2many-content";

    // A user action while the new shell is in flight invalidates its snapshot.
    let interaction = 0;
    for (const type of ["input", "change", "pointerdown", "keydown", "htmx:beforeRequest"]) {
        listen(document, type, () => interaction++, true);
    }

    function stopClient() {
        lifetime.abort();
        busWatch?.controller.abort();
        window.clearTimeout(chatWatch?.timer);
        chatWatch = null;
        window.clearTimeout(reconnectTimer);
        connectionNotice?.remove();
        window.clearInterval(seasonalLogoTimer);
        window.clearTimeout(sidebarWidthTimer);
        window.clearTimeout(initialFocusTimer);
        window.cancelAnimationFrame(workspaceStickyFrame);
        for (const observer of [workspaceResizeObserver, sidebarResizeObserver,
                initialFormFocusObserver, tabStripResize, treeSizes, chartSizes, seenMessages]) {
            observer?.disconnect();
        }
    }

    function changedAssets(urls) {
        // Earlier clients wrote absolute stylesheet URLs during an upgrade.
        // Match resolved paths, without touching third-party assets.
        const changes = [];
        for (const old of document.head.querySelectorAll(
                'link[rel="stylesheet"][href], script[src]')) {
            const current = new URL(old.src || old.href);
            if (current.origin !== location.origin) continue;
            const name = current.pathname.split("/").pop();
            if (current.pathname !== "/cassini-static/" + name ||
                    (old.tagName === "SCRIPT" && name !== "app.js")) continue;
            const url = urls[name];
            if (url && current.href !== new URL(url, document.baseURI).href) {
                changes.push({old, url});
            }
        }
        return changes;
    }

    async function stageAssets(urls, staged) {
        // Keep the existing styles active until every replacement has loaded.
        await Promise.all(changedAssets(urls).map(({old, url}) => new Promise((resolve, reject) => {
            const node = document.createElement(old.localName);
            if (node.tagName === "SCRIPT") {
                node.dataset.cassiniStaged = "true";
                node.src = url;
            } else {
                node.rel = "stylesheet";
                node.media = "not all";
                node.href = url;
            }
            node.onload = () => node.tagName === "SCRIPT" && !node.startCassini
                ? reject(new Error("Cannot initialize Cassini")) : resolve();
            node.onerror = reject;
            staged.push({old, node});
            old.after(node);
        })));
    }

    async function refreshShell() {
        const app = document.getElementById("cassini");
        if (!app || lifetime.signal.aborted) return;
        const snapshot = interaction;
        const staged = [];
        try {
            const response = await fetch(app.dataset.shellUrl, {cache: "no-store"});
            if (!response.ok || response.redirected) return;
            const page = new DOMParser().parseFromString(await response.text(), "text/html");
            const shell = page.getElementById("cassini");
            const meta = page.querySelector('meta[name="cassini-version"]');
            const version = meta?.content;
            const loaded = Number(page.querySelector('meta[name="cassini-loaded"]')?.content);
            if (!shell || !version || !loaded || loaded < pageLoaded) return;
            await stageAssets(JSON.parse(meta.dataset.assets), staged);
            if (!app.isConnected || snapshot !== interaction || document.hidden ||
                    busyScreen() || app.querySelector("[data-draft-pending]")) return;

            // Match drafts to their original conversation or record. If the
            // new layout has no matching composer, defer instead of losing it.
            const drafts = [];
            for (const field of app.querySelectorAll(chatEditors)) {
                if (!field.value && field !== document.activeElement) continue;
                const selector = field.id === "message" ? "#message" : ".vs-record-chat textarea";
                const target = shell.querySelector(selector);
                if (!target || target.disabled ||
                        target.form?.getAttribute("hx-post") !== field.form?.getAttribute("hx-post") ||
                        target.closest("#assistant-chat")?.dataset.conversation !==
                            field.closest("#assistant-chat")?.dataset.conversation) return;
                drafts.push({selector, value: field.value, active: field === document.activeElement,
                    start: field.selectionStart, end: field.selectionEnd, direction: field.selectionDirection});
            }
            const disclosures = new Map();
            const detailKey = detail => detail.id || JSON.stringify([
                detail.closest("[data-chat-markdown]")?.id, detail.className,
                detail.querySelector("summary")?.textContent,
            ]);
            for (const detail of app.querySelectorAll("details")) {
                const key = detailKey(detail);
                if (!disclosures.has(key)) disclosures.set(key, []);
                disclosures.get(key).push(detail.open);
            }
            const positions = Array.from(app.querySelectorAll(scrollAreas),
                area => [area.scrollLeft, area.scrollTop]);
            const panel = app.querySelector("#workspace")?.dataset.compactPanel;
            if (panel) shell.querySelector("#workspace").dataset.compactPanel = panel;
            // Do not retain obsolete field markup through hx-preserve.
            for (const node of shell.querySelectorAll("[hx-preserve], [autofocus]")) {
                node.removeAttribute("hx-preserve");
                node.removeAttribute("autofocus");
            }
            shell.querySelector("#active-panel .vs-screen")?.setAttribute("data-initial-focus", "false");
            const field = document.activeElement;
            const focus = field?.id && {
                id: field.id, start: field.selectionStart, end: field.selectionEnd,
                direction: field.selectionDirection,
            };
            const nextClient = staged.find(({node}) => node.startCassini)?.node;
            for (const {old, node} of staged) {
                node.removeAttribute("media");
                delete node.dataset.cassiniStaged;
                old.remove();
            }
            staged.length = 0;
            for (const meta of page.head.querySelectorAll('meta[name^="cassini-"]')) {
                document.head.querySelector('meta[name="' + meta.name + '"]')?.replaceWith(meta);
            }
            clientVersion = version;
            pageLoaded = loaded;
            window.htmx.swap(app, shell.outerHTML, {
                swapStyle: "outerHTML", settleDelay: 0, ignoreTitle: true,
            }, {eventInfo: {cassiniRestart: true}});
            if (nextClient) {
                stopClient();
                nextClient.startCassini({expandedSearchTab, popup: detached ? popup : null});
            } else {
                initializeShell();
            }
            // Markdown disclosures only exist after shell initialization.
            for (const detail of document.querySelectorAll("#cassini details")) {
                const states = disclosures.get(detailKey(detail));
                if (states?.length) detail.open = states.shift();
            }
            // The refreshed value may have changed on the server. Restore
            // only the cursor, never the old field contents.
            if (focus) focusRenderedField(focus);
            for (const draft of drafts) {
                const field = document.querySelector(draft.selector);
                field.value = draft.value;
                if (field.id === "message") sizeChatInput(field);
                if (draft.active) field.focus({preventScroll: true});
                field.setSelectionRange(draft.start, draft.end, draft.direction);
            }
            document.querySelectorAll(scrollAreas).forEach((area, i) => {
                if (positions[i]) area.scrollTo(...positions[i]);
            });
            upgradePending = false;
        } catch (error) {
            console.warn("Cassini refresh failed", error);
        } finally {
            for (const {node} of staged) node.remove();
            if (upgradePending && !lifetime.signal.aborted) {
                window.setTimeout(refreshWhenReady, snapshot === interaction ? 5000 : 500);
            }
        }
    }

    listen(document, "input", event => {
        lastInput = performance.now();
        const field = event.target;
        if (field.matches?.('[hx-post][hx-trigger*="cassini-flush"]') &&
                field.closest(".vs-screen")) {
            field.dataset.draftPending = "true";
        }
    }, true);

    const chatEditors = "#message, .vs-record-chat textarea";
    const retryDelays = new WeakMap();

    function busyScreen() {
        return deferredScreenActions.size || document.querySelector(
            ".htmx-request, [data-pending-field-requests], .vs-recording, .vs-filter-popup[open]") ||
            // The filter dialog can have a layout box inside closed details.
            Array.from(document.querySelectorAll("[role=dialog], [role=alertdialog]"))
                .some(dialog => !dialog.closest("details:not([open])") && isVisible(dialog));
    }

    function refreshWhenReady() {
        if (document.hidden || !navigator.onLine || busyScreen() ||
                performance.now() - lastInput < 800 ||
                Array.from(document.querySelectorAll("input[type=file]")).some(input => input.files.length)) {
            window.setTimeout(refreshWhenReady, 500);
            return;
        }
        // Only retry a field update, never a business action. Its usual
        // change event may already have fired while the server was down.
        const draft = document.querySelector("[data-draft-pending]");
        if (draft) {
            if (draft.dataset.draftPending === "true" && draft.validity?.valid) {
                draft.dataset.draftPending = "retry";
                draft.dispatchEvent(new Event("cassini-flush", {bubbles: true}));
            }
            const delay = retryDelays.get(draft) || 1000;
            retryDelays.set(draft, Math.min(15000, delay * 2));
            window.setTimeout(refreshWhenReady, delay);
            return;
        }
        const field = document.activeElement;
        if (field?.matches(editing) && !field.matches(chatEditors) && !field.readOnly &&
                (field.isContentEditable || !field.validity?.valid ||
                    field.value !== (field.dataset.serverValue ?? field.defaultValue ?? field.value))) {
            window.setTimeout(refreshWhenReady, 500);
            return;
        }
        refreshShell();
    }

    function checkVersion(version, started) {
        if (upgradePending || !clientVersion || !document.getElementById("cassini")) return;
        if ((Number(started) > pageLoaded) || (version && version !== clientVersion)) {
            upgradePending = true;
            window.setTimeout(refreshWhenReady, Math.random() * 3000);
        }
    }

    async function probeVersion(busAttempt = 0) {
        if (checkingVersion || document.hidden || lifetime.signal.aborted) return;
        if (!connectionNotice && (!clientVersion || upgradePending ||
                !document.getElementById("cassini"))) return;
        window.clearTimeout(reconnectTimer);
        checkingVersion = true;
        try {
            const response = await fetch(cassiniDatabasePrefix() + "/cassini/version",
                {cache: "no-store", signal: AbortSignal.timeout(6000)});
            const version = response.headers.get("X-Cassini-Version");
            if (response.ok && version && !lifetime.signal.aborted) {
                busAttempt = 0;
                connectionRestored();
                checkVersion(version, response.headers.get("X-Cassini-Started"));
            }
        } catch {
            // A dropped connection alone is not evidence of a restart.
        } finally {
            checkingVersion = false;
            if (connectionNotice && !lifetime.signal.aborted) {
                window.clearTimeout(reconnectTimer);
                reconnectDelay = Math.min(15000, reconnectDelay * 2);
                reconnectTimer = window.setTimeout(probeVersion, reconnectDelay);
            } else if (busAttempt && busAttempt < 5 && !lifetime.signal.aborted) {
                reconnectTimer = window.setTimeout(
                    () => probeVersion(busAttempt + 1), 1000 * 2 ** (busAttempt - 1));
            }
        }
    }

    function refreshVisibleScreen() {
        if (connectionNotice) return probeVersion();
        if (!clientVersion || !document.getElementById("cassini") ||
                checkingVersion || document.hidden || upgradePending) return;
        if (busyScreen() || document.querySelector("details[open], [data-draft-pending]")) {
            return probeVersion();
        }
        const focused = document.activeElement?.matches(editing);
        const screen = document.querySelector("#active-panel > [data-refresh-url]");
        if (!focused && screen && !screen.querySelector(".vs-record-chat")) {
            screen.dataset.initialFocus = "false";
            window.htmx.ajax("POST", screen.dataset.refreshUrl, {
                source: screen, target: screen, swap: "outerHTML",
                headers: {
                    "X-Cassini-Refresh": "idle",
                    "X-Cassini-Deferred": screen.dataset.refreshDeferred || "",
                },
            }).catch(() => {}); // Retry when the page becomes visible again.
        } else {
            probeVersion();
        }
    }

    listen(document, "htmx:afterRequest", event => {
        const mode = event.detail.requestConfig?.headers["X-Cassini-Branch"];
        if (mode && mode !== "load" && (event.detail.failed ||
                event.detail.xhr?.getResponseHeader("HX-Reswap") === "none")) {
            const row = event.detail.elt.closest(".vs-menu-row");
            if (row) setMenuExpanded(row, mode === "close");
        } else if (mode === "close" && event.detail.successful) {
            const row = event.detail.elt.closest(".vs-menu-row");
            row?.nextElementSibling.querySelectorAll(".vs-menu-row.vs-hierarchy-expanded")
                .forEach(child => setMenuExpanded(child, false));
        }
        const xhr = event.detail.xhr;
        if (xhr?.status >= 200 && xhr.status < 300) {
            if (xhr.getResponseHeader("X-Cassini-Version")) connectionRestored();
            checkVersion(xhr.getResponseHeader("X-Cassini-Version"),
                xhr.getResponseHeader("X-Cassini-Started"));
        }
    });
    listen(document, "visibilitychange", refreshVisibleScreen);
    listen(window, "online", () => probeVersion());

    function initializeClient() {
        const app = document.getElementById("cassini");
        if (app && window.BroadcastChannel) {
            // Notify sibling windows even when the server bus is unavailable.
            tabChannel = new BroadcastChannel("cassini.tabs:" +
                cassiniDatabasePrefix() + ":" + app.dataset.busUser);
            let requested = detachHash.exec(location.hash)?.[1];
            listen(tabChannel, "message", ({data}) => {
                if (data.moving !== undefined) {
                    const panel = document.getElementById("workspace");
                    if (panel?.dataset.workspace !== data.workspace) return;
                    if (data.moving) showTabMove(60000);
                    else if (!panel.dataset.refreshingTabs) finishTabMove?.();
                } else if (data.request) {
                    if (draggedTab?.token !== data.request || draggedTab.expires < Date.now()) return;
                    const {token, source} = draggedTab;
                    draggedTab = null;
                    const offer = () => tabChannel.postMessage({token, source});
                    if (!waitForDraft(document.getElementById("workspace"), offer)) offer();
                } else if (data.token) {
                    if (data.token !== requested) return;
                    requested = null;
                    receiveTab(data.source);
                } else {
                    if (draggedTab?.source.tab === data.tab) draggedTab = null;
                    refreshMovedTab(data);
                }
            });
            if (requested) {
                history.replaceState(history.state, "", location.pathname + location.search);
                tabChannel.postMessage({request: requested});
            }
            listen(lifetime.signal, "abort", () => {
                tabChannel.close();
                tabChannel = null;
            });
            listen(document, "cassini-tab-moved", event => {
                const {workspace, tab} = event.detail;
                tabChannel.postMessage({workspace, tab});
            });
        }
        listen(document, "voyager-download", function (event) {
            startDownloads(event.detail && (
                event.detail.value || event.detail));
        });
        listen(document, "cassini-open-url", function (event) {
            openURLs(event.detail && (
                event.detail.value || event.detail));
        });
        window.htmx.config.historyCacheSize = 0;
        // A tab's HTMX response contains only workspace fragments. History
        // navigation needs the full page, including the header and sidebar.
        window.htmx.config.refreshOnHistoryMiss = true;
        // Tab buttons must be usable as soon as the new strip appears.
        window.htmx.config.defaultSettleDelay = 0;
        if (!resuming) {
            initializeCompactLayout(
                performance.getEntriesByType("navigation")[0]?.type === "reload");
        }
        initializeShell();
        syncAutoLockLayout();
        // The previous client may have upgraded this script and the
        // version meta tag while skipping an absolute stylesheet URL.
        if (resuming && changedAssets(JSON.parse(versionMeta.dataset.assets)).length) {
            upgradePending = true;
            window.setTimeout(refreshWhenReady, 0);
        }
        if (!resuming && document.documentElement.dataset.timezoneChanged) {
            refreshShell();
        }
        if (!resuming) offerPush().catch(() => {});
        const notification = location.hash.match(/^#notification-(\d+)$/);
        if (!resuming && notification) {
            history.replaceState(history.state, "", location.pathname + location.search);
            openPushNotification(Number(notification[1]));
        } else if (!resuming) restoreReloadFocus();
        scheduleInitialFormFocus();
    }

    function initializeShell() {
        syncTreeSelection(document);
        syncShellState();
        syncWorkspaceStickyOffsets();
        window.requestAnimationFrame(syncWorkspaceStickyOffsets);
        syncChatWatch();
        initializeHelp();
        initializeSeasonalLogo();
        initializeSearchCompletions();
        initializeDynamicWidgets();
    }

    // A cookie identifies the login, not a browsing context. Hold the
    // workspace only for this document's lifetime, including hot upgrades.
    async function claimWindow() {
        const app = document.getElementById("cassini");
        if (!app) return initializeClient();
        if (detachHash.test(location.hash)) showTabMove(15000);
        const shell = app.dataset.shellUrl;
        const key = "cassini.window:" + cassiniDatabasePrefix() + ":" + app.dataset.busUser;
        const owner = key + ":" + shell;
        const requested = Array.from(app.querySelectorAll(".vs-tab-title"))
            .find(button => button.getAttribute("hx-post") === location.pathname);
        let previous;
        try { previous = sessionStorage.getItem(key); } catch {}
        function ready() {
            try { sessionStorage.setItem(key, shell); } catch {}
            app.inert = false;
            app.style.visibility = "";
            initializeClient();
            if (requested?.getAttribute("aria-selected") === "false") requested.click();
        }
        async function separate() {
            const copy = !detachHash.test(location.hash) &&
                (previous === shell || location.pathname.includes("/tab/"));
            const endpoint = new URL(shell.replace(/app$/, "shell/" +
                (copy ? "fork" : "blank")), location.href);
            if (requested) endpoint.searchParams.set("active", requested.closest("li").dataset.tabId);
            try {
                const response = await fetch(endpoint, {method: "POST"});
                if (response.redirected) return location.replace(response.url);
                const path = await response.text();
                if (response.ok && path.startsWith(cassiniDatabasePrefix() + "/cassini/w/")) {
                    return location.replace(path + location.hash);
                }
            } catch {}
            finishTabMove?.();
            // Never enable the source workspace when creating a copy failed.
            const retry = document.createElement("button");
            retry.className = "vs-button";
            retry.textContent = tr("Retry");
            retry.onclick = () => location.reload();
            app.replaceChildren(tr("The server could not complete this action."), retry);
            app.inert = false;
            app.style.visibility = "";
        }
        app.inert = true;
        app.style.visibility = "hidden";
        if (navigator.locks) {
            return navigator.locks.request(owner, {ifAvailable: true}, lock => {
                if (!lock) return separate();
                const release = new Promise(resolve =>
                    window.addEventListener("pagehide", resolve, {once: true}));
                ready();
                return release;
            });
        }
        // Web Locks are unavailable on plain HTTP.
        const channel = new BroadcastChannel(owner);
        const priority = Math.random();
        let occupied = false;
        channel.onmessage = event => {
            if (event.data === "occupied" || event.data < priority) occupied = true;
            else channel.postMessage(priority);
        };
        channel.postMessage(priority);
        await new Promise(resolve => setTimeout(resolve, 100));
        if (occupied) {
            channel.close();
            return separate();
        }
        channel.onmessage = event => {
            if (typeof event.data === "number") channel.postMessage("occupied");
        };
        window.addEventListener("pagehide", () => channel.close(), {once: true});
        ready();
    }

    listen(window, "pagehide", () => {
        const child = popup;
        popup = null;
        child?.close();
    });
    if (floating) listen(window, "DOMContentLoaded", initializePopup);
    else if (resuming) initializeClient();
    else listen(window, "DOMContentLoaded", claimWindow);
    listen(window, "load", syncWorkspaceStickyOffsets);
    listen(window, "resize", syncWorkspaceStickyOffsets);
    listen(document, "scroll", scheduleWorkspaceStickyOffsets, true);
}());
