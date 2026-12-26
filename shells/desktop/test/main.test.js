"use strict";

/** What main.js does when a page comes, fails or goes, with a made-up Electron. */

const { test } = require("node:test");
const assert = require("node:assert/strict");
const EventEmitter = require("node:events");
const fs = require("node:fs");
const Module = require("node:module");
const os = require("node:os");
const path = require("node:path");

const MAIN = require.resolve("../main.js");
const BOX = "https://box.example.ts.net:8443";
const OTHER = "https://other.example.ts.net";

// Only Electron has this one.
process.versions.chrome ??= "150.0.0.0";

class Contents extends EventEmitter {
  loads = [];
  reloads = 0;
  cleared = 0;
  navigationHistory = { clear: () => void this.cleared++, canGoToOffset: () => false };
  setWindowOpenHandler() {}
  loadFile() {}
  focus() {}
  stop() {}
  close() {}
  reload() {
    this.reloads++;
  }
  async loadURL(url) {
    this.loads.push(url);
  }
  send(_channel, state) {
    this.state = state;
  }
}

/** The app, started, and what a test does to it. */
async function start(t, saved = { address: BOX }) {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "own-app-main-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  fs.mkdirSync(path.join(home, "own-app-desktop"));
  fs.writeFileSync(path.join(home, "own-app-desktop", "settings.json"), JSON.stringify(saved));

  const paths = { appData: home };
  const ipcMain = new EventEmitter();
  const views = [];
  let win;
  let menu;
  const partition = {
    on() {}, setUserAgent() {}, setSpellCheckerEnabled() {}, setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
  };
  const electron = {
    app: Object.assign(new EventEmitter(), {
      name: "Own app", enableSandbox() {}, quit() {}, getVersion: () => "1.0.0", requestSingleInstanceLock: () => true,
      whenReady: () => Promise.resolve(), getPath: (name) => paths[name], setPath: (name, to) => void (paths[name] = to),
    }),
    BrowserWindow: class extends EventEmitter {
      webContents = new Contents();
      contentView = { addChildView: (view) => views.push(view), removeChildView: () => views.pop() };
      constructor() {
        super();
        win = this;
      }
      setMenuBarVisibility() {}
      getContentBounds() {
        return { width: 900, height: 700 };
      }
    },
    WebContentsView: class {
      webContents = new Contents();
      setBackgroundColor() {}
      setBounds() {}
    },
    Menu: { buildFromTemplate: (items) => items, setApplicationMenu: (items) => void (menu = items[0].submenu) },
    ipcMain, clipboard: {}, shell: {}, screen: { getAllDisplays: () => [] },
    session: { fromPartition: () => partition, defaultSession: partition },
  };
  const load = Module._load;
  Module._load = (name, ...more) => (name === "electron" ? electron : load(name, ...more));
  delete require.cache[MAIN];
  try {
    require(MAIN);
  } finally {
    Module._load = load;
  }
  const settle = () => new Promise(setImmediate);
  await settle();
  const page = win.webContents;
  return {
    page,
    /** The own screen that is in front, or null for the page. */
    screen: () => {
      const own = views.at(-1)?.webContents;
      own?.emit("did-finish-load");
      return own?.state ?? null;
    },
    press: (key) => menu.find(({ accelerator }) => accelerator === key).click(),
    act: (what, text = "", code = "") => {
      const own = views.at(-1).webContents;
      own.mainFrame ??= {};
      ipcMain.emit("own-app:act", { sender: own, senderFrame: own.mainFrame }, what, text, code);
      return settle();
    },
    arrives: (url, status = 200) => page.emit("did-navigate", {}, url, status),
    moves: (url) => page.emit("did-navigate-in-page", {}, url, true),
    fails: () => page.emit("did-fail-load", {}, -118, "", "", true),
  };
}

test("a code goes along again when the bot was not there", async (t) => {
  const app = await start(t, {});
  assert.equal(app.screen().screen, "start");
  await app.act("look", `${BOX}/#/pair/QX7M4RTB`);
  assert.deepEqual(app.screen(), { screen: "ask", host: "box.example.ts.net:8443" });
  assert.deepEqual(app.page.loads, []);
  await app.act("yes");
  assert.equal(app.page.loads.at(-1), `${BOX}/#/pair/QX7M4RTB`);
  app.fails();
  assert.equal(app.screen().screen, "offline");
  await app.act("again");
  assert.equal(app.screen().screen, "wait");
  assert.equal(app.page.loads.at(-1), `${BOX}/#/pair/QX7M4RTB`);
  app.arrives(`${BOX}/#/pair/QX7M4RTB`);
  assert.equal(app.screen(), null);
  // The page takes it out of its address, and then it is not sent again.
  app.moves(`${BOX}/#/pair`);
  app.page.emit("render-process-gone", {}, { reason: "crashed" });
  await app.act("again");
  assert.equal(app.page.loads.at(-1), `${BOX}/#/pair`);
});

test("it comes back where it was", async (t) => {
  const app = await start(t);
  assert.equal(app.page.loads.at(-1), `${BOX}/`);
  app.arrives(`${BOX}/`);
  app.moves(`${BOX}/#/thread/9`);
  app.press("F5");
  assert.equal(app.page.reloads, 1);
  app.arrives(`${BOX}/#/thread/9`, 502);
  assert.deepEqual(app.screen(), { screen: "offline", host: "box.example.ts.net:8443", crashed: false });
  app.press("F5");
  await new Promise(setImmediate);
  assert.equal(app.page.loads.at(-1), `${BOX}/#/thread/9`);
  assert.equal(app.page.reloads, 1);
  t.mock.timers.tick(15_000);
  assert.equal(app.screen().screen, "offline");
});

test("nothing takes away what somebody types", async (t) => {
  const app = await start(t);
  app.press("CmdOrCtrl+L");
  const typing = app.screen();
  assert.equal(typing.screen, "start");
  const still = () => assert.equal(app.screen(), typing);
  app.arrives(`${BOX}/`);
  still();
  app.moves(`${BOX}/#/thread/9`);
  still();
  app.fails();
  still();
  app.press("F5");
  app.press("CmdOrCtrl+L");
  still();
  assert.equal(app.page.reloads, 0);
  await app.act("look", OTHER);
  t.mock.timers.tick(60_000);
  assert.equal(app.screen().screen, "ask");
  await app.act("change");
  await app.act("back");
  assert.equal(app.page.loads.at(-1), `${BOX}/#/thread/9`);
  app.arrives(`${BOX}/#/thread/9`);
  assert.equal(app.screen(), null);
});

test("Back does not find the bot from before", async (t) => {
  const app = await start(t);
  app.arrives(`${BOX}/#/thread/9`);
  const { cleared } = app.page;
  app.press("CmdOrCtrl+L");
  await app.act("look", OTHER);
  await app.act("yes");
  assert.deepEqual(app.page.loads.slice(-2), ["about:blank", `${OTHER}/`]);
  // What the page of the other one still does is not an arrival.
  app.moves(`${BOX}/#/thread/10`);
  app.arrives(`${BOX}/#/thread/10`);
  assert.equal(app.screen().screen, "wait");
  app.arrives(`${OTHER}/`);
  assert.equal(app.screen(), null);
  assert.equal(app.page.cleared, cleared + 1);
});
