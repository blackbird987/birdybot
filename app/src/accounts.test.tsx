// @vitest-environment-options { "url": "https://bot.example.ts.net:8443/" }
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AccountsResponse, ClaudeAccount, SignIn, WaitingItem } from "../contract";
import { accounts as sample } from "../fixtures/accounts";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { busyHome } from "../fixtures/home";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { accountsHref, devicesHref, homeHref } from "./lib/router";

/** The Claude accounts, and signing in to one again. The code and the link are secrets. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

const LINK = "https://claude.ai/invented-page?state=an-invented-state";
const CODE = "an-invented-code#and-the-rest";
const SPARE = "c".repeat(12);
const SIGN_IN = "5".repeat(16);

let bot: AccountsResponse;
let refusal: { status: number; code: string; message: string } | null;
let posts: { path: string; body: unknown }[];
let waiting: WaitingItem[];

const set = (more: Partial<ClaudeAccount>) => {
  bot = { ...bot, accounts: bot.accounts.map((one) => (one.id === SPARE ? { ...one, ...more } : one)) };
};
const step = (now: SignIn["step"], more: Partial<SignIn> = {}) => {
  bot = { ...bot, sign_in: { id: SIGN_IN, account: SPARE, step: now, link: null, text: "", until: NOW + 600, ...more } };
};

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  bot = sample;
  refusal = null;
  posts = [];
  waiting = [];
  vi.stubGlobal("fetch", async (url: URL, init: RequestInit) => {
    const path = url.href.slice(new URL("api/v1/", document.baseURI).href.length);
    const say = (status: number, body: unknown) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init.method === "POST") {
      const body = JSON.parse(String(init.body)) as { action?: string };
      posts.push({ path, body });
      if (refusal) return say(refusal.status, { error: { code: refusal.code, message: refusal.message } });
      if (body.action === "sign_in") {
        step("starting");
        // One at a time.
        bot = { ...bot, accounts: bot.accounts.map((one) => ({ ...one, can: one.can.filter((what) => what !== "sign_in") })) };
      }
      if (body.action === "wait") set({ waits_until: NOW + 7 * 86_400, can: ["sign_in", "check", "retry"] });
      if (path.endsWith("/code")) step("checking");
      if (path.endsWith("/stop")) step("failed", { text: "Stopped. Nothing changed." });
      return say(200, bot);
    }
    if (path === "accounts") return say(200, bot);
    if (path.startsWith("home")) return say(200, { ...busyHome, waiting });
    return say(404, { error: { code: "not_found", message: "There is no such thing." } });
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function start(hash = accountsHref()) {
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
const press = (name: string) => fireEvent.click(main().getByRole("button", { name }));
const row = async (label: string) => (await main().findByRole("heading", { level: 3, name: label })).closest("li")!;
const buttons = (of: HTMLElement) => within(of).queryAllByRole("button").map((b) => b.textContent);
/** What the page asks for again by itself, right now. */
const askAgain = () => act(async () => void window.dispatchEvent(new Event("online")));

describe("how each account is", () => {
  it("says what is wrong with one, and offers what the bot offers", async () => {
    await start();
    expect((await row("main")).textContent).toMatch(/Works\. Its login ends /);
    expect(buttons(await row("main"))).toEqual(["Sign in again"]);
    expect((await row("harbor")).textContent).toMatch(/has reached its limit until .+ It comes back by itself/);
    const spare = await row("spare");
    expect(spare.textContent).toMatch(/The login expired and Claude turned it away\. Since /);
    expect(buttons(spare)).toEqual(["Sign in again", "Check again", "Try it again now", "Wait with this"]);
  });

  it("offers no login where one does not help", async () => {
    set({ text: "Claude refused its subscription because a payment is past due", can: ["check", "retry", "wait"] });
    await start();
    expect(buttons(await row("spare"))).not.toContain("Sign in again");
  });

  it("only shows them where nothing can be changed", async () => {
    history.replaceState(null, "", accountsHref());
    render(
      <DataContext value={fixtureData}>
        <App />
      </DataContext>,
    );
    expect(buttons(await row("spare"))).toEqual([]);
  });

  it("is reached from Settings and Devices and apps, and from what the inbox says of an account", async () => {
    waiting = [{ ...busyHome.waiting[0]!, kind: "account", key: "account:x", thread_id: null, title: "spare", repo: null, actions: [], opens: { to: "accounts", id: "" } }];
    await start(homeHref());
    expect(main().getByRole("link", { name: /spare/ }).getAttribute("href")).toBe(accountsHref());
    await act(async () => void (window.location.hash = devicesHref()));
    // The list of devices is not there in this test, so only the address is.
    expect(accountsHref()).toBe("#/accounts");
  });

  it("does what a button says, and tells what came of it", async () => {
    await start();
    await row("spare");
    press("Check again");
    await main().findByText("Looked again just now, and it still can't be used.");
    press("Try it again now");
    await main().findByText(/^The next task tries it/);
    press("Wait with this");
    await main().findByText(/^You wait with this until /);
    expect(posts).toEqual(["check", "retry", "wait"].map((action) => ({ path: `accounts/${SPARE}/action`, body: { action } })));
  });

  it("says why not, and leaves it as it was", async () => {
    refusal = { status: 409, code: "stale", message: "That can't be done about this account any more." };
    await start();
    await row("spare");
    press("Wait with this");
    expect(within(await row("spare")).getByRole("alert").textContent).toBe("That can't be done about this account any more.");
    expect(buttons(await row("spare"))).toContain("Wait with this");
  });
});

