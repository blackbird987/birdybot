import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fixtureData } from "../fixtures/client";
import { BOOKLET } from "../fixtures/families";
import { BUSY_REPO, busyHome, MAIN_THREAD, threads } from "../fixtures/home";
import { WATCH_REPO } from "../fixtures/live";
import { App } from "./app";
import { type AppData, DataContext } from "./lib/data";
import { LoginContext, createDevice } from "./lib/login";
import { createClient } from "./lib/client";
import { accountsHref, askHref, devicesHref, homeHref, liveHref, newHref, repoHref, settingsHref, threadHref } from "./lib/router";
import { groupSessions, noticesText } from "./lib/sessions";
import { computer, media, phone } from "./test-media";

/** The list of sessions next to the page, on a computer. */

const scrollTo = vi.fn();
window.scrollTo = scrollTo as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

beforeEach(() => {
  history.replaceState(null, "", "#/");
  localStorage.clear();
  computer();
});

const loaded = () => waitFor(() => expect(screen.queryByText("Loading")).toBeNull());

async function open(hash: string, data: AppData = fixtureData) {
  history.replaceState(null, "", hash);
  render(
    <DataContext value={data}>
      <App />
    </DataContext>,
  );
  await loaded();
}

const list = () => screen.getByRole("navigation", { name: "Sessions" });
const inList = () => within(list());
const page = () => within(screen.getByRole("main"));
const heading = () => screen.getByRole("heading", { level: 1 });
const titled = (name: string) => screen.findByRole("heading", { level: 1, name });
const current = () => inList().getAllByRole("link").filter((link) => link.getAttribute("aria-current") === "page");
/** Taps the first row, and gives back where that leads. */
async function pickFirst(): Promise<string> {
  const row = within(inList().getByRole("region", { name: "Inbox" })).getAllByRole("link")[0]!;
  const href = row.getAttribute("href")!;
  const { thread } = (await fixtureData.thread(/\d+/.exec(href)![0], { limit: 1 })) ?? {};
  row.focus();
  fireEvent.click(row);
  await titled(thread!.title);
  await loaded();
  return href;
}
const goTo = (hash: string) => act(async () => void (window.location.hash = hash));

const groups = groupSessions(busyHome);
const title = threads.find((t) => t.thread.id === MAIN_THREAD)!.thread.title;

describe("the list next to the page", () => {
  it.each([homeHref(), repoHref(BUSY_REPO), threadHref(MAIN_THREAD), liveHref(WATCH_REPO), devicesHref(), accountsHref(), settingsHref(), newHref(BUSY_REPO), "#/nope"])(
    "is there on %s, with the way home and a new session", async (hash) => {
      await open(hash);
      expect(inList().getByRole("link", { name: /^Home/ }).getAttribute("href")).toBe(homeHref());
      expect(inList().getByRole("button", { name: "New session" })).toBeTruthy();
      expect(inList().getByRole("region", { name: "Inbox" })).toBeTruthy();
      expect(screen.getAllByRole("main")).toHaveLength(1);
      expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    },
  );

  it("has what is not a session on home, and says so on the way there", async () => {
    await open(homeHref());
    expect(inList().getByRole("link", { name: /^Home/ }).textContent).toContain(noticesText([...groups.bot, ...groups.notices]));
    expect(groups.bot.length).toBeGreaterThan(0);
    for (const notice of [...groups.bot, ...groups.notices]) {
      expect(page().getAllByText(notice.title).length).toBeGreaterThan(0);
      expect(inList().queryByText(notice.title)).toBeNull();
    }
    // Home has the rest, and not the same list once more.
    expect(page().queryByRole("region", { name: "Inbox" })).toBeNull();
    for (const name of ["Projects", "Usage"]) expect(page().getByRole("heading", { name })).toBeTruthy();
    expect(page().getByRole("link", { name: "Settings" })).toBeTruthy();
  });

  it("asks for home once, for both", async () => {
    const home = vi.fn(fixtureData.home);
    await open(homeHref(), { ...fixtureData, home });
    expect(home).toHaveBeenCalledTimes(1);
  });

  it("marks where you are", async () => {
    await open(homeHref());
    expect(current().map((a) => a.getAttribute("href"))).toEqual([homeHref()]);
    const picked = await pickFirst();
    expect(current().map((a) => a.getAttribute("href"))).toEqual([picked]);
  });

  it("stays as it is while the page changes", async () => {
    await open(homeHref());
    const before = list();
    const fold = inList().getByRole("button", { name: /^\d+ working/ });
    fireEvent.click(fold);
    before.scrollTop = 240;
    fireEvent.scroll(before);
    await goTo(threadHref(MAIN_THREAD));
    await titled(title);
    await goTo(repoHref(BUSY_REPO));
    await titled(BUSY_REPO);
    expect(list()).toBe(before);
    expect(before.scrollTop).toBe(240);
    expect(inList().getByRole("button", { name: /^\d+ working/ }).getAttribute("aria-expanded")).toBe("true");
  });

  it("is there when the window gets wider, and what was open stays", async () => {
    phone();
    await open(repoHref(BOOKLET.repo));
    const fold = () => page().getByRole("button", { name: /24 done|\d+ running/ });
    fireEvent.click(fold());
    expect(screen.queryByRole("navigation", { name: "Sessions" })).toBeNull();
    act(computer);
    await waitFor(() => expect(list()).toBeTruthy());
    expect(fold().getAttribute("aria-expanded")).toBe("true");
    act(() => media(() => false));
    expect(screen.queryByRole("navigation", { name: "Sessions" })).toBeNull();
    expect(fold().getAttribute("aria-expanded")).toBe("true");
  });

  it("is not there while this device is not let in", async () => {
    const { data, login } = createClient(createDevice());
    render(
      <LoginContext value={login}>
        <DataContext value={data}>
          <App />
        </DataContext>
      </LoginContext>,
    );
    await act(async () => {});
    expect(heading()).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Sessions" })).toBeNull();
  });
});

describe("next to the list", () => {
  it("there is no Back, but where a page is one deeper", async () => {
    await open(threadHref(MAIN_THREAD));
    const back = () => screen.queryByRole("link", { name: /^Back/ }) ?? screen.queryByRole("button", { name: /^Back/ });
    expect(back()).toBeNull();
    await goTo(repoHref(BUSY_REPO));
    await titled(BUSY_REPO);
    expect(back()).toBeNull();
    await goTo(devicesHref());
    await titled("Devices and apps");
    expect(back()).toBeNull();
    await goTo(askHref(BUSY_REPO));
    await waitFor(() => expect(back()).not.toBeNull());
  });

  it("the keyboard goes to the heading of the page that was picked", async () => {
    await open(homeHref());
    await pickFirst();
    await waitFor(() => expect(document.activeElement).toBe(heading()));
  });

  it("the first thing for the keyboard is a way past it", async () => {
    await open(threadHref(MAIN_THREAD));
    const skip = screen.getAllByRole("link")[0]!;
    expect(skip.textContent).toBe("Skip to the page");
    fireEvent.click(skip);
    expect(document.activeElement).toBe(heading());
    expect(window.location.hash).toBe(threadHref(MAIN_THREAD));
  });
});
