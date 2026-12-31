import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fakeId } from "../../fixtures/build";
import type { SentResponse } from "../../contract";
import { createOutbox, GOES, goesByItself, isLate, LATE, needsYes, type Outbox, type Outgoing, problemOf } from "./outbox";
import { Refused, UNKNOWN } from "./refused";

const TO = fakeId(401);
const OTHER = fakeId(402);
const ABOUT = { title: "The tide chart", repo: "tidebook" };
const MINUTE = 60_000;
type Answer = SentResponse & { thread_id?: string };
const sent: Answer = { state: "sent", at: 5, question: null };

/** The bot: it takes an id once, and says again what became of it. */
let bot: {
  up: boolean;
  /** It takes this many messages without anybody hearing that it did. */
  loses: number;
  known: Map<string, Answer | Promise<Answer>>;
  /** What it began with, in order. */
  ran: (Outgoing & { to: string })[];
  /** Every request, also those that did not get there. */
  asked: string[];
  reply: (message: Outgoing) => Answer | Promise<Answer>;
};
const nobody = () => new TypeError("Failed to fetch");

function tab(): Outbox {
  return createOutbox(
    async (to, message) => {
      bot.asked.push(`say ${message.text}`);
      if (!bot.up) throw nobody();
      const { id } = message;
      if (!bot.known.has(id)) {
        const answer = bot.reply(message);
        // There before anything is waited for, so a second one finds the first.
        bot.known.set(id, answer);
        try {
          await answer;
        } catch (error) {
          bot.known.delete(id);
          throw error;
        }
        bot.ran.push({ to, ...message });
      }
      if (bot.loses > 0) {
        bot.loses -= 1;
        throw nobody();
      }
      return bot.known.get(id)!;
    },
    async (id) => {
      bot.asked.push("find");
      if (!bot.up) throw nobody();
      return bot.known.get(id) ?? null;
    },
    async () => sent,
  );
}

const rest = (ms = 0) => vi.advanceTimersByTimeAsync(ms);
const online = async () => {
  window.dispatchEvent(new Event("online"));
  await rest();
};
/** The other tabs hear of a change this way. A window does not hear itself. */
const heard = () => window.dispatchEvent(new StorageEvent("storage", { key: null }));
const ran = () => bot.ran.map(({ text }) => text);
const states = (box: Outbox, to = TO) => {
  heard();
  return box.of(to).map(({ text, state }) => `${text} ${state}`);
};

let clean: (() => void)[];
/** Ends every tab without a word: nothing of it hears or does anything after this. */
const stop = () => clean.splice(0).forEach((one) => one());
beforeEach(() => {
  localStorage.clear();
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-06-01T10:00:00Z"));
  bot = { up: true, loses: 0, known: new Map(), ran: [], asked: [], reply: () => sent };
  // A tab of one test may not hear what happens in the next.
  clean = [];
  for (const target of [window, document]) {
    const add = target.addEventListener.bind(target);
    vi.spyOn(target, "addEventListener").mockImplementation((name: string, listener: EventListenerOrEventListenerObject | null) => {
      if (!listener) return;
      add(name, listener);
      clean.push(() => target.removeEventListener(name, listener));
    });
  }
  const every = window.setInterval.bind(window);
  vi.spyOn(window, "setInterval").mockImplementation(((work: () => void, ms: number) => {
    const timer = every(work, ms);
    clean.push(() => window.clearInterval(timer));
    return timer;
  }) as typeof window.setInterval);
});
afterEach(() => {
  stop();
  vi.restoreAllMocks();
  vi.useRealTimers();
  Reflect.deleteProperty(navigator, "locks");
});

/** Written while there is no bot. */
async function written(box: Outbox, ...texts: string[]) {
  bot.up = false;
  for (const text of texts) await box.send(TO, ABOUT, text);
  bot.asked = [];
}

