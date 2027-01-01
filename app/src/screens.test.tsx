import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";
import type { LiveBlock } from "../contract";
import hostile from "../fixtures/texts/hostile.md?raw";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { ANSWER_THREAD, BOOKLET, MOSS_PAGES } from "../fixtures/families";
import { BLANK_REPO, BUSY_REPO, busyHome, MAIN_THREAD, ODD_THREAD, OLD_THREAD, repoPage, summaries, threads } from "../fixtures/home";
import { RESULTS_REPO, WATCH_REPO } from "../fixtures/live";
import { resting as allResting } from "../fixtures/waiting";
import { App } from "./app";
import { CopyButton } from "./components/copy-button";
import { Markdown } from "./components/markdown";
import { type AppData, DataContext } from "./lib/data";
import { clock } from "./lib/format";
import { backWhen } from "./lib/later";
import { restText } from "./lib/resting";
import { accountsHref, addHref, askHref, devicesHref, familyHref, homeHref, liveHref, newScheduleHref, parseRoute, projectsHref, repoHref, rowHref, settingsHref, threadHref } from "./lib/router";
import { askedAt, groupSessions, waitingGroup } from "./lib/sessions";
import { RowFacts } from "./screens/live";

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();
// Every test comes in as if the address was typed.
beforeEach(() => history.replaceState(null, "", "#/"));

/** What a tap says as long as there is no bot behind it. */
const SAMPLE = "This is sample data, so nothing happens.";

const loaded = () => waitFor(() => expect(screen.queryByText("Loading")).toBeNull());

async function open(hash: string, data: AppData = fixtureData) {
  history.replaceState(null, "", hash);
  const { container } = render(
    <DataContext value={data}>
      <App />
    </DataContext>,
  );
  await loaded();
  return container;
}

/** Long enough for whatever would still come. */
const settle = () => act(() => new Promise((done) => setTimeout(done, 50)));

async function follow(link: HTMLElement, title: string) {
  fireEvent.click(link);
  await screen.findByRole("heading", { level: 1, name: title });
  await loaded();
}

const folded = (container: HTMLElement) => [...container.querySelectorAll<HTMLElement>("main button[aria-expanded=false]")];
function openAll(container: HTMLElement) {
  for (let next; (next = folded(container)[0]); ) fireEvent.click(next);
}

/** What works is folded into one line. */
const openWorking = () => fireEvent.click(screen.getByRole("button", { name: /^\d+ (working|stalled|queued)/ }));

