// Applies only to the one-time settings sync. No sign-in UI or cloud project sync.
const {app, session} = require("electron");
const fs = require("node:fs");
const mark = name => {
    try {
        fs.writeFileSync("/tmp/cricut-state/" + name, "", {flag: "wx", mode: 0o600});
    } catch (e) {
        if (e.code !== "EEXIST") throw e;
    }
};
function permit(url, method) {
    if (url.protocol !== "https:") return false;
    if (url.hostname === "auth.cricut.com") {
        return ["GET", "OPTIONS"].includes(method) ||
            (method === "POST" && /\/token$/.test(url.pathname));
    }
    if (url.hostname !== "apis.cricut.com" || !["GET", "OPTIONS", "HEAD"].includes(method)) {
        return false;
    }
    return !/project|canvas|upload|sync|asset|images|fonts|material|purchase|payment|analytics/i.test(url.pathname);
}
app.once("browser-window-created", () => {
    const web = session.defaultSession.webRequest;
    web.onBeforeRequest(
        {urls: ["https://*/*", "http://*/*", "wss://*/*", "ws://*/*"]},
        ({url, method}, done) => done({cancel: !permit(new URL(url), method)})
    );
    web.onCompleted(
        {urls: ["https://apis.cricut.com/v4/Users/Settings"]},
        ({method, statusCode, fromCache}) => {
            if (method !== "GET") return;
            if (statusCode === 200 && !fromCache) mark("settings-http-ok");
            else if (statusCode === 401 || statusCode === 403) mark("settings-denied");
        }
    );
});