describe("a message without a connection", () => {
  it("goes by itself, once, and first asks whether it did arrive", async () => {
    const box = tab();
    await written(box, "Go on");
    expect(problemOf(box.of(TO)[0]!)).toBe(GOES);
    bot.up = true;
    await online();
    expect(bot.asked.at(-1)).toBe("say Go on");
    expect(bot.asked).toContain("find");
    await online();
    await box.check();
    expect(ran()).toEqual(["Go on"]);
    expect(states(box)).toEqual(["Go on sent"]);
  });

  it("goes when the app is looked at again", async () => {
    const box = tab();
    await written(box, "Go on");
    bot.up = true;
    document.dispatchEvent(new Event("visibilitychange"));
    await rest();
    expect(ran()).toEqual(["Go on"]);
  });

  it("does not go again when only the answer was lost", async () => {
    const box = tab();
    bot.loses = 1;
    await box.send(TO, ABOUT, "Go on");
    expect(states(box)).toEqual(["Go on failed"]);
    await online();
    expect(bot.asked.filter((one) => one.startsWith("say"))).toHaveLength(1);
    expect(ran()).toEqual(["Go on"]);
    expect(states(box)).toEqual(["Go on sent"]);
  });

  it("goes after the page was closed, also when that was in the middle of sending", async () => {
    let answer: (it: Answer) => void = () => {};
    bot.reply = () => new Promise((done) => (answer = done));
    void tab().send(TO, ABOUT, "Go on");
    await rest();
    window.dispatchEvent(new Event("pagehide"));
    stop();
    // It was not taken: the bot went down with it.
    bot.known.clear();
    bot.reply = () => sent;
    const next = tab();
    expect(states(next)).toEqual(["Go on failed"]);
    await next.goOn();
    expect(ran()).toEqual(["Go on"]);
    answer(sent);
  });

  it("asks nothing while there is nothing to send, and one thing while the bot is away", async () => {
    const box = tab();
    await online();
    expect(bot.asked).toEqual([]);
    await written(box, "One", "Two");
    await online();
    expect(bot.asked).toEqual(["find"]);
  });

  it("tries less and less often when the bot answers but this does not get through", async () => {
    const box = tab();
    bot.reply = () => Promise.reject(nobody());
    await box.send(TO, ABOUT, "Go on");
    bot.asked = [];
    for (let at = 0; at < 10 * MINUTE; at += 5_000) {
      await box.goOn();
      await rest(5_000);
    }
    const tries = bot.asked.filter((one) => one.startsWith("say")).length;
    expect(tries).toBeGreaterThan(3);
    expect(tries).toBeLessThan(9);
    // A new connection is a reason to try at once.
    bot.reply = () => sent;
    await online();
    expect(ran()).toEqual(["Go on"]);
  });
});

describe("what needs you", () => {
  it.each<[string, () => Answer, string]>([
    ["refused", () => { throw new Refused(503, "unavailable", "The bot can't take messages right now.", null); }, "failed"],
    ["held", () => ({ state: "held", at: null, question: { hold: "h-1", text: "Is this a key?", choices: ["secret", "not_secret"] } }), "held"],
  ])("does not go by itself when it was %s, and holds up nothing", async (_, reply, state) => {
    const box = tab();
    bot.reply = ({ text }) => (text === "First" ? reply() : sent);
    await box.send(TO, ABOUT, "First");
    await written(box, "Second");
    bot.up = true;
    await online();
    await online();
    expect(states(box)).toEqual([`First ${state}`, "Second sent"]);
    expect(goesByItself(box.of(TO)[0]!)).toBe(false);
    expect(ran().filter((text) => text === "Second")).toHaveLength(1);
    // Every message was said once: what the bot said no to was not said again.
    expect(bot.asked.filter((one) => one === "say First")).toHaveLength(0);
  });

  it("asks after an hour, and goes when you say so", async () => {
    const box = tab();
    await written(box, "Go on");
    await rest(59 * MINUTE);
    expect(goesByItself(box.of(TO)[0]!)).toBe(true);
    await rest(2 * MINUTE);
    bot.up = true;
    await online();
    await box.check();
    expect(ran()).toEqual([]);
    const [message] = box.of(TO);
    expect([problemOf(message!), needsYes(message!), isLate(message!)]).toEqual([LATE, true, true]);
    await box.retry(TO, message!.id);
    expect(ran()).toEqual(["Go on"]);
  });

  it("finds out that an old one did arrive, without asking you", async () => {
    const box = tab();
    bot.loses = 1;
    await box.send(TO, ABOUT, "Go on");
    bot.up = false;
    await rest(90 * MINUTE);
    bot.up = true;
    await box.check();
    expect(states(box)).toEqual([]);
    expect(ran()).toEqual(["Go on"]);
  });

  it("asks when the clock went back, because then nobody knows how old it is", async () => {
    const box = tab();
    await written(box, "Go on");
    vi.setSystemTime(Date.now() - 10 * MINUTE);
    bot.up = true;
    await online();
    expect(ran()).toEqual([]);
    heard();
    expect(problemOf(box.of(TO)[0]!)).toBe(LATE);
  });
});

