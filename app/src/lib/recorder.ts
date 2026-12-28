import { MAX_SECONDS } from "./clips";

/*
 * Records one clip. The microphone is only open while it does: a phone shows
 * that it is, and an iPhone plays everything softly meanwhile.
 */

/** In the order to try. The first two are small, and an iPhone may only have the last. */
export const KINDS = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"] as const;
/** Bits per second, which is plenty for speech. A browser can take more all the same. */
const RATE = 32_000;
/** Seconds. Less than this is a slip of the finger. */
const SHORTEST = 0.5;

const kindHere = () => KINDS.find((kind) => MediaRecorder.isTypeSupported(kind));

/** Why this page can't record at all, or null when it can. */
export function whyNoVoice(): string | null {
  if (!window.isSecureContext) {
    return "Voice needs the https address of this app. Make a new link under Devices and apps, on a device that is connected, and open that one.";
  }
  if (typeof MediaRecorder === "undefined" || !navigator.mediaDevices?.getUserMedia || !kindHere()) {
    return "This browser can't record. Try another one, or a newer version.";
  }
  return null;
}

/** Why it did not start, made to be read. */
export function whyNotStarted(error: unknown): string {
  switch ((error as Error | null)?.name) {
    case "NotAllowedError":
    case "SecurityError":
      return "The microphone is blocked. Allow it for this page in the settings of your browser, then tap again.";
    case "NotFoundError":
      return "This device has no microphone.";
    case "NotReadableError":
      return "Something else is using the microphone. Close that and tap again.";
    default:
      return "Recording did not start. Try again.";
  }
}

export interface Recorded {
  sound: Blob;
  seconds: number;
}

/** What ended it: you, the limits, or the page or the microphone that went away. */
export type End = "stopped" | "discarded" | "full" | "away";

export interface Recording {
  /** Ends it, and `over` has what there is. */
  stop(): void;
  /** Ends it, and `over` has nothing. */
  discard(): void;
  /** Resolves once the microphone is closed, with null when there is nothing to keep. Never rejects. */
  over: Promise<{ recorded: Recorded | null; end: End }>;
}

/** The screen has to stay on: a phone that locks takes the microphone away. */
function keepAwake(): () => void {
  const lock = navigator.wakeLock?.request("screen").catch(() => null);
  return () => void lock?.then((held) => held?.release()).catch(() => {});
}

/**
 * Asks for the microphone and starts. Rejects when that does not work, see
 * `whyNotStarted`. It ends by itself after `MAX_SECONDS` or about `room` bytes,
 * when the page is no longer on the screen, and when a call or something else
 * takes the microphone.
 */
export async function record(room: number): Promise<Recording> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
  const release = () => stream.getTracks().forEach((track) => track.stop());
  try {
    const recorder = new MediaRecorder(stream, { mimeType: kindHere(), audioBitsPerSecond: RATE });
    const parts: Blob[] = [];
    const started = performance.now();
    const length = () => (performance.now() - started) / 1000;
    let ended: { why: End; seconds: number } | null = null;
    const end = (why: End) => {
      if (recorder.state === "inactive") return;
      ended = { why, seconds: length() };
      recorder.stop();
    };
    const away = () => end("away");
    const hidden = () => document.hidden && away();
    const over = new Promise<{ recorded: Recorded | null; end: End }>((resolve) => {
      recorder.ondataavailable = ({ data }) => parts.push(data);
      recorder.onstop = () => {
        window.clearTimeout(timer);
        document.removeEventListener("visibilitychange", hidden);
        letSleep();
        release();
        // The browser can end it itself, when it lost the microphone.
        const { why, seconds } = ended ?? { why: "away", seconds: length() };
        const sound = new Blob(parts, { type: recorder.mimeType || kindHere() });
        const keep = why !== "discarded" && seconds >= SHORTEST && sound.size > 0;
        resolve({ recorded: keep ? { sound, seconds } : null, end: why });
      };
    });
    recorder.start();
    const most = Math.min(MAX_SECONDS, (room * 8) / (recorder.audioBitsPerSecond || RATE));
    const timer = window.setTimeout(() => end("full"), most * 1000);
    const letSleep = keepAwake();
    for (const track of stream.getTracks()) {
      track.onended = away;
      // What an iPhone does for a call.
      track.onmute = away;
    }
    document.addEventListener("visibilitychange", hidden);
    // It went away while the browser asked for the microphone.
    hidden();
    return {
      stop: () => end("stopped"),
      discard: () => end("discarded"),
      over,
    };
  } catch (error) {
    release();
    throw error;
  }
}
