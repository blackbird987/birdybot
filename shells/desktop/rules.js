"use strict";

/**
 * What this app takes for an address, where a link goes, and what the page may
 * use. No Electron in here, so `node --test` runs it. `Address.java` and
 * `Links.java` say the same for Android, and `shells/address-cases.json` holds
 * both to it.
 */

const ADDRESS = /^(?:(https?):\/\/)?([a-z0-9.-]+)(?::([0-9]{1,5}))?\/?(?:#(\S*))?$/i;
const TAILNET = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net$/;
const LOCAL = new Set(["localhost", "127.0.0.1"]);
const OUTSIDE = new Set(["http:", "https:", "discord:"]);

/** A code as it was meant, or null when it is none. */
function readCode(text) {
  const code = text.replace(/[\s-]/g, "");
  return /^[A-Za-z0-9]{6,12}$/.test(code) ? code.toUpperCase() : null;
}

/**
 * An address or a whole pairing link that somebody typed or pasted:
 * `{ address, code }`, or `{ refused }` with "http" for a right one without
 * https and "other" for anything else.
 */
function readAddress(text, local = false) {
  const found = ADDRESS.exec(text.trim());
  if (!found) return { refused: "other" };
  const [, scheme = "https", name, digits, place = ""] = found;
  const secure = scheme.toLowerCase() === "https";
  const host = name.toLowerCase();
  const port = digits === undefined ? null : Number(digits);
  if (port !== null && (port < 1 || port > 65535)) return { refused: "other" };
  if (!secure && !(local && LOCAL.has(host))) return { refused: TAILNET.test(host) ? "http" : "other" };
  if (secure && !TAILNET.test(host)) return { refused: "other" };
  const usual = secure ? 443 : 80;
  const address = `${secure ? "https" : "http"}://${host}${port === null || port === usual ? "" : `:${port}`}`;
  return { address, code: readCode(/^\/pair\/([^/?]*)$/.exec(place)?.[1] ?? "") };
}

function parse(url) {
  try {
    return new URL(url);
  } catch {
    return null;
  }
}

/** Compared as a whole: scheme, name and port. A prefix would let a lookalike in. */
function isOwn(own, url) {
  const parsed = parse(url);
  return own !== null && parsed !== null && OUTSIDE.has(parsed.protocol) && parsed.origin === own
    && !parsed.username && !parsed.password;
}

/** "inside" stays in the window, "outside" goes to the browser or Discord, "nowhere" is dropped. */
function whereTo(own, url) {
  if (isOwn(own, url)) return "inside";
  const parsed = parse(url);
  return parsed && OUTSIDE.has(parsed.protocol) && parsed.host !== "" ? "outside" : "nowhere";
}

/**
 * The microphone and copying, for the own page alone. `media` lists what it
 * wants to record: a camera that is asked for along with it refuses both.
 */
function mayUse(own, permission, origin, media = []) {
  if (!isOwn(own, origin)) return false;
  if (permission === "media") return media.length > 0 && media.every((kind) => kind === "audio");
  return permission === "clipboard-sanitized-write";
}

/** Like the browser's own, without the names Electron adds. The page looks for the last part. */
function userAgent(chrome, version) {
  return `Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${chrome.split(".")[0]}.0.0.0 Safari/537.36 OwnApp/${version}`;
}

module.exports = { isOwn, mayUse, readAddress, readCode, userAgent, whereTo };
