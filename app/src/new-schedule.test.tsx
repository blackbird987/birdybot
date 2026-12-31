// @vitest-environment-options { "url": "https://bot.example.ts.net:8443/" }
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { botSettings } from "../fixtures/bot-settings";
import { NOW } from "../fixtures/build";
import { busyHome } from "../fixtures/home";
import { App } from "./app";
import { createClient } from "./lib/client";
import { DataContext } from "./lib/data";
import { createDevice, LoginContext } from "./lib/login";
import { newScheduleHref, settingsHref } from "./lib/router";
import { whenText } from "./lib/schedules";

/** The form for something the bot does by the clock, against a scripted server. */

window.scrollTo = vi.fn() as typeof window.scrollTo;

let posted: { path: string; body: Record<string, unknown> }[];
let answer: () => [number, unknown];

beforeEach(async () => {
  localStorage.clear();
  localStorage.setItem("own-app:device", "a-token-of-an-invented-phone");
  posted = [];
  answer = () => [200, botSettings];
  vi.stubGlobal("fetch", async (url: URL, init?: RequestInit) => {
    const path = url.href.slice(new URL("api/v1/", document.baseURI).href.length);
    const say = (status: number, body: unknown) =>
      new Response(JSON.stringify(body), { status, headers: { Date: new Date(NOW * 1000).toUTCString() } });
    if (init?.method === "POST") {
      posted.push({ path, body: JSON.parse(String(init.body)) as Record<string, unknown> });
      return say(...answer());
    }
    if (path === "settings") return say(200, botSettings);
    if (path.startsWith("home")) return say(200, busyHome);
    return say(404, { error: { code: "not_found", message: "There is no such thing." } });
  });
  history.replaceState(null, "", newScheduleHref());
  const { data, login } = createClient(createDevice());
  render(
    <LoginContext value={login}>
      <DataContext value={data}>
        <App />
      </DataContext>
    </LoginContext>,
  );
  await screen.findByLabelText("Project");
});
afterEach(() => void vi.unstubAllGlobals());

const main = () => within(screen.getByRole("main"));
const fill = (label: string, value: string) => fireEvent.change(main().getByLabelText(label), { target: { value } });
const tap = (name: string) => fireEvent.click(main().getByRole("button", { name }));
const sentence = () => main().getByRole("status").textContent;
const add = () => main().getByRole<HTMLButtonElement>("button", { name: "Add this schedule" });

describe("adding a schedule", () => {
  it("reads back in one sentence what it will do, before it is kept", async () => {
    expect(add().disabled).toBe(true);
    fill("Project", "harbor");
    expect(sentence()).toBe("");
    fill("What has to happen", "  Look at the berths of today  ");
    expect(sentence()).toBe("Every day at 08:00 in harbor. It may read, not change files.");
    fireEvent.click(main().getByRole("switch", { name: "It may change files" }));
    tap("Saturday");
    tap("Sunday");
    fill("Time", "07:15");
    expect(sentence()).toBe("Every weekday at 07:15 in harbor. It may change files.");
    await act(async () => void fireEvent.click(add()));
    expect(posted).toEqual([
      {
        path: "settings/schedules",
        body: {
          id: expect.any(String), repo: "harbor", text: "Look at the berths of today", change_files: true,
          when: { at: "07:15", days: ["mon", "tue", "wed", "thu", "fri"] },
        },
      },
    ]);
    await waitFor(() => expect(window.location.hash).toBe(settingsHref()));
    expect(screen.getByText("Added. Every weekday at 07:15")).toBeTruthy();
  });

  it("takes a number of hours or one moment as well, and nothing that is not one", () => {
    fill("Project", "harbor");
    fill("What has to happen", "Look");
    tap("Every few hours");
    expect(sentence()).toMatch(/^Every 6 hours in harbor\./);
    for (const wrong of ["0", "169", "1.5", ""]) {
      fireEvent.change(main().getByRole("spinbutton"), { target: { value: wrong } });
      expect(add().disabled).toBe(true);
    }
    tap("Once");
    expect(add().disabled).toBe(true);
    fill("Day and time", "2027-03-02T14:30");
    expect(sentence()).toMatch(/^Once, on Tuesday 2 March at 14:30 in harbor\./);
  });

  it("wants at least one day", () => {
    fill("Project", "harbor");
    fill("What has to happen", "Look");
    for (const day of ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]) tap(day);
    expect(main().getByText("Pick at least one day.")).toBeTruthy();
    expect(add().disabled).toBe(true);
  });

  it("keeps what was written when it was refused", async () => {
    answer = () => [400, { error: { code: "bad_request", message: "That looks like it has a key or a password in it, so nothing was kept of it." } }];
    fill("Project", "harbor");
    fill("What has to happen", "Look with this key");
    await act(async () => void fireEvent.click(add()));
    expect(main().getByRole("alert").textContent).toContain("so nothing was kept of it");
    expect(main().getByLabelText<HTMLTextAreaElement>("What has to happen").value).toBe("Look with this key");
    fill("What has to happen", "Look");
    expect(main().queryByRole("alert")).toBeNull();
  });

  it("is the same tap once more when no answer came, and another one when it was changed", async () => {
    answer = () => { throw new TypeError("Failed to fetch"); };
    fill("Project", "harbor");
    fill("What has to happen", "Look");
    await act(async () => void fireEvent.click(add()));
    await act(async () => void fireEvent.click(add()));
    fill("What has to happen", "Look twice");
    await act(async () => void fireEvent.click(add()));
    const [a, b, c] = posted.map(({ body }) => body.id);
    expect(b).toBe(a);
    expect(c).not.toBe(a);
  });
});

describe("in words", () => {
  it.each([
    [{ at: "08:00", days: ["sat", "sun"] }, "Every Saturday and Sunday at 08:00"],
    [{ at: "08:00", days: ["wed"] }, "Every Wednesday at 08:00"],
    [{ at: "08:00", days: ["fri", "mon", "wed"] }, "Every Mon, Wed and Fri at 08:00"],
    [{ every_secs: 3600 }, "Every hour"],
    [{ every_secs: 86400 }, "Every 24 hours"],
    [{ every_secs: 3 * 86400 }, "Every 3 days"],
    [{ once: "" }, "Once"],
  ] as const)("%j", (when, text) => expect(whenText(when as Parameters<typeof whenText>[0])).toBe(text));
});
