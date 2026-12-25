/*
 * The sound of the voice clips that were not sent yet, by the id of the clip.
 * What goes with which text is the outbox's to know (outbox.ts). In IndexedDB,
 * because localStorage only takes text, and too little of it.
 */

/** One recording. Its sound is in here, under the same id. */
export interface Clip {
  id: string;
  /** Measured: a recorded file does not always say. */
  seconds: number;
  /** How much of `MAX_BYTES` it takes. */
  bytes: number;
  /** This browser could not store it, so it is gone when the page closes. */
  fleeting?: true;
}

/*
 * What one message can hold. The server has the same limits (VOICE_CLIPS and
 * VOICE_BYTES in bot/app_server/web.py), and the bytes leave room for the text.
 */
export const MAX_CLIPS = 10;
export const MAX_BYTES = 19_000_000;
/** For one clip. */
export const MAX_SECONDS = 10 * 60;

export const bytesOf = (clips: readonly Clip[]): number => clips.reduce((sum, clip) => sum + clip.bytes, 0);

const DATABASE = "own-app";
const STORE = "clips";

/** As bytes and not as a Blob, which not every iPhone stores. */
interface Kept {
  kind: string;
  sound: ArrayBuffer;
}

const open = () =>
  new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => request.result.createObjectStore(STORE);
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });

/** Opened for each one: an iPhone closes a connection while the page sleeps. */
async function using<T>(mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const database = await open();
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = database.transaction(STORE, mode);
      const request = work(transaction.objectStore(STORE));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onabort = () => reject(transaction.error);
    });
  } finally {
    database.close();
  }
}

export interface ClipStore {
  /** Can be asked for at once. Resolves to whether it is still there after the page closed. */
  put(id: string, sound: Blob): Promise<boolean>;
  /** Null when it is gone. */
  get(id: string): Promise<Blob | null>;
  drop(ids: readonly string[]): Promise<void>;
  /** Drops what `isKept` does not know. */
  sweep(isKept: (id: string) => boolean): Promise<void>;
}

export function createClipStore(): ClipStore {
  /** Those that are not stored yet, or could not be. */
  const memory = new Map<string, Blob>();
  const forget = async (ids: readonly string[]) => {
    for (const id of ids) memory.delete(id);
    for (const id of ids) await using("readwrite", (store) => store.delete(id));
  };
  return {
    async put(id, sound) {
      memory.set(id, sound);
      try {
        const kept: Kept = { kind: sound.type, sound: await sound.arrayBuffer() };
        // Taken out again before it was in.
        if (!memory.has(id)) return true;
        await using("readwrite", (store) => store.put(kept, id));
        if (!memory.delete(id)) await forget([id]);
        return true;
      } catch {
        return false;
      }
    },
    async get(id) {
      const here = memory.get(id);
      if (here) return here;
      try {
        const kept = await using<Kept | undefined>("readonly", (store) => store.get(id));
        return kept ? new Blob([kept.sound], { type: kept.kind }) : null;
      } catch {
        return null;
      }
    },
    drop: (ids) => forget(ids).catch(() => {}),
    async sweep(isKept) {
      try {
        const all = await using("readonly", (store) => store.getAllKeys());
        // Asked only now: a clip is known before it is stored.
        await forget(all.map(String).filter((id) => !isKept(id)));
      } catch {
        // Nothing is stored in this browser.
      }
    },
  };
}
