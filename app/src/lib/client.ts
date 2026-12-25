import type {
  ActionRequest, ArchivePage, ErrorResponse, FamilyPage, HomeResponse, LivePageResponse, LiveRowResponse, PairRequest, PairResponse,
  PickRequest, RepoResponse, SayRequest, SentResponse, SnoozeRequest, StartRequest, StartResponse, ThreadResponse,
} from "../../contract";
import type { AppData } from "./data";
import { type Device, deviceName, type Login } from "./login";
import { createOutbox } from "./outbox";
import { Refused } from "./refused";
import { parseRoute } from "./router";

/** A phone that changes networks leaves requests behind that never end. */
const TIMEOUT = 15_000;
/** The bot posts a message in Discord before it answers, and Discord can make it wait. */
const SEND_TIMEOUT = 30_000;
/**
 * With voice the clips have to get there first, and then be written out. The bot
 * gives up on either by itself and says why (UPLOAD_SECS in bot/app_server/web.py
 * and HEAR_SECS in inbox.py), so this has to be longer than both together.
 */
export const VOICE_TIMEOUT = 400_000;
/** Answers to keep, so the server can say that nothing changed. */
const KEEP = 24;
/** The Date header counts in whole seconds, so less than this is no difference. */
const CLOCK_SLACK = 2;

async function refusal(response: Response): Promise<Refused> {
  const body = (await response.json().catch(() => null)) as Partial<ErrorResponse> | null;
  const error = body?.error;
  return new Refused(response.status, error?.code ?? null, error?.message ?? null, error?.retry_after ?? null);
}

