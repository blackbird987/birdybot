"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { mayUse, readAddress, readCode, userAgent, whereTo } = require("../rules.js");

// Next to desktop/ in the repo. A copy elsewhere says where it is.
const cases = JSON.parse(readFileSync(process.env.ADDRESS_CASES || path.join(__dirname, "../../address-cases.json"), "utf8"));

test("addresses", () => {
  assert.ok(cases.addresses.length > 50);
  for (const { text, local = false, address, code = null, refused } of cases.addresses) {
    const expected = refused ? { refused } : { address, code };
    assert.deepEqual(readAddress(text, local), expected, `${JSON.stringify(text)}${local ? " (local)" : ""}`);
    // What comes out is an origin, the way the browser would write it.
    if (address) assert.equal(new URL(address).origin, address);
    // And the test switch lets nothing else in than what is local.
    if (!local && !refused) assert.deepEqual(readAddress(text, true), expected);
  }
});

test("codes", () => {
  for (const { text, code } of cases.codes) assert.equal(readCode(text), code, JSON.stringify(text));
});

test("where a link goes", () => {
  for (const { own, url, goes } of cases.links) assert.equal(whereTo(own, url), goes, url);
  assert.equal(whereTo(null, "https://box.example.ts.net/"), "outside");
  assert.equal(whereTo(null, "null"), "nowhere");
});

test("only the own page may record sound and copy", () => {
  const own = "https://box.example.ts.net:8443";
  assert.ok(mayUse(own, "media", `${own}/`, ["audio"]));
  assert.ok(mayUse(own, "clipboard-sanitized-write", own));
  for (const media of [[], ["video"], ["audio", "video"], ["unknown"], undefined]) assert.equal(mayUse(own, "media", own, media), false);
  for (const other of ["https://box.example.ts.net", "http://box.example.ts.net:8443", "https://evil.example", "", "null", undefined]) {
    assert.equal(mayUse(own, "media", other, ["audio"]), false, String(other));
    assert.equal(mayUse(own, "clipboard-sanitized-write", other), false, String(other));
  }
  assert.equal(mayUse(null, "media", "null", ["audio"]), false);
  for (const more of ["display-capture", "geolocation", "notifications", "clipboard-read", "openExternal", "fileSystem", "hid", "unknown"]) {
    assert.equal(mayUse(own, more, own, ["audio"]), false, more);
  }
});

test("the user agent is the one the page knows this app by", () => {
  const agent = userAgent("150.0.7871.12", "1.2.3");
  assert.match(agent, / Chrome\/150\.0\.0\.0 Safari\/537\.36 OwnApp\/1\.2\.3$/);
  assert.doesNotMatch(agent, /Electron/);
});
