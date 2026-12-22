import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import hostile from "../fixtures/texts/hostile.md?raw";
import { NOW } from "../fixtures/build";
import { fixtureData } from "../fixtures/client";
import { busyHome, MAIN_THREAD, ODD_THREAD, OLD_THREAD, threads } from "../fixtures/home";
import { App } from "./app";
import { CopyButton } from "./components/copy-button";
import { Markdown } from "./components/markdown";
import { type AppData, DataContext } from "./lib/data";
import { homeHref, LOOKS, threadHref } from "./lib/router";

window.scrollTo = vi.fn() as typeof window.scrollTo;

async function open(hash: string, data: AppData = fixtureData) {
  window.location.hash = hash;
  const { container } = render(
    <DataContext value={data}>
      <App mainThread={MAIN_THREAD} oddThread={ODD_THREAD} />
    </DataContext>,
  );
  await waitFor(() => expect(screen.queryByText("Loading")).toBeNull());
  return container;
}

/** No markup from a message made it to the page. */
function expectHarmless(container: HTMLElement) {
  expect(container.querySelector("script, iframe, img, object, embed, [onerror], [onclick]")).toBeNull();
  for (const a of container.querySelectorAll("a")) {
    expect(a.getAttribute("href")).toMatch(/^(#\/|https?:|discord:)/);
    if (!a.getAttribute("href")!.startsWith("#")) expect(a.rel).toBe("noopener noreferrer");
  }
  expect("__pwned" in window).toBe(false);
}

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

it("the picker leads to every look", async () => {
  await open("#/");
  const hrefs = screen.getAllByRole("link").map((a) => a.getAttribute("href"));
  for (const look of LOOKS) {
    expect(hrefs).toContain(homeHref(look));
    expect(hrefs).toContain(threadHref(look, MAIN_THREAD));
  }
});

it.each(LOOKS)("%s: every thread on the home screen can be opened", async (look) => {
  const container = await open(homeHref(look));
  // What is behind "and N more" comes from the same lists.
  const shown = [...container.querySelectorAll("a[href*='/thread/']")].map((a) => a.getAttribute("href")!.split("/").at(-1)!);
  const ids = new Set([...shown, ...[...busyHome.waiting, ...busyHome.running].flatMap((x) => x.thread_id ?? [])]);
  expect(shown.length).toBeGreaterThan(0);
  for (const id of ids) expect(await fixtureData.thread(id, {}), id).not.toBeNull();
});

it("dense: the buttons walk through the answers one by one", async () => {
  const container = await open(threadHref("dense", MAIN_THREAD));
  // jsdom has no layout, so the answers get a place here: 500 px apart.
  const answers = [...container.querySelectorAll("[data-answer]")];
  let y = 0;
  answers.forEach((el, n) => {
    el.getBoundingClientRect = () => ({ top: 300 + n * 500 - y }) as DOMRect;
  });
  window.scrollBy = ((_x: number, by: number) => {
    y += by;
  }) as typeof window.scrollBy;
  const press = (name: string) => {
    fireEvent.click(screen.getByRole("button", { name }));
    return y;
  };
  const forward = answers.map(() => press("Next answer"));
  expect(forward).toEqual(answers.map((_, n) => 236 + n * 500));
  expect(answers.slice(1).map(() => press("Previous answer"))).toEqual(forward.slice(0, -1).reverse());
});

it("an unknown address says so and leads back", async () => {
  await open("#/nope");
  expect(screen.getByRole("link").getAttribute("href")).toBe("#/");
});

describe.each(LOOKS)("%s", (look) => {
  it("shows home, and all 40 waiting items on request", async () => {
    const container = await open(homeHref(look));
    expect(container.textContent).toContain("40");
    expect(screen.getByRole("link", { name: "Other looks" })).toBeTruthy();
    const more = /^and \d+ more/;
    for (let button; (button = screen.queryAllByRole("button", { name: more })[0]); ) fireEvent.click(button);
    for (const item of busyHome.waiting) expect(container.textContent).toContain(item.title);
    expect(container.textContent).toMatch(/calendar conflict/i);
    expectHarmless(container);
  });

  it("shows an empty home", async () => {
    const container = await open(homeHref(look, "empty"));
    expect(container.textContent!.length).toBeGreaterThan(20);
    expect(screen.queryByRole("button", { name: /^and / })).toBeNull();
  });

  it.each(threads.map((t) => [t.thread.title, t.thread.id]))("shows thread: %s", async (title, id) => {
    const container = await open(threadHref(look, id));
    expect(container.textContent).toContain(title);
    expectHarmless(container);
    expect(screen.getAllByRole("link", { name: /in Discord/ }).length).toBeGreaterThan(0);
  });

  it("draws the rare things", async () => {
    const container = await open(threadHref(look, ODD_THREAD));
    // One look folds its turns.
    for (const folded of container.querySelectorAll("details")) folded.open = true;
    const text = container.textContent!;
    for (const words of [
      "poll: Lantern colours for spring: 4 votes", "reaction_added", "Some messages were not recorded",
      "From the other machine, not trusted", "Automated prompt", "Not delivered: HTTPException",
      "Thread closed", "Recording started on",
    ]) {
      expect(text).toContain(words);
    }
  });

  it("says when a thread is older than the log", async () => {
    const old = await open(threadHref(look, OLD_THREAD));
    expect(old.textContent).toContain("Recording started on");
    expect(within(old).getByRole("link", { name: /Read the start in Discord/ })).toBeTruthy();
  });

  it("says when there is no such thread", async () => {
    const container = await open(threadHref(look, "404"));
    expect(container.textContent).toContain("This thread does not exist");
  });

  it("says when loading failed", async () => {
    const broken: AppData = {
      now: () => NOW,
      home: () => Promise.reject(new Error("down")),
      thread: () => Promise.reject(new Error("down")),
    };
    const container = await open(homeHref(look), broken);
    expect(container.textContent).toContain("This could not be loaded");
  });

  it("says when earlier messages could not be loaded, and tries again", async () => {
    let down = true;
    const flaky: AppData = {
      ...fixtureData,
      thread: (id, r) =>
        "before" in r && down ? Promise.reject(new Error("down")) : fixtureData.thread(id, { ...r, limit: 20 }),
    };
    await open(threadHref(look, MAIN_THREAD), flaky);
    const button = screen.getByRole("button", { name: "Show earlier messages" });
    fireEvent.click(button);
    expect(button).toHaveProperty("disabled", true);
    await screen.findByText("They could not be loaded. Try again.");
    down = false;
    fireEvent.click(button);
    await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  });

  it("grows upwards on request", async () => {
    const small: AppData = { ...fixtureData, thread: (id, r) => fixtureData.thread(id, { ...r, limit: 20 }) };
    const container = await open(threadHref(look, MAIN_THREAD), small);
    const question = "The tide chart for Westkade reads an hour late";
    expect(container.textContent).not.toContain(question);
    for (let n = 0; n < 5 && !container.textContent!.includes(question); n++) {
      fireEvent.click(screen.getByRole("button", { name: "Show earlier messages" }));
      await waitFor(() => expect(container.textContent).toBeTruthy());
      await new Promise((done) => setTimeout(done, 0));
    }
    expect(container.textContent).toContain(question);
  });
});