describe("the order in a conversation", () => {
  it("is the one you wrote them in, and a new one waits for those before it", async () => {
    const box = tab();
    await written(box, "One", "Two");
    bot.up = true;
    await box.send(TO, ABOUT, "Three");
    expect(ran()).toEqual(["One", "Two", "Three"]);
  });

  it("holds up no other conversation", async () => {
    const box = tab();
    bot.reply = ({ text }) => (text === "Stuck" ? Promise.reject(nobody()) : sent);
    await box.send(TO, ABOUT, "Stuck");
    await box.send(TO, ABOUT, "After it");
    await box.send(OTHER, ABOUT, "Elsewhere");
    await online();
    expect(ran()).toEqual(["Elsewhere"]);
    expect(states(box)).toEqual(["Stuck failed", "After it failed"]);
  });

  it("does not make a new one wait that interrupts", async () => {
    const box = tab();
    bot.reply = ({ text }) => (text === "Stuck" ? Promise.reject(nobody()) : sent);
    void box.send(TO, ABOUT, "Stuck");
    await box.send(TO, ABOUT, "Stop", { interrupt: true });
    expect(ran()).toContain("Stop");
  });

  it("interrupts nothing when it goes by itself", async () => {
    const box = tab();
    bot.up = false;
    await box.send(TO, ABOUT, "Stop", { interrupt: true });
    bot.up = true;
    await online();
    expect(bot.ran).toMatchObject([{ text: "Stop", interrupt: false }]);
  });

  it("sends a change to a waiting message only as that change", async () => {
    const box = tab();
    bot.up = false;
    await box.reword(TO, ABOUT, { message: "w-1", revision: 3 }, "Better words");
    bot.up = true;
    bot.reply = () => { throw new Refused(409, "stale", "This message is not waiting any more.", null); };
    await online();
    expect(bot.ran).toEqual([]);
    expect(box.of(TO)).toMatchObject([{ state: "failed", rewords: { message: "w-1", revision: 3 } }]);
    expect(goesByItself(box.of(TO)[0]!)).toBe(false);
  });
});

describe("a session that starts", () => {
  it("starts by itself, and says once which one it is", async () => {
    const box = tab();
    const start = "#/new/tidebook";
    bot.up = false;
    await box.send(start, ABOUT, "Draw the tides");
    const { id } = box.of(start)[0]!;
    bot.up = true;
    bot.reply = () => ({ ...sent, thread_id: OTHER });
    await online();
    expect(ran()).toEqual(["Draw the tides"]);
    expect(box.startedBy(id)).toBe(OTHER);
    expect(box.startedBy(id)).toBeNull();
    expect(states(box, start)).toEqual([]);
  });
});

describe("two tabs", () => {
  /** What a browser on https has. `die` is a tab that ends without a word. */
  function locks() {
    const held = new Map<string, () => void>();
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: {
        request: async (name: string, _: unknown, work: (lock: object | null) => Promise<unknown> | undefined) => {
          if (held.has(name)) return work(null);
          const gone = new Promise<void>((end) => held.set(name, end));
          await Promise.race([work({ name }), gone]);
          held.delete(name);
        },
        query: async () => ({ held: [...held.keys()].map((name) => ({ name })) }),
      },
    });
    return { die: () => held.forEach((end) => end()) };
  }

  it.each([["with locks", true], ["without", false]])("send it once between them, %s", async (_, has) => {
    if (has) locks();
    const [one, two] = [tab(), tab()];
    await written(one, "Go on");
    heard();
    bot.up = true;
    await online();
    await Promise.all([one.goOn(), two.goOn()]);
    expect(ran()).toEqual(["Go on"]);
    expect(states(two)).toEqual(["Go on sent"]);
    if (has) expect(bot.asked.filter((it) => it.startsWith("say"))).toHaveLength(1);
  });

  it("leaves alone what the other one is sending", async () => {
    const one = tab();
    let answer: (it: Answer) => void = () => {};
    bot.reply = () => new Promise((done) => (answer = done));
    const going = one.send(TO, ABOUT, "A long recording");
    await rest();
    const two = tab();
    // Longer than a lease: the one that sends keeps saying so.
    await rest(4 * MINUTE);
    await two.goOn();
    expect(states(two)).toEqual(["A long recording sending"]);
    expect(bot.asked.filter((it) => it.startsWith("say"))).toHaveLength(1);
    answer(sent);
    await going;
    expect(states(two)).toEqual(["A long recording sent"]);
  });

  it("takes over from one that died, at once where the browser can tell", async () => {
    const { die } = locks();
    bot.reply = () => new Promise(() => {});
    void tab().send(TO, ABOUT, "Go on");
    await rest();
    stop();
    die();
    bot.known.clear();
    bot.reply = () => sent;
    await rest(6_000);
    const next = tab();
    expect(states(next)).toEqual(["Go on sending"]);
    await next.goOn();
    expect(ran()).toEqual(["Go on"]);
  });

  it("takes over from one that died after its lease, where the browser can't", async () => {
    bot.reply = () => new Promise(() => {});
    void tab().send(TO, ABOUT, "Go on");
    await rest();
    stop();
    bot.known.clear();
    bot.reply = () => sent;
    const next = tab();
    await rest(60_000);
    await next.goOn();
    expect(ran()).toEqual([]);
    await rest(31_000);
    await next.goOn();
    expect(ran()).toEqual(["Go on"]);
  });
});

it("keeps to what an older tab understands", async () => {
  const box = tab();
  await written(box, "Go on");
  const [kept] = JSON.parse(localStorage.getItem(`own-app:unsent:${TO}`)!) as Record<string, unknown>[];
  expect(kept).toMatchObject({ state: "failed", problem: UNKNOWN, text: "Go on" });
});
