"use strict";

/**
 * The own app in a window of its own, on Linux.
 *
 * The window shows the page that the bot serves, and that page gets nothing
 * from this app: no preload, no bridge, no Node. What it may do is in
 * `rules.js`. The screens this app has itself, for the first start and for while
 * there is no page, live in a view of their own on top of it (`local/`), which
 * never loads anything else.
 *
 * Why it is built this way: docs/design/shells.md in the bot's repo.
 */

const path = require("node:path");
const { app, BrowserWindow, clipboard, ipcMain, Menu, screen, session, shell, WebContentsView } = require("electron");
const { mayUse, readAddress, readCode, userAgent, whereTo } = require("./rules.js");
const { Settings } = require("./settings.js");

/** Only for tests: lets in http on this machine and opens the developer tools. */
const TEST = process.argv.includes("--own-app-test");
const BACKGROUND = "#0b0c0e";
/** A PC that is off gives no answer at all, and Chromium would wait for minutes. */
const LOAD_MS = 15_000;
const LOCAL_PAGE = path.join(__dirname, "local", "page.html");
const hostOf = (address) => new URL(address).host;

app.enableSandbox();
app.setPath("userData", path.join(app.getPath("appData"), "own-app-desktop"));

/** @type {BrowserWindow | null} */
let win = null;
/** @type {WebContentsView | null} The own screens, only there while one of them shows. */
let overlay = null;
/** What is in front: the page, or an own screen that only draws what is in here. */
const PAGE = { screen: "page" };
let shown = PAGE;
/** What the owner is asked about, until they said yes. */
let asked = { address: "", code: null };
/** Whether the page of the bot is there, behind whatever shows. */
let ready = false;
/** Where the page is, or has to go, from the # on. */
let place = "";
let settings;
let timer;

// --- the page of the bot -----------------------------------------------------

/** Opens the page, and without a place to go where it was. The own screen stays until it is there. */
function open(where = place) {
  const contents = win?.webContents;
  if (!contents) return;
  // Also the place to go when this fails and is tried again.
  place = where;
  show({ screen: "wait", host: hostOf(settings.address) });
  clearTimeout(timer);
  timer = setTimeout(() => {
    contents.stop();
    offline();
  }, LOAD_MS);
  // How it ends comes in through the events below.
  const load = () => contents.loadURL(`${settings.address}/${place}`).catch(() => {});
  // From an error page a link that differs in its last part alone would load nothing.
  if (ready) load();
  else contents.loadURL("about:blank").then(load, load);
}

function arrived() {
  clearTimeout(timer);
  // What came before was no page of the bot.
  if (!ready) win.webContents.navigationHistory.clear();
  ready = true;
  if (shown.screen === "wait") hide();
}

function offline(crashed = false) {
  clearTimeout(timer);
  ready = false;
  if (!asking()) show({ screen: "offline", host: hostOf(settings.address), crashed });
}

function reload() {
  if (shown.screen === "offline") open();
  else if (shown === PAGE) win?.webContents.reload();
}

function outside(url) {
  if (whereTo(settings.address, url) === "outside") shell.openExternal(url).catch(() => {});
}

/** For every page there is, also one that a page would make itself. */
app.on("web-contents-created", (_event, contents) => {
  const isPage = () => contents === win?.webContents;
  contents.on("will-attach-webview", (event) => event.preventDefault());
  contents.setWindowOpenHandler(({ url }) => {
    if (isPage()) outside(url);
    return { action: "deny" };
  });
  contents.on("will-frame-navigate", (event) => {
    if (isPage() && whereTo(settings.address, event.url) === "inside") return;
    event.preventDefault();
    if (isPage() && event.isMainFrame) outside(event.url);
  });
  contents.on("will-redirect", (event) => {
    if (isPage() && whereTo(settings.address, event.url) === "inside") return;
    event.preventDefault();
    // The bot sends nobody anywhere else, so this is not the bot.
    if (isPage() && event.isMainFrame) offline();
  });
});

