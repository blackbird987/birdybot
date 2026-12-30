/*
 * What goes with a message that was not sent yet, by its id: the sound of voice
 * clips, the pictures and the files. What goes with which text is the outbox's to know
 * (outbox.ts). In IndexedDB, because localStorage only takes text, and too
 * little of it.
 */

const DATABASE = "own-app";
/** 1 had only the clips, and 2 no files. */
const VERSION = 3;
const STORES = ["clips", "pictures", "files"] as const;
type Store = (typeof STORES)[number];

/** As bytes and not as a Blob, which not every iPhone stores. Clips from version 1 are read like this too. */
interface Kept {
  kind: string;
  /** Of a picture or a file as well. */
  sound: ArrayBuffer;
}

const open = () =>
  new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open(DATABASE, VERSION);
    request.onupgradeneeded = () => {
      const database = request.result;
      for (const store of STORES) if (!database.objectStoreNames.contains(store)) database.createObjectStore(store);
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });

/** Opened for each one: an iPhone closes a connection while the page sleeps. */
async function using<T>(name: Store, mode: IDBTransactionMode, work: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const database = await open();
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = database.transaction(name, mode);
      const request = work(transaction.objectStore(name));
      transaction.oncomplete = () => resolve(request.result);
      transaction.onabort = () => reject(transaction.error);
    });
  } finally {
    database.close();
  }
}

export interface Keep {
  /** Can be asked for at once. Resolves to whether it is still there after the page closed. */
  put(id: string, what: Blob): Promise<boolean>;
  /** Null when it is gone. */
  get(id: string): Promise<Blob | null>;
  drop(ids: readonly string[]): Promise<void>;
  /** Drops what `isKept` does not know. */
  sweep(isKept: (id: string) => boolean): Promise<void>;
}

export function createKeep(name: Store): Keep {
  /** Those that are not stored yet, or could not be. */
  const memory = new Map<string, Blob>();
  const forget = async (ids: readonly string[]) => {
    for (const id of ids) memory.delete(id);
    for (const id of ids) await using(name, "readwrite", (store) => store.delete(id));
  };
  return {
    async put(id, what) {
      memory.set(id, what);
      try {
        const kept: Kept = { kind: what.type, sound: await what.arrayBuffer() };
        // Taken out again before it was in.
        if (!memory.has(id)) return true;
        await using(name, "readwrite", (store) => store.put(kept, id));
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
        const kept = await using<Kept | undefined>(name, "readonly", (store) => store.get(id));
        return kept ? new Blob([kept.sound], { type: kept.kind }) : null;
      } catch {
        return null;
      }
    },
    drop: (ids) => (ids.length > 0 ? forget(ids).catch(() => {}) : Promise.resolve()),
    async sweep(isKept) {
      try {
        const all = await using(name, "readonly", (store) => store.getAllKeys());
        // Asked only now: each one is known before it is stored.
        await forget(all.map(String).filter((id) => !isKept(id)));
      } catch {
        // Nothing is stored in this browser.
      }
    },
  };
}
