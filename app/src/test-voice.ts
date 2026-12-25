import { vi } from "vitest";

/** What jsdom has not got, for tests about voice: a microphone, a recorder and somewhere to keep the clips. */

/** The part of IndexedDB that lib/clips.ts uses. What is in it stays, like after a reload. */
export function fakeIndexedDB() {
  const kept = new Map<IDBValidKey, unknown>();
  let made = false;
  type Request = { result?: unknown; onsuccess?: () => void; onupgradeneeded?: () => void };
  const store = {
    get: (key: IDBValidKey) => ({ result: kept.get(key) }),
    getAllKeys: () => ({ result: [...kept.keys()] }),
    put: (value: unknown, key: IDBValidKey) => ({ result: kept.set(key, value) && key }),
    delete: (key: IDBValidKey) => ({ result: void kept.delete(key) }),
  };
  const database = {
    createObjectStore: () => (made = true),
    close: () => {},
    transaction() {
      const transaction: { oncomplete?: () => void; objectStore: () => typeof store } = { objectStore: () => store };
      queueMicrotask(() => transaction.oncomplete?.());
      return transaction;
    },
  };
  const open = () => {
    const request: Request = { result: database };
    queueMicrotask(() => {
      if (!made) request.onupgradeneeded?.();
      request.onsuccess?.();
    });
    return request;
  };
  return { kept, indexedDB: { open } };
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