function watchPage(contents) {
  contents.on("did-navigate", (_event, url, status) => {
    if (whereTo(settings.address, url) !== "inside") return;
    // `tailscale serve` answers for a bot that is not running, with a 502.
    if (status >= 400) return offline();
    place = new URL(url).hash;
    arrived();
  });
  contents.on("did-navigate-in-page", (_event, url, isMainFrame) => {
    if (!isMainFrame || !ready) return;
    place = new URL(url).hash;
    arrived();
  });
  contents.on("did-fail-load", (_event, code, _what, _url, isMainFrame) => {
    // -3 is a load that made room for another one.
    if (isMainFrame && code !== -3) offline();
  });
  contents.on("render-process-gone", (_event, { reason }) => {
    if (reason !== "clean-exit") offline(true);
  });
  contents.on("context-menu", (_event, { editFlags, linkURL, isEditable, selectionText }) => {
    const items = [];
    if (linkURL) items.push({ label: "Copy link", click: () => clipboard.writeText(linkURL) });
    if (isEditable) items.push({ role: "cut", enabled: editFlags.canCut });
    if (isEditable || selectionText.trim()) items.push({ role: "copy", enabled: editFlags.canCopy });
    if (isEditable) items.push({ role: "paste", enabled: editFlags.canPaste });
    if (items.length) Menu.buildFromTemplate(items).popup({ window: win });
  });
}

/** What a page may use. The own screens are in a session where nothing is allowed. */
function guard(partition, own) {
  partition.setPermissionRequestHandler((contents, permission, answer, details) => {
    const origin = details.securityOrigin || details.requestingUrl;
    answer(contents === win?.webContents && details.isMainFrame && mayUse(own(), permission, origin, details.mediaTypes));
  });
  partition.setPermissionCheckHandler((contents, permission, origin, details) =>
    contents === win?.webContents && details.isMainFrame && mayUse(own(), permission, origin, [details.mediaType]));
  partition.on("will-download", (event, item) => {
    event.preventDefault();
    // The browser has a place for files, and shows what came in.
    const url = item.getURL();
    if (whereTo(own(), url) !== "nowhere") shell.openExternal(url).catch(() => {});
  });
  partition.setSpellCheckerEnabled(false);    // it would get its word lists from Google
}

// --- the own screens ---------------------------------------------------------

/**
 * Whether the owner is typing an address or is asked about one. Nothing but the
 * owner takes those screens away, whatever happens to the page behind them.
 */
const asking = () => shown.screen === "start" || shown.screen === "ask";

function show(state) {
  shown = state;
  if (!win) return;
  if (overlay) {
    overlay.webContents.send("own-app:state", shown);
    return;
  }
  overlay = new WebContentsView({
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      partition: "own-screens",
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      spellcheck: false,
      devTools: TEST,
    },
  });
  overlay.setBackgroundColor(BACKGROUND);
  const contents = overlay.webContents;
  contents.on("did-finish-load", () => {
    contents.send("own-app:state", shown);
    contents.focus();
  });
  win.contentView.addChildView(overlay);
  fit();
  contents.loadFile(LOCAL_PAGE);
}

function hide() {
  shown = PAGE;
  if (!overlay || !win) return;
  win.contentView.removeChildView(overlay);
  overlay.webContents.close();
  overlay = null;
  win.webContents.focus();
}

function fit() {
  if (!overlay || !win) return;
  const { width, height } = win.getContentBounds();
  overlay.setBounds({ x: 0, y: 0, width, height });
}

function start(problem = null, text = settings.address ?? settings.offered ?? "", code = "") {
  show({ screen: "start", text, code, problem, back: settings.address !== null });
}

