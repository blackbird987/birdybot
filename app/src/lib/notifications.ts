import { useEffect, useRef, useState } from "react";
import type { Pings, PushRequest, PushTestResponse } from "../../contract";
import { askAgain } from "./data";
import type { Device, Login } from "./login";
import { Refused, Unsendable } from "./refused";
import { takeAllAway } from "./shown";
import { type Arrival, arrivalOf, dropKept, mayHaveWorker } from "./worker";

/*
 * Notifications on this device. Whether they are on is read from the browser
 * each time and never remembered: the owner can take the permission away, and a
 * browser can drop its address, both without a word to this page.
 */

/** The last test that was sent, so it is still there after a reload. */
const KEY = "own-app:test";
/** From here on it takes longer than it should, in seconds. */
export const LATE = 30;

/** Unix seconds by the clock of this device, the one the worker uses too. */
const clock = () => Date.now() / 1000;

/** The same one again when it is there already, and a newer one when the bot has that. */
const register = () =>
  navigator.serviceWorker.register(new URL("worker.js", document.baseURI), { updateViaCache: "none" });

const addressHere = async (): Promise<PushSubscription | null> => {
  const worker = await navigator.serviceWorker.getRegistration(document.baseURI);
  return (await worker?.pushManager?.getSubscription()) ?? null;
};
const dropAddress = async (): Promise<void> => {
  await (await addressHere())?.unsubscribe();
};

const arrived = new Set<() => void>();

/**
 * Starts the worker, also while notifications are off: the share menu of the
 * phone needs it as well. Once, at the start of the app.
 */
export function startWorker(device: Device): void {
  if (!mayHaveWorker()) return;
  navigator.serviceWorker.addEventListener("message", ({ data }: MessageEvent<{ kind?: unknown; to?: unknown } | null>) => {
    if (data?.kind === "arrived") for (const look of arrived) look();
    // A notification was tapped. Only ever another page of this app.
    if (data?.kind === "open" && typeof data.to === "string" && data.to.startsWith("#/")) window.location.hash = data.to;
  });
  // Nothing of this login may stay on the device after it, whoever ended it.
  device.subscribe(() => {
    if (device.token() !== null) return;
    keepTest(null);
    void Promise.allSettled([dropAddress(), dropKept(), takeAllAway()]);
  });
  // Without it only this part does not work, and turning it on says so.
  register().catch(() => {});
}

/** The last test, and what the push service said about it. */
export interface Test extends PushTestResponse {
  at: number;
}

function keepTest(test: Test | null): void {
  try {
    if (test === null) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, JSON.stringify(test));
  } catch {
    // Then it is gone after a reload.
  }
}
function keptTest(): Test | null {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? "null") as Test | null;
  } catch {
    return null;
  }
}

/** As in the address of a page: base64 with two other signs, and nothing at the end. */
const asText = (bytes: ArrayBuffer): string =>
  btoa(String.fromCharCode(...new Uint8Array(bytes))).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");

function asRequest(address: PushSubscription): PushRequest {
  const { endpoint, keys } = address.toJSON();
  return { endpoint: endpoint!, p256dh: keys!.p256dh!, auth: keys!.auth! };
}

/** A new address for this device. Right after a tap, and it can take half a minute. */
async function makeAddress(key: string): Promise<PushRequest> {
  let worker: ServiceWorkerRegistration;
  try {
    await register();
    worker = await navigator.serviceWorker.ready;
  } catch {
    throw new Unsendable("The part of the app that shows notifications did not start. Reload this page and try again.");
  }
  try {
    // One that was made for another key, or that the bot does not know.
    await dropAddress();
    return asRequest(await worker.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key }));
  } catch (error) {
    const why = (error as Error | null)?.message;
    throw new Unsendable(`This browser could not turn them on.${why ? ` It said: ${why}` : ""}`);
  }
}

/**
 * - `plain`: this page has no https, and then a browser has none of this.
 * - `unable`: this browser can't do it.
 * - `blocked`: the owner said no, and only the settings of the phone can change that.
 */
export type Standing = "looking" | "plain" | "unable" | "blocked" | "off" | "on";

interface Phone {
  permission: NotificationPermission;
  address: { endpoint: string; key: string | null } | null;
}
async function readPhone(): Promise<Phone> {
  const { permission } = Notification;
  const address = await addressHere().catch(() => null);
  const key = address?.options.applicationServerKey;
  return { permission, address: address && { endpoint: address.endpoint, key: key ? asText(key) : null } };
}

function standingOf(phone: Phone | null, key: string | null, botKnows: boolean): Standing {
  if (!window.isSecureContext) return "plain";
  if (!mayHaveWorker() || !("PushManager" in window) || !("Notification" in window)) return "unable";
  if (phone === null) return "looking";
  if (phone.permission === "denied") return "blocked";
  if (phone.permission !== "granted" || phone.address === null || !botKnows) return "off";
  if (key === null) return "looking";
  return phone.address.key === key ? "on" : "off";
}

