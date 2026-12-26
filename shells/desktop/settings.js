"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { readAddress } = require("./rules.js");

/**
 * The few things this app remembers by itself, in one JSON file:
 *
 * - `address`: where the bot is. Only written after the owner said yes to it.
 * - `offered`: an address the installer found. It fills in the form, no more.
 * - `window`: size and place.
 *
 * What is in the file is checked again on every start, and a file that can't
 * be read is an empty one: the app then asks again.
 */
class Settings {
  constructor(folder, local) {
    this.file = path.join(folder, "settings.json");
    this.local = local;
    let read = null;
    try {
      read = JSON.parse(fs.readFileSync(this.file, "utf8"));
    } catch {
      // None yet, or not readable.
    }
    this.data = read !== null && typeof read === "object" && !Array.isArray(read) ? read : {};
  }

  #address(name) {
    const text = this.data[name];
    return typeof text === "string" ? (readAddress(text, this.local).address ?? null) : null;
  }

  get address() {
    return this.#address("address");
  }

  get offered() {
    return this.#address("offered");
  }

  /** `{ width, height, x, y, maximized }`, only with numbers that make sense. */
  get window() {
    const { width, height, x, y, maximized } = Object(this.data.window);
    const whole = (value) => (Number.isInteger(value) && Math.abs(value) < 100_000 ? value : undefined);
    return {
      width: Math.max(whole(width) ?? 1280, 360),
      height: Math.max(whole(height) ?? 860, 480),
      ...(whole(x) !== undefined && whole(y) !== undefined ? { x, y } : {}),
      maximized: maximized === true,
    };
  }

  /** Never half a file: a new one takes the place of the old one. */
  save(changes) {
    this.data = { ...this.data, ...changes };
    const fresh = `${this.file}.new`;
    try {
      fs.mkdirSync(path.dirname(this.file), { recursive: true, mode: 0o700 });
      fs.writeFileSync(fresh, `${JSON.stringify(this.data, null, 2)}\n`, { mode: 0o600 });
      fs.renameSync(fresh, this.file);
    } catch (error) {
      // A full disk costs the memory of it, not the use of the app.
      console.error(`settings not saved: ${error.message}`);
    }
  }
}

module.exports = { Settings };
