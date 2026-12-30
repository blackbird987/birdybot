import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { HomeResponse, RepoSummary } from "../contract";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { BLANK_REPO, busyHome } from "../fixtures/home";
import { App } from "./app";
import { type AppData, DataContext } from "./lib/data";
import { QUIET_AFTER } from "./lib/project";
import { homeHref, projectsHref, repoHref, threadHref } from "./lib/router";

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();
beforeEach(() => {
  history.replaceState(null, "", "#/");
  localStorage.clear();
});

const loaded = () => waitFor(() => expect(screen.queryByText("Loading")).toBeNull());

/** Home as it is when it is asked for, and every project that was opened. */
function bot(start: HomeResponse = busyHome) {
  const asked: string[] = [];
  let home = start;
  let fails = false;
  const data: AppData = {
    ...fixtureData,
    every: { page: 20, thread: 20 },
    home: () => Promise.resolve(home),
    latest: (name) => {
      asked.push(name);
      return fails ? Promise.reject(new Error("down")) : fixtureData.latest(name);
    },
  };
  return {
    asked, data,
    says: (next: HomeResponse) => void (home = next),
    breaks: (now: boolean) => void (fails = now),
  };
}

async function open(hash: string, data: AppData) {
  history.replaceState(null, "", hash);
  render(
    <DataContext value={data}>
      <App />
    </DataContext>,
  );
  await loaded();
}

const list = () => screen.getByRole("heading", { level: 2, name: "Projects" }).closest("section")!;
const heads = () => within(list()).getAllByRole("heading", { level: 3 }).map((h) => h.textContent!);
const names = () => {
  const known = new Set(busyHome.repos.map((repo) => repo.name));
  return heads().filter((name) => known.has(name));
};
const head = (name: string) => within(list()).getByRole("button", { name });
const press = async (name: string) => {
  fireEvent.click(head(name));
  await loaded();
};
/** What the bot says comes in again, as it does every few seconds. */
async function again() {
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await new Promise((done) => setTimeout(done, 30));
  });
}
const change = (name: string, some: Partial<RepoSummary>, home = busyHome): HomeResponse => ({
  ...home, repos: home.repos.map((repo) => (repo.name === name ? { ...repo, ...some } : repo)),
});