export interface Notifications {
  standing: Standing;
  /** The key of the bot is there. Without it a tap can't lead to the question of the browser. */
  ready: boolean;
  /** What they are about, with what you just chose already in it. */
  pings: Pings;
  busy: "on" | "off" | "pings" | "test" | null;
  /** Why the last thing did not work. */
  problem: unknown;
  test: Test | null;
  arrival: Arrival | null;
  turnOn(): Promise<void>;
  turnOff(): Promise<void>;
  choose(pings: Pings): Promise<void>;
  sendTest(): Promise<void>;
}

/** `botSays`: whether the bot has an address of this device, and what it sends there. */
export function useNotifications(login: Login, { push: botSays, pings }: { push: boolean; pings: Pings }): Notifications {
  const [phone, setPhone] = useState<Phone | null>(null);
  const [key, setKey] = useState<string | null>(null);
  const [busy, setBusy] = useState<Notifications["busy"]>(null);
  const [problem, setProblem] = useState<unknown>(null);
  const [{ test, arrival }, setTest] = useState<{ test: Test | null; arrival: Arrival | null }>({ test: null, arrival: null });
  // The bot took the address, and the list of devices does not say so yet.
  const [saved, setSaved] = useState(false);
  if (saved && botSays) setSaved(false);
  const [chosen, setChosen] = useState<Pings | null>(null);
  if (chosen !== null && chosen === pings && busy === null) setChosen(null);

  const standing = standingOf(phone, key, botSays || saved);
  const able = standing !== "plain" && standing !== "unable";
  /** Counts the looks: only what the last one saw is true. */
  const looks = useRef(0);
  const look = async () => {
    const mine = ++looks.current;
    const last = keptTest();
    const [seen, came] = await Promise.all([readPhone(), last && arrivalOf(last.id)]);
    if (mine !== looks.current) return;
    setPhone(seen);
    setTest({ test: last, arrival: came });
  };

  useEffect(() => {
    if (!able) return;
    // Before the tap: some browsers only ask for permission right after one.
    const askKey = async () => {
      try {
        setKey(await login.pushKey());
        setProblem((before: unknown) => (before instanceof NoKey ? null : before));
      } catch (error) {
        setProblem(new NoKey(error));
      }
    };
    const lookAgain = () => void look();
    const onFront = () => {
      if (document.hidden) return;
      void askKey();
      lookAgain();
    };
    onFront();
    document.addEventListener("visibilitychange", onFront);
    window.addEventListener("focus", onFront);
    arrived.add(lookAgain);
    return () => {
      document.removeEventListener("visibilitychange", onFront);
      window.removeEventListener("focus", onFront);
      arrived.delete(lookAgain);
    };
  }, [login, able]);

  const waits = test?.outcome === "taken" && arrival === null ? test.at : null;
  useEffect(() => {
    if (waits === null) return;
    const left = waits + LATE - clock();
    if (left < 0) return;
    // Also draws the page again, which then says that it is late.
    const timer = window.setTimeout(() => void look(), left * 1000 + 100);
    return () => window.clearTimeout(timer);
  }, [waits]);

  const doing = async (what: NonNullable<Notifications["busy"]>, work: () => Promise<void>) => {
    if (busy !== null) return;
    setBusy(what);
    setProblem(null);
    if (what !== "pings") {
      keepTest(null);
      setTest({ test: null, arrival: null });
    }
    try {
      await work();
    } catch (error) {
      setProblem(error);
    }
    await look();
    setBusy(null);
  };
  /** The bot no longer sends anything there, so the browser needs a new address. */
  const isOver = async () => {
    await dropAddress().catch(() => {});
    setSaved(false);
    askAgain();
  };
  return {
    standing,
    ready: key !== null,
    pings: chosen ?? pings,
    busy,
    problem: problem instanceof NoKey ? problem.cause : problem,
    test,
    arrival,
    turnOn: () =>
      doing("on", async () => {
        const permission = await Notification.requestPermission();
        // Once it is denied the page says what to do.
        if (permission === "default") throw new Unsendable("You did not allow them yet, so they are still off.");
        if (permission !== "granted" || key === null) return;
        const address = await makeAddress(key);
        try {
          await login.setPush(address);
        } catch (error) {
          await dropAddress().catch(() => {});
          throw error;
        }
        setSaved(true);
        askAgain();
      }),
    turnOff: () =>
      doing("off", async () => {
        // The bot first: without an address here it would go on sending for a while.
        await login.endPush();
        await isOver();
      }),
    choose: (next) =>
      doing("pings", async () => {
        const address = await addressHere();
        if (!address) return;
        setChosen(next);
        try {
          await login.setPush({ ...asRequest(address), pings: next });
        } catch (error) {
          setChosen(null);
          throw error;
        }
        askAgain();
      }),
    sendTest: () =>
      doing("test", async () => {
        try {
          const test = await login.testPush(phone?.address?.endpoint ?? "");
          keepTest({ ...test, at: clock() });
          if (test.outcome === "gone") await isOver();
        } catch (error) {
          if (error instanceof Refused && error.code === "stale") await isOver();
          throw error;
        }
      }),
  };
}

/** The bot did not give its key. That goes by itself once it does. */
class NoKey extends Error {
  constructor(cause: unknown) {
    super("No key", { cause });
  }
}
