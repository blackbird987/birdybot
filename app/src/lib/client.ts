import type {
  AccountActionRequest, AccountsResponse, ActionRequest, AddProjectRequest, AddProjectResponse, ArchivePage, BotSettings, BrakeRequest, ChangeRequest, CloseRequest, CloseResponse, CodeResponse, DevicesResponse, ErrorResponse, FamilyPage, ForgetRequest, ForgetResponse,
  HoldAnswerRequest, HoldChoice, HomeResponse, ItemActionRequest, LatestResponse, LivePageResponse, LiveRowResponse, OlderResponse, Opening,
  NameRequest, NewScheduleRequest, PageTicket, PairRequest, PairResponse, PickRequest, PinRequest, ProjectFolders, ProjectRequest, ProjectResponse, PushKeyResponse, PushRequest, PushTestRequest, PushTestResponse, PutOffRequest, PutOffResponse, QuietRequest,
  RepoResponse, RestartRequest, SayRequest, ScheduleRequest, SearchResponse, SentResponse, SettingsRequest, SignInCodeRequest, StartRequest, StartResponse, ThreadResponse,
  UndoCloseRequest, UndoCloseResponse,
} from "../../contract";
import type { AppData } from "./data";
import { type Device, deviceName, type Login } from "./login";
import { createOutbox, type Outgoing, type Parts } from "./outbox";
import type { Remarks } from "./pieces";
import { isProxys } from "./reach";
import { NoAnswer, Refused } from "./refused";
import { parseRoute, type Route } from "./router";

/** A phone that changes networks leaves requests behind that never end. */
const TIMEOUT = 15_000;
/** The bot posts a message in Discord before it answers, and Discord can make it wait. */
const SEND_TIMEOUT = 30_000;
/**
 * Pictures and clips have to get there first, and clips then be written out. The bot
 * gives up on either by itself and says why (UPLOAD_SECS in bot/app_server/web.py
 * and HEAR_SECS in inbox.py), so this has to be longer than both together.
 */
export const UPLOAD_TIMEOUT = 400_000;
/** The bot reads these in Discord, and gives up before this does. */
const OLDER_TIMEOUT = 30_000;
/** The bot can wait a few seconds before it sends a test, and then the push service takes its time. */
const PUSH_TIMEOUT = 30_000;
/** A large one over a slow line, and one that the bot first has to get from Discord. */
const PICTURE_TIMEOUT = 90_000;
/** One of 25 MB over a phone's connection. */
const FILE_TIMEOUT = 300_000;
/** Answers to keep, so the server can say that nothing changed. */
const KEEP = 24;
/** The Date header counts in whole seconds, so less than this is no difference. */
const CLOCK_SLACK = 2;

async function refusal(response: Response): Promise<Refused> {
  const body = (await response.json().catch(() => null)) as Partial<ErrorResponse> | null;
  const error = body?.error;
  return new Refused(response.status, error?.code ?? null, error?.message ?? null, error?.retry_after ?? null);
}

/** Their clips are the last ones of all `clips`. */
function sentRemarks({ answer, items }: Remarks, clips: number): NonNullable<SayRequest["remarks"]> {
  let at = clips - items.filter(({ clip }) => clip).length;
  return { answer, items: items.map(({ piece, text, clip }) => ({ piece: piece.text, ...(clip ? { clip: at++ } : { text: text.trim() }) })) };
}

/** The project a session is started in there, and what it is about. Null where none is started. */
function openedAt(route: Route): { repo: string; about: Opening["about"] } | null {
  if (route.page === "new") return { repo: route.name, about: { kind: "new" } };
  if (route.page !== "ask") return null;
  return { repo: route.name, about: route.about ? { kind: "row", ...route.about } : { kind: "page" } };
}

