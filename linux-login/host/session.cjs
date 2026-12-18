"use strict";
const {existsSync, writeFileSync} = require("node:fs");
const {app} = require("electron");
const dir = "/tmp/cricut-state/";
const mode = process.argv.includes("--cricut-headless") ? "headless" :
    process.argv.includes("--cricut-interactive") ? "desktop" : "";
let home = false;
let quitting = false;

function mark(stage) {
    if (!mode) return;
    try {
        writeFileSync(dir + stage, "", {flag: "wx", mode: 0o600});
    } catch (e) {
        if (e.code !== "EEXIST") throw e;
    }
}
function quit() {
    if (quitting) return;
    quitting = true;
    app.quit();
    setTimeout(() => app.exit(0), 5000).unref();
}
if (mode) {
    // Observe only the fixed settings endpoint's completion status. No
    // request modification, login listeners, response contents or headers.
    app.once("ready", () => {
        const filter = {urls: ["https://apis.cricut.com/v4/Users/Settings"]};
        const {session} = require("electron");
        session.defaultSession.webRequest.onCompleted(filter, ({method, statusCode, fromCache}) => {
            if (method !== "GET") return;
            if (statusCode === 200 && fromCache === false) mark("settings-http-ok");
            else if (statusCode === 401 || statusCode === 403) mark("settings-denied");
        });
    });
    setInterval(() => {
        if (existsSync(dir + "stop")) quit();
    }, 300).unref();
}
function loaded(view) {
    if (view === "home") home = true;
    mark(view);
}
function needsLogin() {
    if (mode !== "headless" || home || quitting) return;
    mark("login-required");
    quit();
}
module.exports = {mode, loaded, needsLogin, hasHome: () => home};
