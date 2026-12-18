"use strict";

// Only act once on a newly created local tabs shell. A hidden welcome,
// login, background canvas or remote page must never trigger the fallback.
function showTabs(win, isTabs, note, delay = 3500) {
    if (win.isDestroyed() || !isTabs(win.webContents)) return;
    if (win.isVisible()) return note("visible");
    const timer = setTimeout(() => {
        if (win.isDestroyed() || win.isMinimized() || win.isVisible() ||
            !isTabs(win.webContents)) return;
        note("presenting");
        win.show();
        win.focus();
    }, delay);
    const cancel = () => clearTimeout(timer);
    win.once("closed", cancel);
    win.once("show", () => { cancel(); note("visible"); });
    win.webContents.once("did-start-navigation", (_, _url, inPlace, mainFrame) => {
        if (mainFrame && !inPlace) cancel();
    });
}
module.exports = showTabs;