/** The bot this app came from. */
export function createClient(device: Device): { data: AppData; login: Login } {
  const known = new Map<string, { etag: string; value: unknown }>();
  /** What to add to this device's clock to have the server's. */
  let ahead = 0;
  /** Nothing answered the last time. */
  let silent = false;

  async function ask(path: string, init: RequestInit, timeout = TIMEOUT): Promise<Response> {
    const response = await fetch(new URL(`api/v1/${path}`, document.baseURI), {
      cache: "no-store",
      ...init,
      credentials: "omit",
      signal: AbortSignal.timeout(timeout),
    }).catch((error: unknown) => {
      silent = true;
      throw new NoAnswer("Nothing answered", { cause: error });
    });
    if (isProxys(response.status, null)) {
      silent = true;
      return response;
    }
    // Nothing tells a page that the bot is back, except the bot.
    if (silent) void outbox.goOn();
    silent = false;
    // The browser can have had this one for hours, and then so is its date.
    if (init.cache !== undefined) return response;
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
  async function get<T>(path: string, keep = false, dated = false, timeout?: number): Promise<T | null> {
    const before = known.get(path);
    const response = await askAsDevice(path, before ? { headers: { "If-None-Match": before.etag } } : {}, timeout);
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
  async function tell<T extends object>(
    path: string,
    body:
      | SayRequest | PickRequest | ActionRequest | ItemActionRequest | HoldAnswerRequest | PutOffRequest | SettingsRequest | StartRequest
      | ChangeRequest | CloseRequest | UndoCloseRequest | PinRequest | NameRequest | RestartRequest | QuietRequest | BrakeRequest | AddProjectRequest | ProjectRequest
      | NewScheduleRequest | ScheduleRequest,
  ): Promise<T> {
    const response = await post(path, body, askAsDevice, SEND_TIMEOUT);
    if (!response.ok) throw await refusal(response);
    return (await response.json()) as T;
  }

  /** Not one of these can do something twice, so they have no id. */
  async function aboutAccounts(path: string, body: AccountActionRequest | SignInCodeRequest | Record<string, never>): Promise<AccountsResponse> {
    const response = await post(path, body, askAsDevice);
    if (!response.ok) throw await refusal(response);
    return (await response.json()) as AccountsResponse;
  }

  const answerHeld = (sent: string, id: string, hold: string, choice: HoldChoice) =>
    tell<SentResponse>(`sends/${sent}/answer`, { id, hold, choice });

  /** The words and then the rest. The id is in the address, so the bot can answer before it has read them. */
  async function upload<T extends SentResponse>(
    path: string, text: string, { clips, pictures, files }: Parts, first: { [part: string]: unknown } = {},
  ): Promise<T> {
    const form = new FormData();
    // The first thing in it, so the bot knows what it is for before it reads the rest.
    for (const [name, value] of Object.entries(first)) {
      form.append(name, new Blob([JSON.stringify(value)], { type: "application/json" }));
    }
    // Not as a string: a form changes the line ends in those.
    if (text !== "") form.append("text", new Blob([text], { type: "text/plain" }));
    // The clips first: a bot that can't listen says so before the pictures are on their way.
    for (const clip of clips) form.append("clip", clip);
    for (const picture of pictures) form.append("picture", picture);
    for (const { data, name } of files) form.append("file", data, name);
    const response = await askAsDevice(path, { method: "POST", body: form }, UPLOAD_TIMEOUT);
    if (!response.ok) throw await refusal(response);
    return (await response.json()) as T;
  }

  /** To a thread, or from a screen that starts a session, see `Outbox`. */
  function say(
    to: string, { id, text, remarks, settings, interrupt, rewords, suggested }: Outgoing, parts: Parts,
  ): Promise<SentResponse & { thread_id?: string }> {
    const opens = openedAt(parseRoute(to));
    const more = parts.clips.length + parts.pictures.length + parts.files.length > 0;
    if (rewords) return tell(`threads/${to}/waiting/${rewords.message}`, { id, text, revision: rewords.revision });
    if (opens === null) {
      const how = {
        ...(interrupt && { interrupt }),
        ...(suggested !== null && { suggested }),
        ...(remarks && { remarks: sentRemarks(remarks, parts.clips.length) }),
      };
      return more
        ? upload(`threads/${to}/voice/${id}`, text, parts, Object.keys(how).length > 0 ? { how } : {})
        : tell(`threads/${to}/messages`, { id, text, ...how });
    }
    const sessions = `${repoPath(opens.repo)}/sessions`;
    const start: Opening = { about: opens.about, ...settings };
    return more
      ? upload<StartResponse>(`${sessions}/${id}/voice`, text, parts, { start })
      : tell<StartResponse>(sessions, { id, text, ...start });
  }

  const query = (values: Record<string, string | number | null | undefined>): string => {
    const params = new URLSearchParams();
    for (const [name, value] of Object.entries(values)) {
      if (value !== null && value !== undefined) params.set(name, String(value));
    }
    return params.size > 0 ? `?${params}` : "";
  };
  const repoPath = (name: string) => `repos/${encodeURIComponent(name)}`;

  const outbox = createOutbox(say, (id) => get<StartResponse>(`sends/${id}`), answerHeld);

  return {
    data: {
      every: { page: 5_000, thread: 2_500 },
      now: () => Date.now() / 1000 + ahead,
      async home() {
        const home = await get<HomeResponse>("home", true, true);
        if (!home) throw new Error("There is no home");
        // The bot can be back on a version from before these, see way-back.md.
        home.pinned ??= [];
        home.inbox ??= 0;
        return home;
      },
      async repo(name) {
        const page = await get<RepoResponse>(repoPath(name), true, true);
        if (page) page.about ??= null;
        return page;
      },
      archive: (name, cursor) => get<ArchivePage>(`${repoPath(name)}/archive${query({ cursor })}`),
      latest: (name) => get<LatestResponse>(`${repoPath(name)}/latest`, true),
      livePage: (name) => get<LivePageResponse>(`${repoPath(name)}/live`, true),
      liveRow: (name, { card, row }) =>
        get<LiveRowResponse>(`${repoPath(name)}/live/${encodeURIComponent(card)}/${encodeURIComponent(row)}`, true),
      family: (parentId, { round, cursor }) =>
        get<FamilyPage>(`threads/${parentId}/family${query({ round: round === null ? "none" : round, cursor })}`),
      async thread(id, request) {
        const { after, before, around, limit } = { after: undefined, before: undefined, around: undefined, ...request };
        const newest = after === undefined && before === undefined && around === undefined;
        const apart = request.apart ? 1 : undefined;
        const thread = await get<ThreadResponse>(`threads/${id}${query({ after, before, around, apart, limit })}`, newest);
        if (!thread) return null;
        // The same, for a bot from before these.
        thread.actions.started ??= [];
        thread.waiting ??= [];
        thread.interrupt ??= null;
        return thread;
      },
      async search(request) {
        const response = await post("search", request, askAsDevice);
        if (!response.ok) throw await refusal(response);
        return (await response.json()) as SearchResponse;
      },
      older: (id, request) => get<OlderResponse>(`threads/${id}/older${query({ ...request })}`, false, false, OLDER_TIMEOUT),
      async picture(threadId, { event, at }) {
        // It never changes, so the browser may keep it for as long as the bot says.
        const from = typeof event === "string" ? `older/${event}` : `events/${event}/pictures`;
        const path = `threads/${threadId}/${from}/${at}`;
        const response = await askAsDevice(path, { cache: "default" }, PICTURE_TIMEOUT);
        if (!response.ok) throw await refusal(response);
        return response.blob();
      },
      async file(threadId, { event, at }) {
        const response = await askAsDevice(`threads/${threadId}/events/${event}/files/${at}`, {}, FILE_TIMEOUT);
        if (!response.ok) throw await refusal(response);
        return response.blob();
      },
      async page(threadId, { event, at }) {
        const response = await post(`threads/${threadId}/events/${event}/pages/${at}/ticket`, {}, askAsDevice);
        if (!response.ok) throw await refusal(response);
        return (await response.json()) as PageTicket;
      },
      async devices() {
        const devices = await get<DevicesResponse>("devices");
        if (!devices) throw new Error("There is no list of devices");
        return devices;
      },
      async accounts() {
        const accounts = await get<AccountsResponse>("accounts");
        if (!accounts) throw new Error("There is no list of accounts");
        return accounts;
      },
      async settings() {
        const settings = await get<BotSettings>("settings");
        if (!settings) throw new Error("There are no settings");
        return settings;
      },
      async folders() {
        const folders = await get<ProjectFolders>("projects/folders");
        if (!folders) throw new Error("There is no list of folders");
        return folders;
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
      async addDevice() {
        const response = await post("devices", {}, askAsDevice);
        if (!response.ok) throw await refusal(response);
        return (await response.json()) as CodeResponse;
      },
      async forget({ id, this: self }, withAdded) {
        const token = device.token();
        const body: ForgetRequest = { with_added: withAdded };
        const response = await post(`devices/${id}/forget`, body, askAsDevice);
        if (!response.ok) throw await refusal(response);
        const { gone, schedules } = (await response.json()) as ForgetResponse;
        // The bot no longer knows this one, so nothing here may stay either.
        if (self && token !== null) {
          known.clear();
          device.drop(token);
        }
        // A bot from before it had these does not say.
        return { gone, schedules: schedules ?? [] };
      },
      async pushKey() {
        const answer = await get<PushKeyResponse>("push");
        if (!answer) throw new Error("This bot sends no notifications");
        return answer.key;
      },
      async setPush(address: PushRequest) {
        const response = await post("push", address, askAsDevice);
        if (!response.ok) throw await refusal(response);
      },
      async endPush() {
        const response = await post("push/off", {}, askAsDevice);
        if (!response.ok) throw await refusal(response);
      },
      async testPush(endpoint) {
        const body: PushTestRequest = { endpoint };
        const response = await post("push/test", body, askAsDevice, PUSH_TIMEOUT);
        if (!response.ok) throw await refusal(response);
        return (await response.json()) as PushTestResponse;
      },
      aboutAccount: (account, action) => aboutAccounts(`accounts/${account}/action`, { action }),
      signInCode: (signIn, code) => aboutAccounts(`sign-in/${signIn}/code`, { code }),
      stopSignIn: (signIn) => aboutAccounts(`sign-in/${signIn}/stop`, {}),
      setQuiet: (to) => tell<BotSettings>("settings/quiet", to),
      setBrake: (to) => tell<BotSettings>("settings/brake", to),
      addSchedule: (wanted) => tell<BotSettings>("settings/schedules", wanted),
      onSchedule: (schedule, what) => tell<BotSettings>(`settings/schedules/${schedule}`, what),
      restart: (id) => tell<BotSettings>("settings/restart", { id }),
      addProject: (wanted) => tell<AddProjectResponse>("projects", wanted),
      setProject: (name, what) => tell<ProjectResponse>(`${repoPath(name)}/settings`, what),
      outbox,
      pick: (threadId, id, button) => tell(`threads/${threadId}/choice`, { id, button }),
      act: (threadId, id, { action, target, from }) => tell(`threads/${threadId}/action`, { id, action, target, message_id: from ?? null }),
      actOn: (key, id, action, stamp) => tell("items/action", { id, key, action, stamp }),
      close: (id, threads) => tell<CloseResponse>("sessions/close", { id, threads }),
      undoClose: (id) => tell<UndoCloseResponse>("sessions/close/undo", { id }),
      putOff: (id, threads, { until, short }) =>
        tell<PutOffResponse>("sessions/snooze", { id, threads: [...threads], until, ...(short && { when_short: true }) }),
      set: (threadId, id, settings) => tell(`threads/${threadId}/settings`, { id, ...settings }),
      rename: (threadId, id, name) => tell(`threads/${threadId}/name`, { id, name }),
      pin: (threadId, id, pinned) => tell(`threads/${threadId}/pin`, { id, pinned }),
    },
  };
}
