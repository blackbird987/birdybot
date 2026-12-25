import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { fakeMicrophone } from "../test-voice";
import { MAX_BYTES, MAX_SECONDS } from "./clips";
import { record } from "./recorder";

let mic: ReturnType<typeof fakeMicrophone>;
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  mic = fakeMicrophone();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
/** So much time goes by, for the clock and for what waits for it. */
const pass = (seconds: number) => {
  mic.wait(seconds);
  return vi.advanceTimersByTimeAsync(seconds * 1000);
};
async function begin(room: number) {
  const recording = await record(room);
  const ended = vi.fn();
  void recording.over.then(ended);
  return { recording, ended };
}

it("ends after ten minutes and keeps what it has", async () => {
  const { recording, ended } = await begin(MAX_BYTES);
  await pass(MAX_SECONDS - 1);
  expect(ended).not.toHaveBeenCalled();
  await pass(1);
  const { recorded, end } = await recording.over;
  expect(end).toBe("full");
  expect(recorded!.seconds).toBeCloseTo(MAX_SECONDS, 0);
  expect(recorded!.sound.type).toBe("audio/webm;codecs=opus");
  expect(mic.tracks[0]!.stop).toHaveBeenCalled();
});

it("ends sooner when the message has less room left", async () => {
  // Enough for one minute at 32 kbit/s.
  const { recording, ended } = await begin(60 * 4000);
  await pass(59);
  expect(ended).not.toHaveBeenCalled();
  await pass(1);
  expect((await recording.over).end).toBe("full");
});

it("has room for more than an hour of talking in one message", () => {
  expect((MAX_BYTES * 8) / 32_000).toBeGreaterThan(60 * 60);
});

it("lets go of the microphone when the recorder does not start", async () => {
  vi.stubGlobal("MediaRecorder", class {
    static isTypeSupported = () => true;
    constructor() {
      throw new DOMException("No", "NotSupportedError");
    }
  });
  await expect(record(MAX_BYTES)).rejects.toThrow();
  expect(mic.tracks[0]!.stop).toHaveBeenCalled();
});