/** Everything the own screens can ask for. */
function act(what, text = "", code = "") {
  if (what === "look") {
    const { address, code: linked, refused } = readAddress(text, TEST);
    const typed = code.trim() === "" ? linked : readCode(code);
    if (refused) start(refused, text, code);
    else if (code.trim() !== "" && typed === null) start("code", text, code);
    else {
      asked = { address, code: typed };
      show({ screen: "ask", host: hostOf(address) });
    }
  } else if (what === "yes" && asked.address) {
    // The page of another bot does not stay behind this one, for Back to find.
    if (asked.address !== settings.address) ready = false;
    settings.save({ address: asked.address });
    const where = asked.code ? `#/pair/${asked.code}` : "";
    asked = { address: "", code: null };
    open(where);
  } else if (what === "change") {
    start();
  } else if (what === "back" && ready) {
    hide();
  } else if ((what === "back" || what === "again") && settings.address) {
    open();
  }
}

ipcMain.on("own-app:act", (event, what, text, code) => {
  const page = overlay?.webContents;
  if (!page || event.sender !== page || event.senderFrame !== page.mainFrame) return;
  if ([what, text, code].every((value) => typeof value === "string" && value.length < 2000)) act(what, text, code);
});

// --- the window --------------------------------------------------------------

function makeWindow() {
  const { maximized, ...bounds } = settings.window;
  // The screen it was on can be gone.
  const onScreen = bounds.x !== undefined && screen.getAllDisplays().some(({ workArea: area }) =>
    bounds.x < area.x + area.width - 80 && bounds.x + bounds.width > area.x + 80
    && bounds.y < area.y + area.height - 80 && bounds.y >= area.y - 40);
  if (!onScreen) {
    delete bounds.x;
    delete bounds.y;
  }
  win = new BrowserWindow({
    ...bounds,
    minWidth: 360,
    minHeight: 480,
    title: app.name,
    backgroundColor: BACKGROUND,
    webPreferences: {
      partition: "persist:own-app",
      sandbox: true,
      contextIsolation: true,
      nodeIntegration: false,
      webSecurity: true,
      spellcheck: false,
      devTools: TEST,
    },
  });
  win.setMenuBarVisibility(false);
  if (maximized) win.maximize();
  win.on("resize", fit);
  win.on("close", () => {
    settings.save({ window: { ...win.getNormalBounds(), maximized: win.isMaximized() } });
  });
  win.on("closed", () => {
    clearTimeout(timer);
    win = overlay = null;
  });
  watchPage(win.webContents);
}

/** Never seen: this is where the keys are. */
function keys() {
  const more = (accelerator, click) => ({ label: accelerator, accelerator, click });
  const page = () => win?.webContents;
  const go = (step) => {
    const history = page()?.navigationHistory;
    if (shown === PAGE && history?.canGoToOffset(step)) history.goToOffset(step);
  };
  return Menu.buildFromTemplate([
    {
      label: app.name,
      submenu: [
        more("CmdOrCtrl+R", reload),
        more("F5", reload),
        more("Alt+Left", () => go(-1)),
        more("Alt+Right", () => go(1)),
        more("CmdOrCtrl+L", () => shown.screen === "start" || start()),
        { role: "zoomIn" },
        more("CmdOrCtrl+=", () => page()?.setZoomLevel(page().getZoomLevel() + 0.5)),
        { role: "zoomOut" },
        { role: "resetZoom" },
        { role: "togglefullscreen" },
        { role: "close" },
        { role: "quit" },
        ...(TEST ? [{ role: "toggleDevTools" }] : []),
      ],
    },
  ]);
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (win?.isMinimized()) win.restore();
    win?.focus();
  });
  app.on("window-all-closed", () => app.quit());
  app.whenReady().then(() => {
    settings = new Settings(app.getPath("userData"), TEST);
    const own = session.fromPartition("persist:own-app");
    own.setUserAgent(userAgent(process.versions.chrome, app.getVersion()));
    guard(own, () => settings.address);
    for (const other of [session.fromPartition("own-screens"), session.defaultSession]) guard(other, () => null);
    Menu.setApplicationMenu(keys());
    makeWindow();
    if (settings.address) open();
    else start();
  });
}
