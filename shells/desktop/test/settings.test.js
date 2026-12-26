"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { Settings } = require("../settings.js");

const ADDRESS = "https://box.example.ts.net:8443";

function folder(t, content) {
  const made = fs.mkdtempSync(path.join(os.tmpdir(), "own-app-settings-"));
  t.after(() => fs.rmSync(made, { recursive: true, force: true }));
  if (content !== undefined) fs.writeFileSync(path.join(made, "settings.json"), content);
  return made;
}

test("what is saved is there again, for this user alone", (t) => {
  const made = path.join(folder(t), "new");
  const settings = new Settings(made, false);
  assert.equal(settings.address, null);
  settings.save({ address: ADDRESS });
  settings.save({ window: { width: 900, height: 700, x: 10, y: 20, maximized: true } });
  const again = new Settings(made, false);
  assert.equal(again.address, ADDRESS);
  assert.deepEqual(again.window, { width: 900, height: 700, x: 10, y: 20, maximized: true });
  assert.equal(fs.statSync(again.file).mode & 0o777, 0o600);
  assert.deepEqual(fs.readdirSync(made), ["settings.json"]);
});

test("an address the installer found is offered and not used", (t) => {
  const settings = new Settings(folder(t, JSON.stringify({ offered: ADDRESS })), false);
  assert.equal(settings.address, null);
  assert.equal(settings.offered, ADDRESS);
});

test("an address in the file has to pass the same rule", (t) => {
  for (const address of ["https://evil.example", "http://127.0.0.1:8094", "file:///etc/passwd", 7, null, [ADDRESS], { a: 1 }]) {
    assert.equal(new Settings(folder(t, JSON.stringify({ address })), false).address, null, JSON.stringify(address));
  }
  assert.equal(new Settings(folder(t, '{"address":"http://127.0.0.1:8094"}'), true).address, "http://127.0.0.1:8094");
});

test("a broken file is an empty one", (t) => {
  for (const content of ["", "{", "null", "[]", '"text"', "7", '{"window":7}', '{"window":{"width":"wide","x":1e99,"maximized":1}}']) {
    const settings = new Settings(folder(t, content), false);
    assert.equal(settings.address, null, content);
    assert.deepEqual(settings.window, { width: 1280, height: 860, maximized: false }, content);
  }
});

test("a disk that can't be written to does not stop the app", (t) => {
  const made = folder(t);
  fs.writeFileSync(path.join(made, "file"), "");
  const said = t.mock.method(console, "error", () => {});
  const settings = new Settings(path.join(made, "file"), false);
  settings.save({ address: ADDRESS });
  assert.equal(settings.address, ADDRESS);
  assert.equal(said.mock.callCount(), 1);
});
