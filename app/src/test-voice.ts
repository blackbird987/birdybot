import { vi } from "vitest";

/** What jsdom has not got, for tests about voice: a microphone, a recorder and somewhere to keep the clips. */

/**
 * The part of IndexedDB that lib/kept.ts uses. What is in it stays, like after a
 * reload. `before`: the clips a browser has from version 1, which had nothing else.
 */
export function fakeIndexedDB(before?: ReadonlyMap<IDBValidKey, unknown>) {
  const kept = new Map<IDBValidKey, unknown>(before);
  const pictures = new Map<IDBValidKey, unknown>();
  const files = new Map<IDBValidKey, unknown>();
  const stores = new Map([["clips", kept], ["pictures", pictures], ["files", files]]);
  const made = new Set<string>(before ? ["clips"] : []);
  let version = before ? 1 : 0;
  type Request = { result?: unknown; onsuccess?: () => void; onupgradeneeded?: () => void };
  const storeOf = (name: string) => {
    const store = stores.get(name);
    if (!store || !made.has(name)) throw new DOMException("no such store", "NotFoundError");
    return {
      get: (key: IDBValidKey) => ({ result: store.get(key) }),
      getAllKeys: () => ({ result: [...store.keys()] }),
      put: (value: unknown, key: IDBValidKey) => ({ result: store.set(key, value) && key }),
      delete: (key: IDBValidKey) => ({ result: void store.delete(key) }),
    };
  };
  const database = {
    objectStoreNames: { contains: (name: string) => made.has(name) },
    createObjectStore(name: string) {
      if (made.has(name)) throw new DOMException("it is there", "ConstraintError");
      made.add(name);
    },
    close: () => {},
    transaction(name: string) {
      const transaction: { oncomplete?: () => void; objectStore: typeof storeOf } = { objectStore: storeOf };
      storeOf(name);
      queueMicrotask(() => transaction.oncomplete?.());
      return transaction;
    },
  };
  const open = (_: string, wanted: number) => {
    const request: Request = { result: database };
    queueMicrotask(() => {
      if (wanted > version) request.onupgradeneeded?.();
      version = wanted;
      request.onsuccess?.();
    });
    return request;
  };
  return { kept, pictures, files, indexedDB: { open } };
}

export interface FakeTrack {
  stop: ReturnType<typeof vi.fn>;
  onended: (() => void) | null;
  onmute: (() => void) | null;
}

/** Puts them in place. `vi.unstubAllGlobals` takes them away. */
export function fakeMicrophone() {
  const tracks: FakeTrack[] = [];
  const released = vi.fn();
  let skipped = 0;
  const real = performance.now.bind(performance);
  vi.spyOn(performance, "now").mockImplementation(() => real() + skipped);

  class Recorder {
    static isTypeSupported = (kind: string) => kind.startsWith("audio/webm");
    state = "inactive";
    ondataavailable: ((event: { data: Blob }) => void) | null = null;
    onstop: (() => void) | null = null;
    readonly mimeType: string;
    readonly audioBitsPerSecond: number;
    constructor(_: unknown, options: { mimeType: string; audioBitsPerSecond: number }) {
      this.mimeType = options.mimeType;
      this.audioBitsPerSecond = options.audioBitsPerSecond;
    }
    start() {
      this.state = "recording";
    }
    stop() {
      this.state = "inactive";
      queueMicrotask(() => {
        this.ondataavailable?.({ data: new Blob([mic.says]) });
        this.onstop?.();
      });
    }
  }
  const mic = {
    /** What the next clip has in it. */
    says: "sound",
    tracks,
    /** The lock that keeps the screen on was let go. */
    released,
    ask: vi.fn(async () => {
      const track: FakeTrack = { stop: vi.fn(), onended: null, onmute: null };
      tracks.push(track);
      return { getTracks: () => [track] };
    }),
    /** So many seconds go by. */
    wait: (seconds: number) => void (skipped += seconds * 1000),
  };
  vi.stubGlobal("MediaRecorder", Recorder);
  vi.stubGlobal("isSecureContext", true);
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: { getUserMedia: mic.ask } });
  Object.defineProperty(navigator, "wakeLock", {
    configurable: true,
    value: { request: vi.fn(async () => ({ release: async () => released() })) },
  });
  return mic;
}