describe("the projects on Home", () => {
  it("are the other side of the same page, with an address of their own", async () => {
    await open(homeHref(), bot().data);
    expect(screen.queryByRole("heading", { name: "Projects" })).toBeNull();
    const tabs = screen.getByRole("navigation", { name: "Parts of home" });
    const [inbox, projects] = within(tabs).getAllByRole("link");
    expect(inbox!.getAttribute("aria-current")).toBe("page");
    expect(projects!.getAttribute("href")).toBe(projectsHref());
    // Usage and the devices are still on the first side.
    expect(screen.getByRole("heading", { name: "Usage" })).toBeTruthy();
    expect(screen.getByRole("link", { name: /^Devices and apps/ })).toBeTruthy();
    await act(async () => {
      fireEvent.click(projects!);
      await new Promise((done) => setTimeout(done, 30));
    });
    await screen.findByRole("heading", { level: 2, name: "Projects" });
    expect(screen.queryByRole("heading", { level: 2, name: "Usage" })).toBeNull();
  });

  it("asks for the sessions of one when it opens, and again only when Home says something else about it", async () => {
    const { asked, data, says } = bot();
    await open(projectsHref(), data);
    expect(asked).toEqual([]);
    await press("harbor");
    expect(asked).toEqual(["harbor"]);
    expect(within(list()).getByRole("link", { name: "All sessions in harbor" }).getAttribute("href")).toBe(repoHref("harbor"));
    says({ ...busyHome, generated_at: NOW + 20 });
    await again();
    says(change("kettle", { last_activity_at: NOW }));
    await again();
    expect(asked).toEqual(["harbor"]);
    says(change("harbor", { last_activity_at: NOW }));
    await again();
    await waitFor(() => expect(asked).toEqual(["harbor", "harbor"]));
  });

  it("shows exactly what the bot says is latest, without the pinned ones: those are above", async () => {
    await open(projectsHref(), bot().data);
    await press("harbor");
    fireEvent.click(within(list()).getByRole("button", { name: /^and \d+ more/ }));
    const { threads } = (await fixtureData.latest("harbor"))!;
    const body = head("harbor").closest("section, div.bg-card, [class*=bg-card]")!;
    const links = [...body.querySelectorAll("a[href^='#/thread/']")].map((a) => a.getAttribute("href"));
    const pinned = busyHome.pinned.filter((thread) => thread.repo === "harbor");
    expect(pinned.length).toBeGreaterThan(0);
    for (const thread of threads) expect(links, thread.title).toContain(threadHref(thread.id));
    for (const thread of pinned) expect(links).not.toContain(threadHref(thread.id));
    expect(body.textContent).toContain(`${pinned.length} pinned, above`);
    const above = screen.getByRole("heading", { level: 2, name: /^Pinned/ }).closest("section")!;
    for (const thread of busyHome.pinned) expect(within(above).getByRole("link", { name: thread.title })).toBeTruthy();
  });

  it("keeps what is open on this device", async () => {
    const { data } = bot();
    await open(projectsHref(), data);
    await press("harbor");
    await press("kettle");
    cleanup();
    await open(projectsHref(), data);
    for (const name of ["harbor", "kettle"]) expect(head(name).getAttribute("aria-expanded")).toBe("true");
    await press("kettle");
    cleanup();
    await open(projectsHref(), data);
    expect(head("harbor").getAttribute("aria-expanded")).toBe("true");
    expect(head("kettle").getAttribute("aria-expanded")).toBe("false");
  });

  it.each(["no json", "{}", '[1, "harbor", null]'])("lives with something else in its place: %s", async (value) => {
    localStorage.setItem("open-projects", value);
    await open(projectsHref(), bot().data);
    expect(names().length).toBeGreaterThan(3);
  });

  it("moves nothing while one is open, and puts what is new at the end", async () => {
    const { data, says } = bot();
    await open(projectsHref(), data);
    const before = names();
    expect(before.length).toBeGreaterThan(3);
    const last = before.at(-1)!;
    await press(before[1]!);
    const moved = change(last, { last_activity_at: NOW + 5 });
    says({ ...moved, repos: [{ ...busyHome.repos[0]!, name: "new-one", last_activity_at: NOW + 9 }, ...moved.repos] });
    await again();
    expect(names()).toEqual(before);
    expect(heads().at(-1)).toBe("new-one");
    // Closing it moves nothing either. The next answer does.
    await press(before[1]!);
    expect(names()).toEqual(before);
    says({ ...moved, generated_at: NOW + 40 , repos: moved.repos.map((repo) => ({ ...repo })) });
    await again();
    await waitFor(() => expect(names()[0]).toBe(last));
  });

  it("has the quiet and the hidden ones behind one line", async () => {
    const home = change("kettle", { waiting: 0, running: 0, last_activity_at: NOW - QUIET_AFTER - 60 }, {
      ...busyHome, resting: [], snoozed: [], waiting: busyHome.waiting.filter((item) => item.repo !== "kettle"),
    });
    await open(projectsHref(), bot(home).data);
    expect(names()).not.toContain("kettle");
    const line = within(list()).getByRole("button", { name: /^\d+ quiet, 1 hidden$/ });
    fireEvent.click(line);
    for (const name of ["kettle", BLANK_REPO, "orchard-cam"]) expect(names()).toContain(name);
    expect(head("orchard-cam").closest("div")!.parentElement!.textContent).toContain("Hidden, ");
  });

  it("says when the sessions could not be loaded, and tries again", async () => {
    const { data, breaks } = bot();
    breaks(true);
    await open(projectsHref(), data);
    await press("harbor");
    expect((await within(list()).findByRole("alert")).textContent).toContain("The newest could not be loaded.");
    breaks(false);
    fireEvent.click(within(list()).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(within(list()).queryByRole("alert")).toBeNull());
    expect(within(list()).getByRole("link", { name: "All sessions in harbor" })).toBeTruthy();
  });
});