/** The bot this app came from. */
export function createClient(device: Device): { data: AppData; login: Login } {
  const known = new Map<string, { etag: string; value: unknown }>();
  /** What to add to this device's clock to have the server's. */
  let ahead = 0;

  async function ask(path: string, init: RequestInit, timeout = TIMEOUT): Promise<Response> {
    const response = await fetch(new URL(`api/v1/${path}`, document.baseURI), {
      ...init,
      cache: "no-store",
      credentials: "omit",
      signal: AbortSignal.timeout(timeout),
    });
    const date = Date.parse(response.headers.get("Date") ?? "") / 1000;
    const off = date - Date.now() / 1000;
    if (Math.abs(off - ahead) > CLOCK_SLACK) ahead = off;
    return response;
  }

  /** With this device's token. A token that is refused is dropped, and then the app asks for a code. */
  async function askAsDevice(path: string, { headers, ...init }: RequestInit, timeout?: number): Promise<Response> {
    const token = device.token();
    if (token === null) throw new Error("This device is not connected");
    const response = await ask(path, { ...init, headers: { ...headers, Authorization: `Bearer ${token}` } }, timeout);
    if (response.status === 401) {
      known.clear();
      device.drop(token);
    }
    return response;
  }

  /**
   * The same object again when nothing changed. Null when it does not exist.
   * `dated`: then it is a new one all the same, that says it still holds now.
   */
  async function get<T>(path: string, keep = false, dated = false): Promise<T | null> {
    const before = known.get(path);
    const response = await askAsDevice(path, before ? { headers: { "If-None-Match": before.etag } } : {});
    if (response.status === 304 && before) {
      const now = Date.parse(response.headers.get("Date") ?? "") / 1000;
      const { generated_at: was } = before.value as { generated_at: number };
      if (dated && now > was) before.value = { ...(before.value as T), generated_at: now };
      return before.value as T;
    }
    if (response.status === 404) {
      known.delete(path);
      return null;
    }
    if (!response.ok) throw await refusal(response);
    const value = (await response.json()) as T;
    const etag = response.headers.get("ETag");
    known.delete(path);
    if (keep && etag !== null) known.set(path, { etag, value });
    for (const oldest of known.keys()) {
      if (known.size <= KEEP) break;
      known.delete(oldest);
    }
    return value;
  }

  const post = (path: string, body: unknown, askWith: typeof ask, timeout?: number) =>
    askWith(
      path,
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
      timeout,
    );

  /** Asking again with the same id is safe, but only the owner does that. */
  async function tell<T extends SentResponse>(
    path: string,
    body: SayRequest | PickRequest | ActionRequest | SnoozeRequest | StartRequest,
  ): Promise<T> {
    const response = await post(path, body, askAsDevice, SEND_TIMEOUT);
    if (!response.ok) throw await refusal(response);
    return (await response.json()) as T;
  }

  /** The words and then the clips. The id is in the address, so the bot can answer before it has read them. */
  async function speak(threadId: string, id: string, text: string, clips: readonly Blob[]): Promise<SentResponse> {
    const form = new FormData();
    // Not as a string: a form changes the line ends in those.
    if (text !== "") form.append("text", new Blob([text], { type: "text/plain" }));
    for (const clip of clips) form.append("clip", clip);
    const response = await askAsDevice(`threads/${threadId}/voice/${id}`, { method: "POST", body: form }, VOICE_TIMEOUT);
    if (!response.ok) throw await refusal(response);
    return (await response.json()) as SentResponse;
  }

  /** To a thread, or from an ask screen, see `Outbox`. Clips only go to a thread. */
  function say(to: string, id: string, text: string, clips: readonly Blob[]): Promise<SentResponse & { thread_id?: string }> {
    if (clips.length > 0) return speak(to, id, text, clips);
    const route = parseRoute(to);
    if (route.page !== "ask") return tell(`threads/${to}/messages`, { id, text });
    const about: StartRequest["about"] = route.about ? { kind: "row", ...route.about } : { kind: "page" };
    return tell<StartResponse>(`${repoPath(route.name)}/sessions`, { id, text, about });
  }

  const query = (values: Record<string, string | number | null | undefined>): string => {
    const params = new URLSearchParams();
    for (const [name, value] of Object.entries(values)) {
      if (value !== null && value !== undefined) params.set(name, String(value));
    }
    return params.size > 0 ? `?${params}` : "";
  };
  const repoPath = (name: string) => `repos/${encodeURIComponent(name)}`;

  return {
    data: {
      every: { page: 5_000, thread: 2_500 },
      now: () => Date.now() / 1000 + ahead,
      async home() {
        const home = await get<HomeResponse>("home", true, true);
        if (!home) throw new Error("There is no home");
        return home;
      },
      repo: (name) => get<RepoResponse>(repoPath(name), true, true),
      archive: (name, cursor) => get<ArchivePage>(`${repoPath(name)}/archive${query({ cursor })}`),
      livePage: (name) => get<LivePageResponse>(`${repoPath(name)}/live`, true),
      liveRow: (name, { card, row }) =>
        get<LiveRowResponse>(`${repoPath(name)}/live/${encodeURIComponent(card)}/${encodeURIComponent(row)}`, true),
      family: (parentId, { round, cursor }) =>
        get<FamilyPage>(`threads/${parentId}/family${query({ round: round === null ? "none" : round, cursor })}`),
      thread(id, request) {
        const { after, before, limit } = { after: undefined, before: undefined, ...request };
        const newest = after === undefined && before === undefined;
        return get<ThreadResponse>(`threads/${id}${query({ after, before, limit })}`, newest);
      },
    },
    login: {
      device,
      async pair(code) {
        const body: PairRequest = { code, name: deviceName(navigator.userAgent) };
        const response = await post("pair", body, ask);
        if (!response.ok) throw await refusal(response);
        const { token } = (await response.json()) as PairResponse;
        known.clear();
        device.keep(token);
      },
      outbox: createOutbox(say, (id) => get<StartResponse>(`sends/${id}`)),
      pick: (threadId, id, button) => tell(`threads/${threadId}/choice`, { id, button }),
      act: (threadId, id, action, instanceId) => tell(`threads/${threadId}/action`, { id, action, instance_id: instanceId }),
      snooze: (threadId, id, until) => tell(`threads/${threadId}/snooze`, { id, until }),
    },
  };
}