/** No markup from a message made it to the page. */
function expectHarmless(container: HTMLElement) {
  expect(container.querySelector("script, iframe, img, object, embed, [onerror], [onclick]")).toBeNull();
  for (const a of container.querySelectorAll("a")) {
    expect(a.getAttribute("href")).toMatch(/^(#\/|https?:)/);
    if (!a.getAttribute("href")!.startsWith("#")) expect(a.rel).toBe("noopener noreferrer");
  }
  // The one place to write is the app's own, and here it does nothing.
  for (const field of container.querySelectorAll("input, textarea, select, form, [contenteditable]")) {
    expect(field).toBe(screen.getByRole("textbox", { name: "Message" }));
    expect(field).toHaveProperty("disabled", true);
  }
  expect("__pwned" in window).toBe(false);
}

const threadIds = (container: HTMLElement) =>
  [...container.querySelectorAll("a[href*='#/thread/']")].map((a) => /\d+/.exec(a.getAttribute("href")!)![0]);

describe("markdown", () => {
  it("draws hostile text as text", () => {
    const { container } = render(<Markdown text={hostile} />);
    expectHarmless(container);
    expect(container.textContent).toContain("<script>window.__pwned = true</script>");
    expect(container.textContent).toContain("click me");
    expect(screen.queryByRole("link", { name: "click me" })).toBeNull();
    expect(screen.getByRole("link", { name: "example" }).getAttribute("href")).toBe("https://example.com/page?a=1&b=2");
    expect(screen.getByRole("link", { name: /^Picture: A picture/ })).toBeTruthy();
  });

  it("gives code its own scroll box and one copy button", () => {
    const { container } = render(<Markdown text={"```py\nx = 1\n\ny = 2\n```"} />);
    expect(container.querySelector("pre")!.textContent).toBe("x = 1\n\ny = 2");
    expect(container.querySelector("pre")!.className).toContain("overflow-x-auto");
    expect(screen.getAllByRole("button")).toHaveLength(1);
  });
});

it("the copy button tells whether it worked", async () => {
  document.execCommand = () => false;
  render(<CopyButton text="x" />);
  fireEvent.click(screen.getByRole("button", { name: "Copy" }));
  await screen.findByText("Copy failed");
});

describe("an answer", () => {
  it("shows the small lines of Discord small, without their mark", () => {
    const { container } = render(<Markdown text={"-# About: **Live**, Tides\nIt is late.\n-# 2 min\n\nNot -# here."} as="answer" />);
    expect([...container.querySelectorAll("small")].map((e) => e.textContent)).toEqual(["About: Live, Tides", "2 min"]);
    expect(container.textContent).toBe("About: Live, Tides\nIt is late.\n2 min\nNot -# here.");
  });
  it("starts with its point in bold, once", () => {
    const { container } = render(<Markdown text={"It works. The rest is detail.\n\nMore of it."} as="answer" />);
    expect([...container.querySelectorAll("strong, [data-streamdown=strong]")].map((b) => b.textContent)).toEqual(["It works."]);
  });

  it("colours a diff, and never a list that only looks like one", () => {
    const { container } = render(
      <Markdown text={"```diff\n--- a/page.css\n+++ b/page.css\n-a\n+b\n+c\n```\n\n```yaml\nparts:\n- item\n+ other\n```"} />,
    );
    const [diff, yaml] = container.querySelectorAll("pre");
    expect(diff!.textContent).toContain("-a\n+b\n+c");
    expect(diff!.querySelectorAll(".bg-added-line")).toHaveLength(2);
    expect(diff!.querySelectorAll(".bg-removed-line")).toHaveLength(1);
    expect(yaml!.querySelectorAll("[class*=-line]")).toHaveLength(0);
    expect(container.textContent).toContain("page.css");
    expect(container.textContent).toContain("yaml");
  });

  it("has real headings under the page's own", async () => {
    const container = await open(threadHref(ANSWER_THREAD));
    const levels = [...container.querySelectorAll("h1, h2, h3, h4, h5, h6")].map((h) => Number(h.tagName[1]));
    expect(levels[0]).toBe(1);
    expect(levels.filter((l) => l === 1)).toHaveLength(1);
    levels.slice(1).forEach((level, n) => expect(level - levels[n]!).toBeLessThanOrEqual(1));
    expect(container.querySelector("table")!.closest(".overflow-x-auto")).not.toBeNull();
  });
});

describe("home", () => {
  // The one whose helpers still work is not among them.
  const resting = allResting.filter(({ why }) => why !== "others");

  it("shows all that waits on request, but for what waits too long", async () => {
    const container = await open(homeHref());
    for (let button; (button = screen.queryAllByRole("button", { name: /^and \d+ more/ })[0]); ) fireEvent.click(button);
    openAll(container);
    expect(busyHome.waiting).toHaveLength(49);
    const text = container.textContent!;
    for (const item of busyHome.waiting) {
      if (waitingGroup(item, NOW)) expect(text).toContain(item.title);
      else expect(text).not.toContain(item.title);
    }
    // A kind this version does not know.
    expect(text).toMatch(/calendar conflict/i);
    expectHarmless(container);
  });

  it("has one line each for what works, what waits and what is not a session, and then the one list", async () => {
    await open(homeHref());
    const names = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent!.replace(/[^\d:]\d$/, "").trim());
    expect(names).toEqual([
      "5 working, 1 stalled",
      `${resting.length} waiting, next at ${clock(Math.min(...resting.flatMap(({ until }) => until ?? [])))}`,
      "1 bot update, 1 question from another machine, 3 deploys",
      "From the bot", "Inbox", "2 snoozed", "Usage",
    ]);
    // They are closed, so what asks is still what you see first.
    for (const line of names.slice(0, 3)) expect(screen.getByRole("button", { name: line }).getAttribute("aria-expanded")).toBe("false");
  });

  it("has what needs you and what is your turn in that list, the newest first", async () => {
    await open(homeHref());
    const list = screen.getByRole("heading", { level: 2, name: "Inbox" }).closest("section")!;
    for (let button; (button = within(list).queryAllByRole("button", { name: /^and \d+ more/ })[0]); ) fireEvent.click(button);
    const rows = [...list.querySelectorAll("li, section")].filter((row) => row.querySelector("h3"));
    expect(rows.length).toBeGreaterThan(10);
    const groups = groupSessions(busyHome);
    const times = groups.inbox.map((entry) => askedAt(entry)!);
    expect(times).toEqual(times.toSorted((a, b) => b - a));
    const kinds = new Set(groups.inbox.flatMap(({ waiting }) => waiting.map((item) => waitingGroup(item, NOW))));
    expect([...kinds].sort()).toEqual(["needs_you", "your_turn"]);
  });

  it("says why a session waits and until when", async () => {
    await open(homeHref());
    const line = screen.getByRole("button", { name: /^\d+ waiting/ });
    fireEvent.click(line);
    const text = line.closest("section")!.textContent!;
    for (const item of resting) {
      expect(text).toContain(item.title);
      expect(text).toContain(restText(item, NOW));
    }
  });

  it("has what is put off in one closed line, that says when it comes back", async () => {
    const container = await open(homeHref());
    const line = screen.getByRole("button", { name: "2 snoozed" });
    expect(line.getAttribute("aria-expanded")).toBe("false");
    const [first, second] = busyHome.snoozed;
    expect(container.textContent).not.toContain(first!.title);
    fireEvent.click(line);
    const text = line.closest("section")!.textContent!;
    expect(text).toContain(`Back ${backWhen({ until: first!.until, short: first!.when_short }, NOW)}`);
    expect(text).toContain(`Back ${backWhen({ until: second!.until, short: second!.when_short }, NOW)}`);
    expect(text.indexOf(first!.title)).toBeLessThan(text.indexOf(second!.title));
    // Sample data can't be put off, or brought back.
    expect(screen.queryByRole("button", { name: /^(Later|Back to inbox)/ })).toBeNull();
  });

  it("leads to every project", async () => {
    const container = await open(projectsHref());
    openAll(container);
    await loaded();
    const hrefs = [...container.querySelectorAll("a[href^='#/repo/']")].map((a) => a.getAttribute("href"));
    expect(hrefs.sort()).toEqual(busyHome.repos.map((r) => repoHref(r.name)).sort());
  });

  it("has an empty state", async () => {
    const container = await open(homeHref("empty"));
    expect(container.textContent).toContain("Nothing needs you and nothing is running");
    expect(screen.queryByRole("button", { name: /^and / })).toBeNull();
  });
});

describe("a project", () => {
  it.each(busyHome.repos.map((r) => r.name))("shows its page, and everything on it opens: %s", async (name) => {
    const container = await open(repoHref(name));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(name);
    openAll(container);
    await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
    expectHarmless(container);
    const ids = threadIds(container);
    for (const id of new Set(ids)) expect(await fixtureData.thread(id, {}), id).not.toBeNull();
  });

  it("puts what is active above the archive and the branches", async () => {
    await open(repoHref(BUSY_REPO));
    const names = screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent!.replace(/\d+$/, "").trim());
    expect(names.slice(-4)).toEqual(["Archive", "Branches and merges", "DeployWaits for you", "About this project"]);
    expect(names).toContain("Inbox");
    expect(names).not.toContain("Needs you");
    // What runs is one line, that opens.
    expect(names).not.toContain("Running");
    expect(screen.getByRole("button", { name: /\d+ working/ }).getAttribute("aria-expanded")).toBe("false");
  });

  it("keeps a pinned session in sight, and out of the archive", async () => {
    await open(repoHref(BUSY_REPO));
    const pinned = summaries.filter((t) => t.repo === BUSY_REPO && t.pinned);
    expect(pinned.length).toBeGreaterThan(1);
    const section = within(screen.getByRole("heading", { level: 2, name: /^Pinned/ }).closest("section")!);
    for (const { title } of pinned) expect(section.getByRole("link", { name: title })).toBeTruthy();
    const archived = repoPage(BUSY_REPO)!.archive.map((e) => e.thread);
    expect(archived.filter((t) => t.pinned)).toEqual([]);
  });

  it("says where a session from another project came from, and does not list that project's family", async () => {
    const container = await open(repoHref("paper-lantern"));
    openWorking();
    expect(container.textContent).toContain(`from ${BOOKLET.title}, ${BOOKLET.repo}`);
    expect(threadIds(container)).not.toContain(BOOKLET.thread_id);
  });

  it("opens a family: who is active, then who is done", async () => {
    const container = await open(repoHref(BOOKLET.repo));
    const family = (await fixtureData.thread(BOOKLET.thread_id, {}))!.family!;
    const fold = screen.getByRole("button", { name: new RegExp(`${family.counts.running} running.*${family.counts.done} done`) });
    expect(container.textContent).not.toContain("Print file for the booklet");
    fireEvent.click(fold);
    for (const { title } of family.active) expect(container.textContent).toContain(title);
    // The name of the project is next to a member that lives elsewhere.
    const elsewhere = screen.getByRole("link", { name: "Print file for the booklet" }).closest("li")!;
    expect(elsewhere.textContent).toContain("paper-lantern");
    expect(container.textContent).not.toContain("Tables for Westkade");
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`^${family.counts.done} done in 3 projects`) }));
    await screen.findByText("Tables for Westkade");
    const ids = threadIds(container.querySelector("main")!).filter((id) => id !== BOOKLET.thread_id);
    const listed = ids.filter((id) => family.active.some((m) => m.id === id));
    expect(listed).toHaveLength(family.active.length);
  });

  it("shows a big family in parts", async () => {
    const container = await open(repoHref(MOSS_PAGES.repo));
    openWorking();
    fireEvent.click(screen.getByRole("button", { name: /running, .*2\d\d done/ }));
    fireEvent.click(screen.getByRole("button", { name: /^2\d\d done in \d projects/ }));
    await screen.findAllByRole("button", { name: "Show older" });
    expect(threadIds(container).length).toBeLessThan(80);
    const before = threadIds(container).length;
    fireEvent.click(screen.getAllByRole("button", { name: "Show older" })[0]!);
    await waitFor(() => expect(threadIds(container).length).toBeGreaterThan(before));
  });

  it("goes through its whole archive, and tries again when a page fails", async () => {
    let down = true;
    const flaky: AppData = {
      ...fixtureData,
      archive: (name, cursor) => (down ? Promise.reject(new Error("down")) : fixtureData.archive(name, cursor)),
    };
    const container = await open(repoHref(BUSY_REPO), flaky);
    const { count } = (await fixtureData.repo(BUSY_REPO))!.archive;
    expect(count).toBeGreaterThan(40);
    fireEvent.click(screen.getByRole("button", { name: /^Archive/ }));
    expect(container.textContent).toContain("Nothing is deleted");
    const rows = () => screen.getByRole("button", { name: /^Archive/ }).closest("section")!.querySelectorAll("li h3").length;
    expect(rows()).toBe(6);
    for (let n = 0; n < 3 && !screen.queryByRole("alert"); n++) {
      fireEvent.click(await screen.findByRole("button", { name: "Show older" }));
      await loaded();
    }
    down = false;
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    await loaded();
    for (let more; (more = screen.queryByRole("button", { name: "Show older" })); await loaded()) fireEvent.click(more);
    expect(rows()).toBe(count);
  });

  it("with nothing in it says so", async () => {
    const container = await open(repoHref(BLANK_REPO));
    expect(container.textContent).toContain("Nothing has been done here yet");
  });

  it("that does not exist says so", async () => {
    await open(repoHref("no/such?project"));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("This project does not exist");
    expect(screen.getByRole("link", { name: "Back to home" })).toBeTruthy();
  });
});

