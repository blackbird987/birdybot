import type {
  ArchivePage, ErrorCode, ErrorResponse, FamilyPage, HomeResponse, PairRequest, PairResponse, RepoResponse, ThreadResponse,
} from "../../contract";
import type { AppData } from "./data";
import { type Device, deviceName, type Login } from "./login";

/** The bot said no. Not for a bot that did not answer. */
export class Refused extends Error {
  constructor(
    readonly status: number,
    readonly code: ErrorCode | null,
    /** From the server, made to be read. */
    readonly said: string | null,
    readonly retryAfter: number | null,
  ) {
    super(`Refused with ${status}`);
  }
}

/** A phone that changes networks leaves requests behind that never end. */
const TIMEOUT = 15_000;
/** Answers to keep, so the server can say that nothing changed. */
const KEEP = 24;
/** The Date header counts in whole seconds, so less than this is no difference. */
const CLOCK_SLACK = 2;

async function refusal(response: Response): Promise<Refused> {
  const body = (await response.json().catch(() => null)) as Partial<ErrorResponse> | null;
  const error = body?.error;
  return new Refused(response.status, error?.code ?? null, error?.message ?? null, error?.retry_after ?? null);
}

/** The bot this app came from, read only. */
export function createClient(device: Device): { data: AppData; login: Login } {
  const known = new Map<string, { etag: string; value: unknown }>();
  /** What to add to this device's clock to have the server's. */
  let ahead = 0;

  async function ask(path: string, init: RequestInit): Promise<Response> {
    const response = await fetch(new URL(`api/v1/${path}`, document.baseURI), {
      ...init,
      cache: "no-store",
      credentials: "omit",
      signal: AbortSignal.timeout(TIMEOUT),
    });
    const date = Date.parse(response.headers.get("Date") ?? "") / 1000;
    const off = date - Date.now() / 1000;
    if (Math.abs(off - ahead) > CLOCK_SLACK) ahead = off;
    return response;
  }

  /** The same object again when nothing changed. Null when it does not exist. */
  async function get<T>(path: string, keep = false): Promise<T | null> {
    const token = device.token();
    if (token === null) throw new Error("This device is not connected");
    const before = known.get(path);
    const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
    if (before) headers["If-None-Match"] = before.etag;
    const response = await ask(path, { headers });
    if (response.status === 304 && before) return before.value as T;
    if (response.status === 401) {
      known.clear();
      device.drop(token);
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
        const home = await get<HomeResponse>("home", true);
        if (!home) throw new Error("There is no home");
        return home;
      },
      repo: (name) => get<RepoResponse>(repoPath(name), true),
      archive: (name, cursor) => get<ArchivePage>(`${repoPath(name)}/archive${query({ cursor })}`),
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
        const response = await ask("pair", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (!response.ok) throw await refusal(response);
        const { token } = (await response.json()) as PairResponse;
        known.clear();
        device.keep(token);
      },
    },
  };
}
