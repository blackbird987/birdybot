import { createContext, use, useSyncExternalStore } from "react";
import type {
  AccountAction, AccountsResponse, AddProjectRequest, AddProjectResponse, BotSettings, BrakeRequest, ChosenSettings, CloseResponse, CodeResponse, ForgetResponse, ItemAction, KnownDevice, NewScheduleRequest, ProjectRequest, ProjectResponse, PushRequest, PushTestResponse, PutOffResponse, QuietRequest, ScheduleRequest,
  SentResponse, SessionAction, StartResponse, ToClose, UndoCloseResponse,
} from "../../contract";
import type { Moment } from "./later";
import type { Outbox } from "./outbox";
import { Unsendable } from "./refused";
import { shellOf } from "./shell";

/*
 * What lets this device in: a token the server gives once, in return for a
 * code from another device or from the bot. It is in localStorage and not in a
 * cookie, because a cookie goes to every port of a machine and other things are
 * served there.
 */

const KEY = "own-app:device";

export interface Device {
  token(): string | null;
  keep(token: string): void;
  /** Only while it is still the one in use: an old request can be refused late. */
  drop(token: string): void;
  subscribe(listener: () => void): () => void;
}

export function createDevice(): Device {
  const read = () => {
    try {
      return localStorage.getItem(KEY);
    } catch {
      return null;
    }
  };
  // Also in here, for a browser that keeps nothing.
  let token = read();
  const listeners = new Set<() => void>();
  const change = (next: string | null) => {
    token = next;
    for (const listener of listeners) listener();
  };
  const store = (next: string | null) => {
    try {
      if (next === null) localStorage.removeItem(KEY);
      else localStorage.setItem(KEY, next);
    } catch {
      // Then it lasts as long as this page does.
    }
    change(next);
  };
  // Another tab was connected, or is no longer.
  window.addEventListener("storage", (event) => {
    if (event.key === KEY || event.key === null) change(read());
  });
  return {
    token: () => token,
    keep: store,
    drop: (refused) => {
      if (refused === token) store(null);
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
  };
}

/** With sample data everything is there to be seen, and nothing happens. */
export const onlySample = (): Promise<never> => Promise.reject(new Unsendable("This is sample data, so nothing happens."));

/** One thing to do to a session. */
export interface Doing {
  action: SessionAction;
  /** What the bot offered it for. */
  target: string;
  /** To branch from an answer that is not the last one: its message. */
  from?: string | null;
}

export interface Login {
  device: Device;
  /** Hands in a code. Rejects when it is not taken, see `Refused` in refused.ts. */
  pair(code: string): Promise<void>;
  /** Makes a code for one more device. Rejects like `pair`. */
  addDevice(): Promise<CodeResponse>;
  /**
   * Takes a device's way in away, and with `withAdded` that of every one it
   * let in. This one itself is then logged out here too. Says how many went,
   * and which schedules of theirs go on.
   */
  forget(device: KnownDevice, withAdded: boolean): Promise<ForgetResponse>;
  /** What this browser needs to make an address for notifications of this bot. */
  pushKey(): Promise<string>;
  /** Has the bot send them to that address, for this device and no other one. Rejects like `pair`. */
  setPush(address: PushRequest): Promise<void>;
  /** No more of them to this device. Rejects like `pair`. */
  endPush(): Promise<void>;
  /** One to this device, at the address it has now. Rejects like `pair`, with `stale` when the bot has another one. */
  testPush(endpoint: string): Promise<PushTestResponse>;
  /** Does one thing about a Claude account, and says how they all are then. Rejects like `pair`. */
  aboutAccount(account: string, action: AccountAction): Promise<AccountsResponse>;
  /** Hands in the code of a login that waits for one. It opens the account, so nothing here may keep it. Rejects like `pair`. */
  signInCode(signIn: string, code: string): Promise<AccountsResponse>;
  /** Ends a login that goes on. Rejects like `pair`. */
  stopSignIn(signIn: string): Promise<AccountsResponse>;
  /** Starts the bot again at a quiet moment, and says how its settings are then. `id` and rejecting like with `pick`. */
  restart(id: string): Promise<BotSettings>;
  /** Sets quiet hours, and says how all settings are then. Rejects like `pair`. */
  setQuiet(to: QuietRequest): Promise<BotSettings>;
  /** The same for how much of the week is kept. */
  setBrake(to: BrakeRequest): Promise<BotSettings>;
  /** Has the bot do something by the clock. Rejects like `pair`. */
  addSchedule(wanted: NewScheduleRequest): Promise<BotSettings>;
  /** Does one thing about a schedule. Rejects like `pair`, with `stale` when it is gone. */
  onSchedule(schedule: string, what: ScheduleRequest): Promise<BotSettings>;
  /** Makes a project of a folder, or a new one. Rejects like `pair`, with `similar` when it looks like another one. */
  addProject(wanted: AddProjectRequest): Promise<AddProjectResponse>;
  /** Sets one thing about a project. Rejects like `pair`. */
  setProject(name: string, what: ProjectRequest): Promise<ProjectResponse>;
  /** What you write to a session goes through here, and what starts one. */
  outbox: Outbox;
  /** Answers an open question. `id` is from `newId`, and stays the same for another try. Rejects like `pair`. */
  pick(threadId: string, id: string, button: string): Promise<SentResponse>;
  /** Does what `ThreadResponse.actions` offered. `id` and rejecting like with `pick`. */
  act(threadId: string, id: string, doing: Doing): Promise<StartResponse>;
  /** The same for what waits and is not a session. `stamp`: what it said about the command it showed. */
  actOn(key: string, id: string, action: ItemAction, stamp: string | null): Promise<SentResponse>;
  /** Closes these sessions as one tap. What stays open is in the answer. `id` and rejecting like with `pick`. */
  close(id: string, sessions: ToClose[]): Promise<CloseResponse>;
  /** Takes the close with that id back. Rejects when it is too late. */
  undoClose(id: string): Promise<UndoCloseResponse>;
  /** Puts sessions off, or takes that back, as one tap. `id` and rejecting like with `pick`, and what stays is in the answer. */
  putOff(id: string, threadIds: readonly string[], to: Moment): Promise<PutOffResponse>;
  /** For what comes next in a session, null for the default. `id` and rejecting like with `pick`. */
  set(threadId: string, id: string, settings: ChosenSettings): Promise<SentResponse>;
  /** Gives a session a name of the owner's, one line. `id` and rejecting like with `pick`. */
  rename(threadId: string, id: string, name: string): Promise<SentResponse>;
  /** Keeps a session at hand in the app, or not any more. `id` and rejecting like with `pick`. */
  pin(threadId: string, id: string, pinned: boolean): Promise<SentResponse>;
}

/** Null where there is nothing to log in to or to send to, like with sample data. */
export const LoginContext = createContext<Login | null>(null);

const never = () => () => {};

export function usePaired(): boolean {
  const device = use(LoginContext)?.device;
  return useSyncExternalStore(device?.subscribe ?? never, () => !device || device.token() !== null);
}

/**
 * What `read` gives, kept up to date. It has to be the same thing again while
 * nothing changed. `none` where nothing can be sent.
 */
export function useOutbox<T>(read: (outbox: Outbox) => T, none: T): T {
  const outbox = use(LoginContext)?.outbox;
  return useSyncExternalStore(outbox?.subscribe ?? never, () => (outbox ? read(outbox) : none));
}

/** What the list of devices calls this one. */
export function deviceName(agent: string): string {
  const shell = shellOf(agent);
  if (shell) return shell.on === "android" ? "Android app" : "Linux app";
  const kinds: [RegExp, string][] = [
    [/iPhone/, "iPhone"], [/iPad/, "iPad"], [/Android/, "Android"], [/Windows/, "Windows"],
    [/Macintosh/, "Mac"], [/CrOS/, "Chromebook"], [/Linux/, "Linux"],
  ];
  const browsers: [RegExp, string][] = [
    [/Firefox|FxiOS/, "Firefox"], [/Edg/, "Edge"], [/SamsungBrowser/, "Samsung"], [/OPR/, "Opera"],
    [/Chrome|CriOS/, "Chrome"], [/Safari/, "Safari"],
  ];
  const find = (all: [RegExp, string][]) => all.find(([pattern]) => pattern.test(agent))?.[1];
  return [find(kinds) ?? "Device", find(browsers)].filter(Boolean).join(" ");
}