describe("what a project puts out", () => {
  const card = (title: string) => within(screen.getByRole("heading", { level: 2, name: title }).closest("section")!);
  const place = { card: "stations", row: "station-1" };

  it.each([RESULTS_REPO, WATCH_REPO])("shows it, and everything on it opens: %s", async (name) => {
    const container = await open(liveHref(name));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(name);
    openAll(container);
    expectHarmless(container);
    const { cards } = (await fixtureData.livePage(name))!;
    expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual(cards.map((c) => c.title));
    for (const { href } of container.querySelectorAll<HTMLAnchorElement>("li a[href*='/live/']")) {
      const route = parseRoute(new URL(href).hash);
      expect(route.page === "row" && (await fixtureData.liveRow(route.name, route)), href).toBeTruthy();
    }
    expect(screen.getByRole("link", { name: "Ask for something else here" }).getAttribute("href")).toBe(askHref(name));
  });

  it("is one side of its page, and a switch away from the other", async () => {
    await open(repoHref(RESULTS_REPO));
    const tabs = within(screen.getByRole("navigation", { name: "Parts of this project" }));
    expect(tabs.getAllByRole("link").map((a) => a.getAttribute("aria-current"))).toEqual(["page", null]);
    expect(screen.queryByText("Set up Live")).toBeNull();
    const before = history.length;
    fireEvent.click(tabs.getByRole("link", { name: "Live" }));
    await screen.findByRole("heading", { level: 2, name: "Accuracy" });
    expect(window.location.hash).toBe(liveHref(RESULTS_REPO));
    // Back leaves the project from either side.
    expect(history.length).toBe(before);
    expect(document.title).toContain("Live");
    fireEvent.click(tabs.getByRole("link", { name: /^Sessions/ }));
    await screen.findByRole("heading", { level: 2, name: /^Archive/ });
    expect(window.location.hash).toBe(repoHref(RESULTS_REPO));
  });

  it("starts at its top, and leaves the other side where it was", async () => {
    let at = 0;
    const moved = vi.spyOn(window, "scrollTo").mockImplementation((...to: unknown[]) => void (at = Number(to[1])));
    const where = vi.spyOn(window, "scrollY", "get").mockImplementation(() => at);
    onTestFinished(() => [moved, where].forEach((spy) => spy.mockRestore()));
    await open(repoHref(RESULTS_REPO));
    at = 600;
    fireEvent.scroll(window);
    // From a session, or with the switch.
    window.location.hash = liveHref(RESULTS_REPO);
    await screen.findByRole("heading", { level: 2, name: "Accuracy" });
    expect(at).toBe(0);
    window.location.hash = repoHref(RESULTS_REPO);
    await screen.findByRole("heading", { level: 2, name: /^Archive/ });
    expect(at).toBe(600);
  });

  it("says so when the bot does not know the project any more", async () => {
    await open(liveHref(RESULTS_REPO), { ...fixtureData, livePage: async () => null });
    expect(screen.getByText("The bot does not know this project any more")).toBeTruthy();
  });

  it.each([BUSY_REPO, BLANK_REPO])("can be set up where there is nothing yet: %s", async (name) => {
    const container = await open(repoHref(name));
    expect(screen.queryByRole("navigation", { name: "Parts of this project" })).toBeNull();
    expect(container.textContent).toContain("Let this project show what it puts out");
    await follow(screen.getByRole("link", { name: "Set up Live" }), "Set up Live");
    expect(screen.getByRole<HTMLTextAreaElement>("textbox", { name: "Message" }).placeholder).toContain("nothing can be sent");
  });

  it("does not say twice what the detail starts with", () => {
    const row = { id: "a", title: "Acorn", tag: null, text: "Too new", value: "left", at: null, tone: "off", has_detail: true } as const;
    const facts = (first: LiveBlock) => {
      cleanup();
      return render(<RowFacts row={row} detail={[first]} />).container.textContent;
    };
    expect(facts({ kind: "status", title: null, word: "Left alone", tone: "off", text: "Too new: ten minutes", at: null })).toBe("");
    expect(facts({ kind: "status", title: null, word: "Not bought", tone: "off", text: null, at: null })).toContain("leftToo new");
    expect(facts({ kind: "text", title: null, text: "Too new" })).not.toContain("Too new");
  });

  it("says how old it is, and never lets old results look current", async () => {
    await open(liveHref(RESULTS_REPO));
    expect(card("Accuracy").getByText("7 days, 4 min ago")).toBeTruthy();
    expect(card("Accuracy").queryByText(/^Old:/)).toBeNull();
    expect(card("Stations").getByRole("link", { name: "The map of all stations" })).toBeTruthy();
    const old = card("Wind").getByText("Old: last update 3 h ago, normally every 5 min.");
    expect(old.nextElementSibling!.className).toContain("opacity");
    // Its chart can be read without seeing it, gaps too.
    const rows = card("Wind").getAllByRole("row").map((r) => r.textContent);
    expect(rows[0]).toBe("00:007.2 m/s");
    expect(rows[3]).toBe("09:00not measured");
  });

  it("says what could not be read, and draws the rest", async () => {
    await open(liveHref(RESULTS_REPO));
    const broken = card("booklet");
    expect(broken.getByText("This result could not be read")).toBeTruthy();
    expect(broken.getByText(/not valid JSON/)).toBeTruthy();
    cleanup();
    const page = (await fixtureData.livePage(WATCH_REPO))!;
    const problem = "blocks[0].tone has to be one of ok, problem, off";
    const cards = page.cards.map((c) => (c.title === "Plan" ? { ...c, problem } : c));
    await open(liveHref(WATCH_REPO), { ...fixtureData, livePage: async () => ({ ...page, cards }) });
    expect(card("Plan").getByText("Part of this result could not be read")).toBeTruthy();
    expect(card("Plan").getByText(problem)).toBeTruthy();
    expect(card("Plan").getByText("There is a part here that cannot be shown yet: floor-plan")).toBeTruthy();
    expect(card("Plan").getByText("Two more kettles in spring.")).toBeTruthy();
    expect(screen.getByText(/^1 file has a name that can't be used/)).toBeTruthy();
    // What it says is text, whatever is in it.
    expect(card("Checks").getByText("The filter lasts about <b>60</b> days. This one is from *October*.")).toBeTruthy();
  });

  it("draws a kind that this app does not know as one line", async () => {
    const page = (await fixtureData.livePage(WATCH_REPO))!;
    const [first] = page.cards;
    const newer = [{ kind: "globe", title: "Where", spin: 3 }, { kind: "constructor" }, ...first!.blocks] as LiveBlock[];
    await open(liveHref(WATCH_REPO), { ...fixtureData, livePage: async () => ({ ...page, cards: [{ ...first!, blocks: newer }] }) });
    expect(screen.getByText("There is a part here that cannot be shown yet: globe")).toBeTruthy();
    expect(screen.getByText("There is a part here that cannot be shown yet: constructor")).toBeTruthy();
    expect(screen.getByText("Warm")).toBeTruthy();
  });

  it("shows a long list in parts, and how many there are in all", async () => {
    await open(liveHref(RESULTS_REPO));
    const list = card("Forecasts");
    expect(list.getAllByRole("listitem")).toHaveLength(5);
    expect(list.getByText("1,240 in all, 31 of them here")).toBeTruthy();
    fireEvent.click(list.getByRole("button", { name: "and 26 more" }));
    expect(list.getAllByRole("listitem")).toHaveLength(31);
  });

  it("shows the point under a finger", async () => {
    await open(liveHref(RESULTS_REPO));
    const svg = card("Accuracy").getByRole("table").closest("figure")!.querySelector("svg")!;
    expect([...svg.querySelectorAll("text")].map((t) => t.textContent)).toContain("+14 min");
    fireEvent.pointerDown(svg, { clientX: 334 * (2.5 / 7) });
    expect([...svg.querySelectorAll("text")].map((t) => t.textContent)).toContain("Fri  \u22124 min");
    fireEvent.pointerDown(document.body);
    expect(svg.textContent).not.toContain("Fri  ");
    // No inline style: the page does not allow it.
    expect(document.querySelectorAll("svg [style], figure [style]")).toHaveLength(0);
  });

  it("has a page for a row, and that leads to asking about it", async () => {
    await open(liveHref(RESULTS_REPO));
    await follow(screen.getByRole("link", { name: "Gull Point" }), "Gull Point");
    expect(window.location.hash).toBe(rowHref(RESULTS_REPO, place));
    expect(screen.getByRole("heading", { level: 2, name: "Equipment" })).toBeTruthy();
    expect(screen.getByText("Gull Point was measured by hand until last spring.")).toBeTruthy();
    await follow(screen.getByRole("link", { name: "Ask about this" }), "Ask about this");
    expect(window.location.hash).toBe(askHref(RESULTS_REPO, place));
    expect(document.querySelector("main")!.textContent).toContain("This starts a session about Gull Point, from Stations.");
  });

  it("says when a row is gone, and leads back", async () => {
    for (const href of [rowHref(RESULTS_REPO, { ...place, row: "nope" }), askHref(RESULTS_REPO, { ...place, card: "nope" })]) {
      await open(href);
      expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("This result is not there any more");
      expect(screen.getByRole("link", { name: "To the Live page" }).getAttribute("href")).toBe(liveHref(RESULTS_REPO));
      cleanup();
    }
    await open(liveHref("nope"));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("This project does not exist");
  });

  it("is a tap away from a session of that project", async () => {
    await open(threadHref(MAIN_THREAD));
    expect(screen.getByRole("link", { name: /Live/ }).getAttribute("href")).toBe(liveHref(RESULTS_REPO));
    cleanup();
    await open(threadHref(ODD_THREAD));
    expect(screen.queryByRole("link", { name: /Live/ })).toBeNull();
  });
});

describe("addresses", () => {
  it.each(["#/nope", "#/repo/%E0%A4%A", "#/thread/abc"])("an unknown one says so and leads back: %s", async (hash) => {
    await open(hash);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("There is no page here");
    expect(screen.getByRole("link").getAttribute("href")).toBe("#/");
  });

  it.each(["conversation", "dashboard", "dense"])("the old ones still work: %s", async (look) => {
    await open(`#/${look}/thread/${MAIN_THREAD}`);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(threads[0]!.thread.title);
  });

  it("Back returns to the page as it was left", async () => {
    let asked = 0;
    const counting: AppData = { ...fixtureData, repo: (name) => (asked++, fixtureData.repo(name)) };
    await open(repoHref(BOOKLET.repo), counting);
    fireEvent.click(screen.getByRole("button", { name: /24 done|\d+ running/ }));
    await follow(screen.getByRole("link", { name: "Print file for the booklet" }), "Print file for the booklet");
    history.back();
    await screen.findByRole("heading", { level: 1, name: BOOKLET.repo });
    // Still open, and asked for again behind it.
    expect(screen.getByRole("link", { name: "Print file for the booklet" })).toBeTruthy();
    await settle();
    expect(asked).toBe(2);
  });

  it("a page asks once, and not again for every answer", async () => {
    const ask = vi.fn();
    const counting: AppData = {
      ...fixtureData,
      home: (s) => (ask(s), fixtureData.home(s)),
      repo: (n) => (ask(n), fixtureData.repo(n)),
      thread: (id, r) => (ask(id), fixtureData.thread(id, r)),
    };
    for (const hash of [homeHref(), repoHref("harbor"), threadHref(MAIN_THREAD)]) {
      await open(hash, counting);
      await settle();
      expect(ask, hash).toHaveBeenCalledTimes(1);
      ask.mockClear();
      cleanup();
    }
  });
});

describe("a thread", () => {
  it.each([...threads.map((t) => t.thread), ...summaries.slice(0, 60)].map((t) => [t.title, t.id]))("shows: %s", async (title, id) => {
    const container = await open(threadHref(id));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(title);
    expectHarmless(container);
  });

  it("draws the rare things", async () => {
    const container = await open(threadHref(ODD_THREAD));
    openAll(container);
    for (const words of [
      "poll: Lantern colours for spring: 4 votes", "reaction_added", "Some messages were not recorded",
      "From the other machine, not trusted", "Automated prompt", "Not delivered: HTTPException",
      "Thread closed", "Load older messages",
    ]) {
      expect(container.textContent).toContain(words);
    }
    expectHarmless(container);
  });

  it("says that it waits for its place, and not that it runs", async () => {
    const waits = busyHome.running.find((s) => s.state === "queued")!;
    const row = await open(repoHref(waits.repo!));
    openWorking();
    expect(row.textContent).toContain(`Queued: ${waits.headline}`);
    cleanup();
    const container = await open(threadHref(waits.thread_id));
    expect(screen.getByRole("button", { name: /^Queued ?for 1 min$/ })).toBeTruthy();
    expect(screen.getByText("Queued for")).toBeTruthy();
    expect(container.textContent).not.toContain("Running for");
  });

  it("says when it does not exist", async () => {
    const container = await open(threadHref("404"));
    expect(container.textContent).toContain("This thread does not exist");
  });

  it("with sample data takes no message, and says so", async () => {
    const container = await open(threadHref(MAIN_THREAD));
    expect(screen.getByRole("textbox", { name: "Message" }).getAttribute("placeholder")).toBe("Sample data, nothing can be sent");
    expect(screen.getByRole("button", { name: "Send" })).toHaveProperty("disabled", true);
    expect(container.querySelectorAll("[aria-label='Sent from here']")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Settings of this session" }));
    // What it is set to is there to see, not to change.
    expect(screen.getByRole("button", { name: "Build", pressed: true })).toHaveProperty("disabled", true);
    expect(screen.getByRole("button", { name: "Plan, default", pressed: false })).toHaveProperty("disabled", true);
  });

  it("asks on an amber card, and with sample data an answer goes nowhere", async () => {
    const asks = busyHome.waiting.find((w) => w.kind === "choice_pick" && w.thread_id)!;
    await open(threadHref(asks.thread_id!));
    fireEvent.click(screen.getByRole("button", { name: "The first" }));
    await screen.findByText(SAMPLE);
  });
});

describe("with sample data nothing is merged or stopped", () => {
  it("shows the branch, and does nothing with it", async () => {
    const held = busyHome.waiting.find((w) => w.kind === "merge_held" && w.thread_id)!;
    await open(threadHref(held.thread_id!));
    const card = screen.getByRole("region", { name: "Branch" });
    expect(card.textContent).toContain("Merge this work?");
    fireEvent.click(within(card).getByRole("button", { name: "Merge" }));
    await within(card).findByText(SAMPLE);
    expect(within(card).getByRole("button", { name: "Merge" })).toBeTruthy();
  });
});

describe("when loading fails", () => {
  const down = () => Promise.reject(new Error("down"));
  const broken: AppData = {
    every: null, now: () => NOW, home: down, repo: down, latest: down, archive: down, livePage: down, liveRow: down, family: down, thread: down,
    devices: down, accounts: down, settings: down, folders: down, picture: down, file: down, page: down, older: down, search: down,
  };
  const row = { card: "stations", row: "station-1" };
  it.each([
    homeHref(), repoHref(RESULTS_REPO), liveHref(RESULTS_REPO), rowHref(RESULTS_REPO, row), askHref(RESULTS_REPO), askHref(RESULTS_REPO, row),
    threadHref(MAIN_THREAD), devicesHref(), accountsHref(), settingsHref(), newScheduleHref(), addHref(),
  ])("%s says so", async (hash) => {
    const container = await open(hash, broken);
    expect(container.textContent).toContain("This could not be loaded");
  });

  it("a page that was there stays, and says that it is old", async () => {
    let fails = false;
    const flaky: AppData = { ...fixtureData, home: (s) => (fails ? down() : fixtureData.home(s)) };
    await open(homeHref(), flaky);
    const link = within(screen.getByRole("main")).getAllByRole("link").find((a) => a.getAttribute("href")!.startsWith("#/thread/"))!;
    await follow(link, link.textContent!);
    fails = true;
    history.back();
    await screen.findByText(/This is from earlier/);
    expect(screen.getByRole("heading", { level: 2, name: "Inbox" })).toBeTruthy();
  });

  it.each([homeHref(), repoHref(BUSY_REPO), threadHref(MAIN_THREAD)])("%s says since when Discord can't be reached, and only then", async (hash) => {
    const says = (since?: number | null): AppData => ({
      ...fixtureData,
      home: async (s) => ({ ...(await fixtureData.home(s)), discord_away_since: since }),
      repo: async (name) => ({ ...(await fixtureData.repo(name))!, discord_away_since: since }),
      thread: async (id, r) => ({ ...(await fixtureData.thread(id, r))!, discord_away_since: since }),
    });
    const line = /^Discord can\u2019t be reached since .*\d\d:\d\d\. Your sessions go on here\.$/;
    await open(hash, says(Date.now() / 1000 - 300));
    expect(screen.getAllByText(line)).toHaveLength(1);
    cleanup();
    await open(hash, says(null));
    expect(screen.queryByText(line)).toBeNull();
  });
});

describe("earlier messages", () => {
  const small: AppData = { ...fixtureData, thread: (id, r) => fixtureData.thread(id, { ...r, limit: 20 }) };
  it("says when they could not be loaded, and tries again", async () => {
    let down = true;
    const flaky: AppData = {
      ...small,
      thread: (id, r) => ("before" in r && down ? Promise.reject(new Error("down")) : small.thread(id, r)),
    };
    await open(threadHref(MAIN_THREAD), flaky);
    const button = screen.getByRole("button", { name: "Load older messages" });
    fireEvent.click(button);
    expect(button).toHaveProperty("disabled", true);
    await screen.findByText("The older messages can't be read right now.");
    down = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("grow upwards on request", async () => {
    const container = await open(threadHref(MAIN_THREAD), small);
    const question = "The tide chart for Westkade reads an hour late";
    expect(container.textContent).not.toContain(question);
    for (let more; (more = screen.queryByRole("button", { name: "Load older messages" })); await settle()) fireEvent.click(more);
    openAll(container);
    expect(container.textContent).toContain(question);
  });
});

describe("what was said before the log", () => {
  const more = () => screen.queryByRole("button", { name: "Load older messages" });
  const FIRST = "Can we draw the tide of today as a chart?";

  it("is there by itself where the log has nothing, and grows upwards on request", async () => {
    const container = await open(threadHref(OLD_THREAD));
    expect(container.textContent).toContain("The curve is smooth now, and it fits on a phone.");
    expect(container.textContent).toContain("Merged into main, 1 file");
    expect(container.textContent).not.toContain(FIRST);
    // Nothing of a run is known, so nothing is said about it.
    expect(container.textContent).not.toContain("Cost, this part");
    expect(screen.queryByRole("button", { name: "Branch from here" })).toBeNull();
    fireEvent.click(more()!);
    await settle();
    openAll(container);
    expect(container.textContent).toContain(FIRST);
    // What the bot asked of the session folds like any other prompt.
    expect(container.textContent).toContain("Automated prompt");
    expect(more()).toBeNull();
  });

  it("comes above what is in the log, after the pages of the log itself", async () => {
    const pages: AppData = { ...fixtureData, thread: (id, r) => fixtureData.thread(id, { ...r, limit: 12 }) };
    const container = await open(threadHref(ODD_THREAD), pages);
    const asked = "Who looks after the lantern shop at night?";
    let clicks = 0;
    for (; more(); await settle()) {
      expect(container.textContent).not.toContain(asked);
      fireEvent.click(more()!);
      clicks += 1;
    }
    expect(clicks).toBeGreaterThan(2);
    openAll(container);
    const text = container.textContent!;
    expect(text.indexOf(asked)).toBeGreaterThan(-1);
    expect(text.indexOf(asked)).toBeLessThan(text.indexOf("Nightly check of the lantern shop"));
    expectHarmless(container);
  });

  it("says when it can't be read, and tries again only when asked", async () => {
    let asked = 0;
    let down = true;
    const flaky: AppData = {
      ...fixtureData,
      older: (id, before) => {
        asked += 1;
        return down ? Promise.reject(new Error("down")) : fixtureData.older(id, before);
      },
    };
    const container = await open(threadHref(OLD_THREAD), flaky);
    expect(screen.getByRole("alert").textContent).toBe("The older messages can't be read right now.");
    // What is known without them is there.
    expect(container.textContent).toContain("The curve is smooth now, and it fits on a phone.");
    await settle();
    expect(asked).toBe(1);
    down = false;
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(container.textContent).toContain("What I checked:"));
    expect(asked).toBe(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says so when there is nothing", async () => {
    const container = await open(threadHref(OLD_THREAD), { ...fixtureData, older: async () => ({ messages: [], cursor: null }) });
    expect(container.textContent).toContain("There are no messages here");
    expect(more()).toBeNull();
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  });

  it("is not asked for when the session began in the log", async () => {
    const container = await open(threadHref(MAIN_THREAD), {
      ...fixtureData, older: () => Promise.reject(new Error("Nobody may ask")),
    });
    expect(more()).toBeNull();
    expect(container.textContent).not.toContain("can't be read");
  });
});

describe("the family of a thread", () => {
  const strip = () => screen.getByRole("link", { name: /^Part of|sessions? from here/ });
  const sheet = () => screen.queryByRole("dialog");
  const opened = async () => {
    const container = await open(threadHref(ANSWER_THREAD));
    expect(sheet()).toBeNull();
    fireEvent.click(strip());
    await waitFor(() => expect(sheet()).not.toBeNull());
    expect(window.location.hash).toBe(familyHref(ANSWER_THREAD));
    return container;
  };
  const closed = async () => {
    await waitFor(() => expect(sheet()).toBeNull());
    expect(window.location.hash).toBe(threadHref(ANSWER_THREAD));
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Page numbers in the booklet");
  };

  it("is one tap away: the parent, this round, earlier ones and the branches", async () => {
    await opened();
    const dialog = within(sheet()!);
    expect(dialog.getAllByRole("heading").map((h) => h.textContent)).toEqual([
      BOOKLET.title, "Started from", BOOKLET.title, "This round", "Round 1", "Branches",
    ]);
    expect(dialog.getByRole("link", { name: BOOKLET.title }).getAttribute("href")).toBe(threadHref(BOOKLET.thread_id));
    expect(dialog.getByRole("link", { name: "Print file for the booklet" })).toBeTruthy();
  });
  it("shows where you are, once, also when that thread is done", async () => {
    await opened();
    const here = () => within(sheet()!).getAllByText("Page numbers in the booklet");
    expect(here().map((e) => e.getAttribute("aria-current"))).toEqual(["page"]);
    for (const fold of within(sheet()!).getAllByRole("button", { expanded: false })) fireEvent.click(fold);
    await settle();
    expect(within(sheet()!).getAllByRole("link").length).toBeGreaterThan(20);
    expect(here()).toHaveLength(1);
  });
  it("closes with its button", async () => {
    await opened();
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await closed();
  });
  it("closes with Escape", async () => {
    await opened();
    fireEvent(sheet()!, new Event("cancel", { cancelable: true }));
    await closed();
  });
  it("closes with a tap next to it, not with one in it", async () => {
    await opened();
    fireEvent.click(within(sheet()!).getByText("Started from"));
    expect(window.location.hash).toBe(familyHref(ANSWER_THREAD));
    fireEvent.click(sheet()!);
    await closed();
  });
  it("closes with Back", async () => {
    await opened();
    history.back();
    await closed();
  });
  it("can be opened by its address, and then closes too", async () => {
    await open(familyHref(ANSWER_THREAD));
    await screen.findByRole("dialog");
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    await closed();
  });
  it("says so when you are in the parent", async () => {
    await open(familyHref(BOOKLET.thread_id));
    expect(within(await screen.findByRole("dialog")).getByText("You are here")).toBeTruthy();
  });
});
