// @vitest-environment-options { "url": "https://bot.example.ts.net:8443/" }
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ProjectFolders, RepoResponse } from "../contract";
import { NOW } from "../fixtures/build";
import { busyHome } from "../fixtures/home";
import { fixtureData } from "../fixtures/client";
import { projectFolders } from "../fixtures/projects";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { addHref, projectsHref, repoHref } from "./lib/router";

/** Adding a project, and what can be set about one, against a scripted server. */

window.scrollTo = vi.fn() as typeof window.scrollTo;
Element.prototype.scrollIntoView = vi.fn();

let found: ProjectFolders;
let page: RepoResponse;
let posted: { path: string; body: Record<string, unknown> }[];
let answers: Record<string, (body: Record<string, unknown>) => [number, unknown]>;
let asked: string[];

const no = (status: number, code: string, message: string): [number, unknown] => [status, { error: { code, message } }];
const ID = expect.stringMatching(/^[0-9a-f]{32}$/) as string;

beforeEach(async () => {
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  found = projectFolders;
  page = (await fixtureData.repo("tide-tables"))!;
  posted = [];
  asked = [];
  answers = { projects: ({ name }) => [200, { repo: name }] };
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
    asked.push(path);
    if (path === "projects/folders") return say(200, found);
    if (path.startsWith("repos/")) return say(200, page);
    if (path.startsWith("home")) return say(200, busyHome);
    return say(404, { error: { code: "not_found", message: "There is no such thing." } });
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function start(hash = addHref()) {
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
const sheet = () => within(screen.getByRole("dialog"));
const push = (button: HTMLElement) => act(async () => void fireEvent.click(button));
const tap = (name: string) => push(sheet().getByRole("button", { name }));
const field = () => sheet().getByLabelText<HTMLInputElement>("Name of the project");
const call = (name: string) => fireEvent.change(field(), { target: { value: name } });
const fresh = () => push(main().getByRole("button", { name: /^Start with an empty folder/ }));

describe("the way to it", () => {
  it("is on Projects", async () => {
    await start(projectsHref());
    expect(screen.getByRole("link", { name: "Add a project" }).getAttribute("href")).toBe(addHref());
  });
});

describe("a folder that is there", () => {
  it("becomes a project under a name that fits, and its page opens", async () => {
    await start();
    await push(main().getByRole("button", { name: "Rope and knots" }));
    expect(field().value).toBe("Rope-and-knots");
    expect(sheet().queryByRole("checkbox")).toBeNull();
    await tap("Add this project");
    expect(posted).toEqual([{ path: "projects", body: { id: ID, name: "Rope-and-knots", folder: "f-90000004" } }]);
    expect(location.hash).toBe(repoHref("Rope-and-knots"));
  });

  it("that is a project already leads to it", async () => {
    await start();
    expect(main().getByRole("link", { name: "harbor" }).getAttribute("href")).toBe(repoHref("harbor"));
  });

  it("is found by a part of its name", async () => {
    await start();
    fireEvent.change(main().getByRole("searchbox"), { target: { value: "HARB" } });
    expect(main().getAllByRole("listitem").map((row) => row.textContent)).toEqual([
      expect.stringMatching(/^harbour/), expect.stringMatching(/^harbor/),
    ]);
    fireEvent.change(main().getByRole("searchbox"), { target: { value: "nothing like it" } });
    expect(main().getByRole("status").textContent).toBe("No folder has that in its name");
  });

  it("that changed meanwhile says so, and the list is asked for again", async () => {
    answers.projects = () => no(409, "stale", "That folder changed or is gone.");
    await start();
    const before = asked.filter((path) => path === "projects/folders").length;
    await push(main().getByRole("button", { name: "sail-loft" }));
    await tap("Add this project");
    expect(sheet().getByRole("alert").textContent).toBe("That folder changed or is gone.");
    expect(asked.filter((path) => path === "projects/folders").length).toBe(before + 1);
  });
});

describe("a name like one there is", () => {
  it("is asked about, and goes on only when that is meant", async () => {
    answers.projects = ({ name, similar_ok }) =>
      similar_ok ? [200, { repo: name }] : no(409, "similar", "You already have harbor. Is this another project?");
    await start();
    await push(main().getByRole("button", { name: "harbour" }));
    await tap("Add this project");
    expect(sheet().getByRole("alert").textContent).toBe("You already have harbor. Is this another project?");
    expect(sheet().queryByRole("button", { name: "Add this project" })).toBeNull();
    // Another name takes the question away.
    call("jetty");
    expect(sheet().queryByRole("alert")).toBeNull();
    call("harbour");
    await tap("Add it anyway");
    expect(posted.map(({ body }) => body.similar_ok)).toEqual([undefined, true]);
    expect(location.hash).toBe(repoHref("harbour"));
  });

  it("that is taken stays refused", async () => {
    answers.projects = () => no(400, "bad_request", "That name is too close to a project you have: harbor. Pick another one.");
    await start();
    await fresh();
    call("harbor");
    await tap("Make the project");
    expect(sheet().getByRole("alert").textContent).toContain("Pick another one.");
    expect(sheet().queryByRole("button", { name: "Add it anyway" })).toBeNull();
    expect(location.hash).toBe(addHref());
  });
});

describe("a new one", () => {
  it("is made where it was asked for, and not on GitHub", async () => {
    await start();
    await fresh();
    expect(sheet().getByRole("button", { name: "Make the project" })).toHaveProperty("disabled", true);
    call(" sundial ");
    fireEvent.click(sheet().getByRole("radio", { name: "attic" }));
    expect(sheet().getByRole("checkbox")).toHaveProperty("checked", false);
    await tap("Make the project");
    expect(posted).toEqual([{ path: "projects", body: { id: ID, name: "sundial", root: "r-90000002" } }]);
  });

  it("goes to GitHub only after one more tap", async () => {
    await start();
    await fresh();
    call("sundial");
    fireEvent.click(sheet().getByRole("checkbox", { name: "Also on GitHub, private" }));
    await tap("Make the project");
    expect(posted).toEqual([]);
    expect(sheet().getByRole("alert").textContent).toBe("Makes a private repo on GitHub under your account.");
    await tap("Not yet");
    expect(posted).toEqual([]);
    await tap("Make the project");
    await tap("Make both");
    expect(posted).toEqual([{ path: "projects", body: { id: ID, name: "sundial", root: "r-90000001", github: true } }]);
  });

  it("does not speak of GitHub where the PC has no way to it", async () => {
    found = { ...projectFolders, github: false, roots: projectFolders.roots.slice(0, 1) };
    await start();
    await fresh();
    expect(sheet().queryByRole("checkbox")).toBeNull();
    expect(sheet().queryByRole("radio")).toBeNull();
  });

  it("that may have been made is tried again as the same tap, and another name is another", async () => {
    delete answers.projects;
    await start();
    await fresh();
    call("sundial");
    await tap("Make the project");
    await tap("Make the project");
    call("gnomon");
    await tap("Make the project");
    const [one, two, three] = posted.map(({ body }) => body.id);
    expect(two).toBe(one);
    expect(three).not.toBe(one);
  });

  it("has nowhere to go without a place for projects", async () => {
    found = { roots: [], folders: [], github: true };
    await start();
    expect(main().queryByRole("button", { name: /empty folder/ })).toBeNull();
    expect(screen.getByRole("main").textContent).toContain("The bot knows no place for projects yet");
  });
});

describe("on its own page", () => {
  const SETTINGS = "repos/tide-tables/settings";
  const about = (more: Partial<NonNullable<RepoResponse["about"]>> | null, repo: Partial<RepoResponse["repo"]> = {}) =>
    (page = { ...page, repo: { ...page.repo, ...repo }, about: more && { by_hand: false, can_hide: true, ...more } });
  const open = async () => {
    await start(repoHref("tide-tables"));
    await push(main().getByRole("button", { name: /^About this project/ }));
  };
  beforeEach(() => void (answers[SETTINGS] = () => [200, { done: true }]));

  it("a project is hidden at once, and one tap brings it back", async () => {
    about({});
    await open();
    expect(screen.getByRole("main").textContent).toContain("Out of sight until work starts in it. Nothing is deleted.");
    await push(main().getByRole("button", { name: "Hide this project" }));
    await push(screen.getByRole("button", { name: "Undo" }));
    expect(posted).toEqual([{ path: SETTINGS, body: { hidden: true } }, { path: SETTINGS, body: { hidden: false } }]);
  });

  it("a hidden one can be brought back", async () => {
    about({}, { hidden: true });
    await open();
    await push(main().getByRole("button", { name: "Bring it back" }));
    expect(posted).toEqual([{ path: SETTINGS, body: { hidden: false } }]);
  });

  it("the bot's own can't be hidden, and says why", async () => {
    about({ can_hide: false });
    await open();
    expect(main().queryByRole("button", { name: "Hide this project" })).toBeNull();
    expect(screen.getByRole("main").textContent).toContain("so it can't be hidden");
  });

  it("the description is written, and an empty one goes back to the automatic one", async () => {
    about({ by_hand: true }, { description: "When the water is high" });
    await open();
    await push(main().getByRole("button", { name: "Change the description" }));
    const text = sheet().getByLabelText<HTMLInputElement>("Description");
    expect(text.value).toBe("When the water is high");
    fireEvent.change(text, { target: { value: "  When it  is low " } });
    await tap("Save");
    await push(main().getByRole("button", { name: "Change the description" }));
    fireEvent.change(sheet().getByLabelText("Description"), { target: { value: " " } });
    await tap("Save");
    expect(posted.map(({ body }) => body)).toEqual([{ description: "When it is low" }, { description: "" }]);
  });

  it("a refused description stays in the field with why", async () => {
    about({});
    answers[SETTINGS] = () => no(400, "bad_request", "That looks like a key.");
    await open();
    expect(screen.getByRole("main").textContent).toContain("The description comes from the project itself.");
    await push(main().getByRole("button", { name: "Write a description" }));
    fireEvent.change(sheet().getByLabelText("Description"), { target: { value: "An invented one" } });
    await tap("Save");
    expect(sheet().getByRole("alert").textContent).toBe("That looks like a key.");
    expect(sheet().getByLabelText<HTMLInputElement>("Description").value).toBe("An invented one");
  });

  it("a project the bot let go has nothing to set", async () => {
    about(null);
    await start(repoHref("tide-tables"));
    expect(main().queryByRole("button", { name: /^About this project/ })).toBeNull();
  });
});
