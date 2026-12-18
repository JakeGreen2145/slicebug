// Bootstrap the original archive. No login renderer, network or credential handling here.
const {app} = require("electron");
const {writeSync} = require("node:fs");
const archive = "/opt/electron/Resources/app.asar";
const managed = require("./session.cjs");
if (require("node:fs").existsSync("/opt/readonly.cjs")) require("/opt/readonly.cjs");
const check = process.argv.includes("--check-login-window");
app.enableSandbox();
app.setAppPath(archive);
app.setName("Cricut Design Space");
app.setVersion("10.16.114");

let requested = false;
let presented = false;
let signInView = false;
function note(stage) {
    writeSync(2, "CRICUT-LINUX " + stage + "\n");
}
function fail() {
    note("failed");
    app.exit(1);
}
const timeout = setTimeout(() => {
    if (check) fail();
    else note("timeout");
}, 60000);

function localView(contents, component) {
    if (contents.isDestroyed()) return false;
    const current = contents.getURL().split(/[?#]/, 1)[0];
    return current === "file://" + archive + "/" + component + "/index.html";
}

const showTabs = require("./show-tabs.cjs");
const isTabs = contents => localView(contents, "design-space-tabs");
// Home and Canvas are attached views, not separate desktop windows.
app.on("web-contents-created", (_, contents) => {
    contents.on("did-finish-load", () => {
        for (const view of ["app", "tabs", "home"]) {
            if (!localView(contents, "design-space-" + view)) continue;
            managed.loaded(view);
            note(view);
            if (view === "home") clearTimeout(timeout);
        }
    });
    contents.on("render-process-gone", (_, details) => {
        if (details.reason !== "clean-exit") note("renderer-error");
    });
});
app.on("browser-window-created", (_, win) => {
    const contents = win.webContents;
    let handledTabs = false;
    contents.on("did-finish-load", () => {
        if (!handledTabs && isTabs(contents)) {
            handledTabs = true;
            showTabs(win, isTabs, note);
        }
        if (localView(contents, "design-space-login")) {
            signInView = true;
            note("renderer");
        }
        if (!signInView || presented || !contents.getURL().startsWith("https://auth.cricut.com/")) return;
        presented = true;
        clearTimeout(timeout);
        note("ready");
        if (managed.mode === "headless") return managed.needsLogin();
        if (check) return setTimeout(() => app.exit(0), 300);
        win.show();
        win.focus();
    });
});

// Wait until the original welcome view has initialized. Ask it to use the
// built-in Electron sign-in option instead of opening an external web browser.
app.once("browser-window-created", (_, welcome) => {
    const contents = welcome.webContents;
    const started = Date.now();
    let busy = false;
    const wait = setInterval(async () => {
        if (requested || contents.isDestroyed() || presented || managed.hasHome()) return clearInterval(wait);
        if (busy || !localView(contents, "cricut-app-design-space-about2")) return;
        busy = true;
        try {
            const ready = await contents.executeJavaScript(
                "Boolean(document.querySelector('.cr-welcome__setup') && window.ipcBridge?.loginOpenWindow)"
            );
            if (!ready || !localView(contents, "cricut-app-design-space-about2")) return;
            if (managed.hasHome()) return clearInterval(wait);
            // Allow an existing profile to restore itself before requesting sign-in.
            if (managed.mode && Date.now() - started < 15000) return;
            if (managed.mode === "headless") {
                clearInterval(wait);
                managed.needsLogin();
                return;
            }
            requested = true;
            clearInterval(wait);
            note("welcome");
            await contents.executeJavaScript('void window.ipcBridge.loginOpenWindow("LoginOpenWindow", false)');
        } catch {
            // Desktop initialization can replace the first local page.
            if (requested) fail();
        } finally {
            busy = false;
        }
    }, 350);
    setTimeout(() => clearInterval(wait), 60000);
});

require(archive + "/cricut-ele-design-space/main.js");