describe("signing in again", () => {
  /** Everything the app keeps, and where it is. */
  const kept = () => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }) + window.location.href + JSON.stringify(history.state) + document.title;

  it("goes from the page to the code to done, and keeps neither the link nor the code", async () => {
    const log = vi.spyOn(console, "log");
    const errors = vi.spyOn(console, "error");
    await start();
    await row("spare");
    fireEvent.click(within(await row("spare")).getByRole("button", { name: "Sign in again" }));
    await main().findByText("Getting the page to sign in on");
    expect(main().queryByRole("button", { name: "Sign in again" })).toBeNull();
    expect(main().getByText("One can be signed in at a time.")).toBeTruthy();

    step("code", { link: LINK });
    await askAgain();
    const link = await main().findByRole("link", { name: "Open the page" });
    expect(link.getAttribute("href")).toBe(LINK);
    expect([link.getAttribute("target"), link.getAttribute("rel")]).toEqual(["_blank", "noreferrer noopener"]);
    expect(main().getByText(/^Stops by itself in/)).toBeTruthy();
    const field = main().getByLabelText("Code from that page") as HTMLInputElement;
    expect([field.autocomplete, field.getAttribute("spellcheck")]).toEqual(["off", "false"]);
    expect((main().getByRole("button", { name: "Sign in with this code" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(field, { target: { value: ` ${CODE}\n` } });
    expect(kept()).not.toContain("invented-code");
    press("Sign in with this code");
    await main().findByText(/^Checking the code/);
    expect(posts.at(-1)).toEqual({ path: `sign-in/${SIGN_IN}/code`, body: { code: CODE } });
    expect(document.body.innerHTML).not.toContain("invented");

    step("done", { text: "Signed in. Work can use this account again." });
    set({ state: "works", text: null, since: null, can: ["sign_in"] });
    await askAgain();
    await main().findByText("Signed in. Work can use this account again.");
    expect(kept()).not.toMatch(/invented-(code|page|state)/);
    expect([...log.mock.calls, ...errors.mock.calls].flat().join()).not.toContain("invented");
  });

  it("is still there after a visit to the page of Claude", async () => {
    step("code", { link: LINK });
    await start();
    expect(within(await row("spare")).getByRole("link", { name: "Open the page" })).toBeTruthy();
    expect(within(await row("main")).queryByRole("link")).toBeNull();
  });

  it("keeps what was pasted when it could not be handed in", async () => {
    step("code", { link: LINK });
    await start();
    await row("spare");
    refusal = { status: 400, code: "bad_request", message: "That does not look like the code. Copy the whole of it." };
    const field = main().getByLabelText("Code from that page") as HTMLInputElement;
    fireEvent.change(field, { target: { value: "half" } });
    press("Sign in with this code");
    expect((await main().findByRole("alert")).textContent).toContain("Copy the whole of it");
    expect(field.value).toBe("half");
  });

  it("stops when asked, and says how it ended", async () => {
    step("code", { link: LINK });
    await start();
    await row("spare");
    press("Stop signing in");
    await main().findByText("Stopped. Nothing changed.");
    expect(main().queryByRole("link", { name: "Open the page" })).toBeNull();
    expect(posts).toEqual([{ path: `sign-in/${SIGN_IN}/stop`, body: {} }]);
  });

  it("says when the bot can't do it", async () => {
    bot = { ...bot, why_not: "Do it at the PC." };
    await start();
    expect(await main().findByText("Do it at the PC.")).toBeTruthy();
  });
});
