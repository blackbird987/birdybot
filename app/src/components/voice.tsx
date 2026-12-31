import { LoaderCircle, Mic, Pause, Play, Square, X } from "lucide-react";
import { use, useEffect, useRef, useState } from "react";
import { bytesOf, type Clip, MAX_BYTES, MAX_CLIPS } from "../lib/clips";
import { duration } from "../lib/format";
import { LoginContext, useOutbox } from "../lib/login";
import { clipsOf, type Piece } from "../lib/pieces";
import { type End, record, type Recording, whyNotStarted, whyNoVoice } from "../lib/recorder";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/*
 * Voice clips: you record as many as you like next to what you type, and all of
 * it goes in one message. The bot writes them out only when you send it.
 */

const NONE: readonly Clip[] = [];

const DEAF = "The bot can't write out voice yet: it needs an OpenAI key (OPENAI_API_KEY in its .env).";
const FULL = "This is as much as one message can hold. Send it, and go on in the next one.";
const ENDED: Record<End, string | null> = {
  stopped: null,
  discarded: null,
  full: "That is as long as one clip can be. It is kept, and you can go on in the next one.",
  away: "Recording stopped, because the page or the microphone went away. What you said until then is kept.",
};
const SHORT = "That was too short to keep.";
/** Bytes. About ten seconds, and less is not worth starting for. */
const ROOM = 40_000;

/** What is playing now. There is never more than one. */
let playing: HTMLAudioElement | null = null;
const silence = () => playing?.pause();

/**
 * The clips in the draft of `to`, and recording one more. `hears`: whether the
 * bot can do something with it. `part`: what you say is a remark on that.
 */
export function useVoice(to: string, hears: boolean, part?: { answer: number; piece: Piece }) {
  const outbox = use(LoginContext)?.outbox;
  const clips = useOutbox((from) => from.draftClips(to), NONE);
  const [state, setState] = useState<"idle" | "asking" | "recording">("idle");
  const [since, setSince] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const now = useRef<{ recording: Recording; kept: Promise<boolean> } | null>(null);
  const here = useRef(false);
  useEffect(() => {
    here.current = true;
    return () => {
      here.current = false;
      // It goes to the draft, so it is there when you come back.
      now.current?.recording.stop();
    };
  }, []);

  /** Whether there is a clip more in the draft once it ended. */
  async function keep({ over }: Recording): Promise<boolean> {
    const { recorded, end } = await over;
    now.current = null;
    if (recorded && part) outbox?.remarkClip(to, part.answer, part.piece, recorded.sound, recorded.seconds);
    else if (recorded) outbox?.keepClip(to, recorded.sound, recorded.seconds);
    setState("idle");
    setNotice(recorded || end === "discarded" ? ENDED[end] : SHORT);
    return recorded !== null;
  }
  async function start() {
    if (!outbox || state !== "idle") return;
    const all = [...clips, ...clipsOf(outbox.draftRemarks(to))];
    const room = MAX_BYTES - bytesOf([...all, ...outbox.draftPictures(to), ...outbox.draftFiles(to)]);
    const why = (hears ? whyNoVoice() : DEAF) ?? (all.length >= MAX_CLIPS || room < ROOM ? FULL : null);
    // A second tap takes it away again.
    setNotice(why === notice ? null : why);
    if (why !== null) return;
    silence();
    setState("asking");
    try {
      const recording = await record(room);
      now.current = { recording, kept: keep(recording) };
      // You went on while the browser asked for the microphone.
      if (!here.current) recording.discard();
      setSince(performance.now());
      setState("recording");
    } catch (error) {
      setState("idle");
      setNotice(whyNotStarted(error));
    }
  }
  return {
    clips,
    state,
    since,
    /** Something to say about it, or null. */
    notice,
    start,
    /** Ends it. Resolves to whether there is a clip more. */
    async finish(): Promise<boolean> {
      now.current?.recording.stop();
      return (await now.current?.kept) ?? false;
    },
    discard: () => now.current?.recording.discard(),
    remove: (clipId: string) => outbox?.dropClip(to, clipId),
  };
}

/** One button for both, so a second tap on the same spot ends it. */
export const MicButton = ({ voice: { state, start, finish } }: { voice: ReturnType<typeof useVoice> }) => (
  <Button
    variant="icon"
    aria-label={state === "recording" ? "Stop recording" : "Record a voice clip"}
    aria-busy={state === "asking"}
    onMouseDown={(event) => event.preventDefault()}
    onClick={() => void (state === "recording" ? finish() : start())}
    className={cn("rounded-full [&>svg]:size-5", state === "recording" && "bg-white/12 text-foreground")}
  >
    {state === "recording" ? (
      <Square aria-hidden fill="currentColor" className="scale-75" />
    ) : state === "asking" ? (
      <LoaderCircle aria-hidden className="motion-safe:animate-spin" />
    ) : (
      <Mic aria-hidden />
    )}
  </Button>
);

