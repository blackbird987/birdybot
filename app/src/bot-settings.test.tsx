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
/** What was asked of the bot, and what it does with it: no answer without anything here. */
let posted: { path: string; body: Record<string, unknown> }[];
let answers: Record<string, (body: Record<string, unknown>) => [number, unknown]>;

const no = (status: number, code: string, message: string): [number, unknown] => [status, { error: { code, message } }];

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  bot = sample;
  posted = [];
  answers = {};
  vi.stubGlobal("fetch", async (url: URL, init?: RequestInit) => {
    const path = url.href.slice(new URL("api/v1/", document.baseURI).href.length);
    const say = (status: number, body: unknown) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      posted.push({ path, body });
      const answer = answers[path];
      if (!answer) throw new TypeError("Failed to fetch");
      return say(...answer(body));
    }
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

describe("the bot itself", () => {
  const text = () => screen.getByRole("main").textContent!;
  const dialog = () => within(screen.getByRole("dialog"));
  const push = (button: HTMLElement) => act(async () => void fireEvent.click(button));
  const waits = (state: "put_off" | "holding" | "going"): BotSettings => ({
    ...sample,
    bot: { ...sample.bot, restart: { state, since: NOW - 60, until: NOW + 3540 } },
  });
  const ask = async () => {
    await push(main().getByRole("button", { name: "Restart when idle" }));
    await push(dialog().getByRole("button", { name: "Restart when idle" }));
  };

  it("says what runs and what a restart brings", async () => {
    await start();
    expect(text()).toContain("Version 1.4.0");
    expect(text()).toContain("Version 1.5.0 is merged, and runs after a restart.");
    expect(text()).toContain("The berth list loads twice as fast");
  });

  it("says before the tap what it waits for and how long, in the bot's own numbers", async () => {
    bot = { ...sample, bot: { ...sample.bot, longest_min: 45, background_min: 180 } };
    await start();
    await push(main().getByRole("button", { name: "Restart when idle" }));
    const said = screen.getByRole("dialog").textContent!;
    expect(said).toContain("A schedule in orchard");
    expect(said).toContain("at most about 45 min");
    expect(said).toContain("up to 3 h");
    expect(said).toContain("can't be called off");
    expect(posted).toEqual([]);
  });

  it("asks once, and then says that it waits, with no second button", async () => {
    answers["settings/restart"] = () => [200, (bot = waits("put_off"))];
    await start();
    await ask();
    expect(posted).toEqual([{ path: "settings/restart", body: { id: expect.stringMatching(/^[\w-]{8,}$/) } }]);
    expect(main().getAllByRole("status").at(-1)!.textContent).toMatch(/^A restart was asked for at .+ It waits for a quiet moment/);
    expect(main().queryByRole("button", { name: "Restart when idle" })).toBeNull();
    expect(text()).not.toContain("Restarting");
  });

  it("is the same tap once more when no answer came", async () => {
    await start();
    await ask();
    expect(dialog().getByRole("alert").textContent).toBeTruthy();
    answers["settings/restart"] = () => [200, (bot = waits("holding"))];
    await push(dialog().getByRole("button", { name: "Restart when idle" }));
    expect(posted).toHaveLength(2);
    expect(posted[1]!.body).toEqual(posted[0]!.body);
  });

  it("says why it did not work", async () => {
    answers["settings/restart"] = () => no(503, "unavailable", "The bot could not write it down.");
    await start();
    await ask();
    expect(dialog().getByRole("alert").textContent).toContain("could not write it down");
  });

  it("expects no answer for a while once it goes, and not before", async () => {
    bot = waits("going");
    await start();
    expect(main().getAllByRole("status").at(-1)!.textContent).toMatch(/^Restarting\./);
  });
});

describe("quiet hours", () => {
  const set = (more: Partial<BotSettings["quiet"]>) => (bot = { ...bot, quiet: { ...sample.quiet, ...more } });
  const text = () => screen.getByRole("main").textContent!;
  const turn = () => main().getByRole("switch", { name: "Quiet hours" });

  it("goes off and on at the tap, and says what it does", async () => {
    answers["settings/quiet"] = ({ to }) => [200, set({ on: to === "on" })];
    await start();
    expect(turn().getAttribute("aria-checked")).toBe("true");
    expect(text()).toContain("No pings then. Sessions decide for themselves what can be undone");
    await act(async () => void fireEvent.click(turn()));
    expect(posted).toEqual([{ path: "settings/quiet", body: { to: "off" } }]);
    expect(turn().getAttribute("aria-checked")).toBe("false");
    expect(main().queryByLabelText("From")).toBeNull();
    expect(text()).toContain("You get pings at any hour");
    await act(async () => void fireEvent.click(turn()));
    expect(main().getByLabelText<HTMLInputElement>("From").value).toBe("23:00");
  });

  it("goes back and says so when it did not work", async () => {
    answers["settings/quiet"] = () => no(503, "stopping", "The bot is starting again.");
    await start();
    await act(async () => void fireEvent.click(turn()));
    expect(turn().getAttribute("aria-checked")).toBe("true");
    expect(main().getByRole("alert").textContent).toMatch(/again/);
  });

  it("takes other times without a button, once both are there", async () => {
    answers["settings/quiet"] = ({ start, end }) => [200, set({ times: { start: String(start), end: String(end) }, usual: sample.quiet.times })];
    await start();
    const from = main().getByLabelText<HTMLInputElement>("From");
    fireEvent.change(from, { target: { value: "" } });
    fireEvent.change(from, { target: { value: "07:30" } });
    await act(async () => void fireEvent.blur(from));
    expect(posted).toEqual([]);
    expect(main().getByText("Pick two different times.")).toBeTruthy();
    fireEvent.change(from, { target: { value: "22:15" } });
    await act(async () => void fireEvent.blur(from));
    expect(posted).toEqual([{ path: "settings/quiet", body: { start: "22:15", end: "07:30" } }]);
    expect(from.value).toBe("22:15");
    await act(async () => void fireEvent.click(main().getByRole("button", { name: "Back to 23:00 to 07:30" })));
    expect(posted.at(-1)!.body).toEqual({ to: "usual" });
  });

  it("sends a time by itself when nobody leaves the field", async () => {
    answers["settings/quiet"] = ({ start, end }) => [200, set({ times: { start: String(start), end: String(end) } })];
    await start();
    fireEvent.change(main().getByLabelText("Until"), { target: { value: "06:45" } });
    expect(posted).toEqual([]);
    await waitFor(() => expect(posted).toHaveLength(1), { timeout: 3000 });
    expect(posted[0]!.body).toEqual({ start: "23:00", end: "06:45" });
  });

  it("says whose clock it is when the phone has another", async () => {
    set({ zone: "America/New_York" });
    await start();
    expect(text()).toMatch(/These are times in New York, where it is \d\d:\d\d now\./);
  });

  it("tells when they hold, and when the owner being there keeps them off", async () => {
    set({ until: NOW + 3600, zone: Intl.DateTimeFormat().resolvedOptions().timeZone });
    await start();
    expect(text()).toMatch(/They hold now, until \d\d:\d\d\./);
    expect(text()).not.toContain("These are times");
  });
});

describe("the brake", () => {
  const set = (more: Partial<NonNullable<BotSettings["brake"]>>) => (bot = { ...bot, brake: { ...sample.brake!, ...more } });
  const text = () => screen.getByRole("main").textContent!;

  it("takes another part of the week at the tap", async () => {
    answers["settings/brake"] = ({ kept }) => [200, set({ kept: Number(kept) })];
    await start();
    expect(text()).toContain("From 90% of the week, what starts by itself waits.");
    expect(main().getByRole("button", { name: "10%" }).getAttribute("aria-pressed")).toBe("true");
    await act(async () => void fireEvent.click(main().getByRole("button", { name: "20%" })));
    expect(posted).toEqual([{ path: "settings/brake", body: { kept: 20 } }]);
    expect(main().getByRole("button", { name: "20%" }).getAttribute("aria-pressed")).toBe("true");
    expect(text()).toContain("From 80% of the week");
  });

  it("goes off, says until when, and says it when that is a guess", async () => {
    answers["settings/brake"] = ({ to }) => [200, set(to === "off" ? { standing: "off", off_until: NOW + 7 * 86400, off_guess: true } : {})];
    await start();
    await act(async () => void fireEvent.click(main().getByRole("button", { name: "Off until the week starts again" })));
    expect(text()).toMatch(/Off until .+\. What starts by itself may use the whole week\./);
    expect(text()).toContain("was not known, so that is seven days");
    await act(async () => void fireEvent.click(main().getByRole("button", { name: "Keep 10% again" })));
    expect(posted.map(({ body }) => body)).toEqual([{ to: "off" }, { to: "on" }]);
  });

  it("says what it holds", async () => {
    set({ standing: "holding", waits: ["2 schedules", "a task in harbor"] });
    await start();
    expect(text()).toContain("It holds now: 2 schedules and a task in harbor.");
  });

  it("is not there on a bot without one", async () => {
    bot = { ...bot, brake: null };
    await start();
    expect(text()).not.toContain("Kept for you each week");
  });
});
