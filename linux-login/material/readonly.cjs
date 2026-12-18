// Applies only to the bounded materials import. No sign-in UI in this mode.
const {app, session} = require("electron");
const fs = require("node:fs");
const label = fs.readFileSync("/opt/machine-label", "utf8");
if (!/^[A-Z][0-9]{6}[A-Z][A-Z0-9][0-9]{3}$/.test(label)) throw Error("Invalid label");
const material = "/materials/Machines/" + label + "/materials";
const mark = name => fs.writeFileSync("/tmp/cricut-state/" + name, "", {mode: 0o600});
function permit(url, method) {
    if (url.protocol !== "https:") return false;
    if (url.hostname === "auth.cricut.com") {
        return ["GET", "OPTIONS"].includes(method) ||
            (method === "POST" && /\/token$/.test(url.pathname));
    }
    if (url.hostname !== "apis.cricut.com" || !["GET", "OPTIONS", "HEAD"].includes(method)) {
        return false;
    }
    if (url.pathname === material) return true;
    return !/project|canvas|upload|sync|asset|images|fonts|material|purchase|payment|analytics/i.test(url.pathname);
}
app.on("web-contents-created", (_, contents) => {
    contents.on("console-message", (_, details) => {
        if (details.message === "CRICUT-MATERIALS started") mark("materials-started");
        if (details.message === "CRICUT-MATERIALS failed") mark("materials-failed");
    });
});
app.once("browser-window-created", () => {
    const web = session.defaultSession.webRequest;
    web.onBeforeRequest(
        {urls: ["https://*/*", "http://*/*", "wss://*/*", "ws://*/*"]},
        ({url, method}, done) => done({cancel: !permit(new URL(url), method)})
    );
    web.onCompleted(
        {urls: ["https://apis.cricut.com" + material + "*", "https://apis.cricut.com/v4/Users/Settings"]},
        ({url, method, statusCode, fromCache}) => {
            if (method !== "GET") return;
            const kind = new URL(url).pathname === material ? "materials" : "settings";
            if (statusCode === 200 && !fromCache) mark(kind + "-http-ok");
            else if (statusCode === 401 || statusCode === 403) mark(kind + "-denied");
        }
    );
});