function Elapsed({ since }: { since: number }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setSeconds((performance.now() - since) / 1000), 250);
    return () => window.clearInterval(timer);
  }, [since]);
  return (
    <span role="timer" className="text-medium tabular-nums">
      {duration(Math.floor(seconds))}
    </span>
  );
}

/** While it records. The button that ends it is where the one that started it was. */
export const RecordingBar = ({ since, discard }: { since: number; discard: () => void }) => (
  <div className="flex items-center gap-2.5 ps-4 pe-0.5 pt-0.5 text-[0.9375rem]">
    <span aria-hidden className="size-2.5 rounded-full bg-foreground motion-safe:animate-pulse" />
    <span role="status" className="font-semibold">
      Recording
    </span>
    <Elapsed since={since} />
    <Button variant="ghost" className="ms-auto rounded-full" onMouseDown={(event) => event.preventDefault()} onClick={discard}>
      Discard
    </Button>
  </div>
);

/** `2 voice clips, 1m 20s`. */
export const ClipsLine = ({ clips }: { clips: readonly Clip[] }) => (
  <p className="mt-0.5 flex items-center gap-1.5 text-[0.9375rem] text-muted-foreground">
    <Mic aria-hidden className="size-4 shrink-0" />
    {clips.length === 1 ? "Voice clip" : `${clips.length} voice clips`},{" "}
    {duration(clips.reduce((sum, clip) => sum + clip.seconds, 0))}
  </p>
);

/** `playable`: while their sound is still here. */
export const Clips = ({ clips, label, playable, remove }: {
  clips: readonly Clip[];
  label: string;
  playable: boolean;
  remove?: (clipId: string) => void;
}) => (
  <ul aria-label={label} className="flex flex-wrap gap-1.5">
    {clips.map((clip, at) => (
      <li key={clip.id} className="flex min-h-11 items-center rounded-full bg-white/8">
        {playable ? (
          <PlayClip clip={clip} nr={at + 1} />
        ) : (
          <span className="flex items-center gap-1.5 px-3.5 text-[0.9375rem] tabular-nums">
            <Mic aria-hidden className="size-4" />
            <span className="sr-only">Voice clip,</span>
            {duration(clip.seconds)}
          </span>
        )}
        {remove && (
          <Button
            variant="icon"
            aria-label={`Remove clip ${at + 1}`}
            className="rounded-full [&>svg]:size-[1.125rem]"
            onClick={() => remove(clip.id)}
          >
            <X aria-hidden />
          </Button>
        )}
      </li>
    ))}
  </ul>
);

function PlayClip({ clip: { id, seconds }, nr }: { clip: Clip; nr: number }) {
  const outbox = use(LoginContext)?.outbox;
  const audio = useRef<HTMLAudioElement>(null);
  /** Read ahead: an iPhone only plays what is there at the tap. Null when it is lost. */
  const [url, setUrl] = useState<string | null>();
  const [on, setOn] = useState(false);
  useEffect(() => {
    const player = audio.current;
    let here = true;
    let made: string | null = null;
    void outbox?.soundOf(id).then((sound) => {
      if (!here) return;
      made = sound && URL.createObjectURL(sound);
      setUrl(made);
    });
    return () => {
      here = false;
      player?.pause();
      if (made !== null) URL.revokeObjectURL(made);
    };
  }, [outbox, id]);
  const toggle = () => {
    if (!audio.current) return;
    if (on) return audio.current.pause();
    silence();
    playing = audio.current;
    playing.play().catch(() => setOn(false));
  };
  return (
    <>
      <audio
        ref={audio}
        src={url ?? undefined}
        onPlay={() => setOn(true)}
        onPause={() => setOn(false)}
        onEnded={() => setOn(false)}
      />
      {url === null ? (
        <span className="ps-4 text-[0.9375rem]">Lost</span>
      ) : (
        <Button
          variant="ghost"
          disabled={!url}
          aria-label={`${on ? "Pause" : "Play"} clip ${nr}, ${duration(seconds)}`}
          className="gap-1.5 rounded-full ps-3.5 pe-3 text-foreground tabular-nums"
          onClick={toggle}
        >
          {on ? <Pause aria-hidden fill="currentColor" /> : <Play aria-hidden fill="currentColor" />}
          {duration(seconds)}
        </Button>
      )}
    </>
  );
}
