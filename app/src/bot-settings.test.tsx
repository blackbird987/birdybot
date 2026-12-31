// @vitest-environment-options { "url": "https://bot.example.ts.net:8443/" }
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { BotSettings, Usage } from "../contract";
import { botSettings as sample } from "../fixtures/bot-settings";
import { NOW } from "../fixtures/build";
import { busyHome } from "../fixtures/home";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { accountsHref, devicesHref, homeHref, settingsHref } from "./lib/router";

/** The page with what is set for the whole bot, against a scripted server. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

let bot: BotSettings;

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  bot = sample;
  vi.stubGlobal("fetch", async (url: URL) => {
    const path = url.href.slice(new URL("api/v1/", document.baseURI).href.length);
    const say = (status: number, body: unknown) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (path === "settings") return say(200, bot);
    if (path.startsWith("home")) return say(200, busyHome);
    return say(404, { error: { code: "not_found", message: "There is no such thing." } });
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function start(hash = settingsHref()) {
  history.replaceState(null, "", hash);
  const { data, login } = createClient(createDevice());
  render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
}
const main = () => within(screen.getByRole("main"));

describe("the page", () => {
  it("is one tap from home, twice, and leads on to the devices and the accounts", async () => {
    await start(homeHref());
    expect(main().getByRole("link", { name: /^Week \d+% used/ }).getAttribute("href")).toBe(settingsHref());
    await act(async () => void fireEvent.click(main().getByRole("link", { name: "Settings" })));
    await screen.findByRole("heading", { level: 1, name: "Settings" });
    expect((await main().findByRole("link", { name: /^Devices and apps/ })).getAttribute("href")).toBe(devicesHref());
    expect(main().getByRole("link", { name: /^Claude accounts/ }).getAttribute("href")).toBe(accountsHref());
  });
});

describe("usage", () => {
  const one = (more: Partial<Usage>) => (bot = { ...bot, usage: [{ ...sample.usage[0]!, ...more }] });
  const text = () => screen.getByRole("main").textContent!;

  it("says in words where the week is going, and marks how far it is", async () => {
    one({ week_gone: 62.9, forecast: "At this pace the week is full on Wednesday." });
    await start();
    expect(text()).toContain("At this pace the week is full on Wednesday. The mark is how far the week is: 63%.");
    expect(main().getByRole("meter", { name: "Week" }).getAttribute("aria-valuenow")).toBe("78");
    expect(text()).not.toContain("measured");
  });

  it("says nothing of what is not known", async () => {
    one({ week_gone: null, forecast: null });
    await start();
    expect(text()).not.toMatch(/pace|The mark/);
  });

  it("says of when the figures are once they are not of now", async () => {
    one({ fetched_at: NOW - 2 * 3600 });
    await start();
    expect(text()).toContain("measured 2 h ago");
  });

  it("offers signing in where that is what is wrong", async () => {
    one({ state: "signed_out", week_gone: null, forecast: null });
    await start();
    expect(main().getByRole("link", { name: "Sign in again" }).getAttribute("href")).toBe(accountsHref());
  });

  it("tells when the brake is near", async () => {
    bot = { ...bot, usage_note: "From 90% nothing starts by itself any more." };
    await start();
    expect(text()).toContain("From 90% nothing starts by itself any more.");
  });
});
