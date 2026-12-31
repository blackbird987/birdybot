import { ArrowUp, LoaderCircle, Mic, Square } from "lucide-react";
import { flushSync } from "react-dom";
import { type MouseEvent, type ReactNode, type RefObject, use, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { FileKind, InterruptOffer, SuggestedReply } from "../../contract";
import { bytesOf, MAX_BYTES } from "../lib/clips";
import type { ThreadView } from "../lib/data";
import { bytes } from "../lib/format";
import { LoginContext, useOutbox } from "../lib/login";
import { useHere, useLeave, useSentNote } from "../lib/note";
import { type About, type Delivered, MAX_CHARS, type Unsent } from "../lib/outbox";
import { projectColor } from "../lib/project";
import { lossOf } from "../lib/queue";
import { UNKNOWN } from "../lib/refused";
import { parseRoute, placeHref, replaceAddress } from "../lib/router";
import { cn } from "../lib/utils";
import { HeldChoices, heldText } from "./held";
import { Markdown } from "./markdown";
import { useCheck } from "./not-sent";
import { Outdated } from "./page";
import { DropHere, FileRows, Previews, useAttached, useDropped, usePicker } from "./pictures";
import { SessionSettings } from "./settings";
import { statusOf, StatusIcon } from "./status";
import { Suggestion } from "./suggestion";
import { Button } from "./ui/button";
import { Clips, RecordingBar, useVoice } from "./voice";

const NO_KINDS: readonly FileKind[] = [];

/** Less than this is a browser's own bar that slides, and no keyboard. */
const KEYBOARD = 80;

/**
 * For something that is being sent to `to`: says so, and leaves. What works
 * needs nobody to look at it. Only from the page for a new session you go on to
 * the session itself, as soon as there is one.
 */
function useSent(to: string, { title, repo }: About): (sent: Promise<Delivered>) => void {
  const note = useSentNote();
  const here = useHere();
  const leave = useLeave();
  return (sent) => {
    if (parseRoute(to).page !== "new") {
      note(to, { title, repo }, sent);
      leave();
      return;
    }
    void sent.then(({ to: thread }) => {
      if (!here()) note(to, { title, repo }, sent);
      else if (thread !== to) replaceAddress(placeHref(thread), "forward");
    });
  };
}

/**
 * Keeps the bar above the keyboard on an iPhone, where the keyboard lies over
 * the page. Android makes the page smaller instead (index.html asks for that).
 * Without one it is where its class puts it, above a note.
 */
function useAboveKeyboard(bar: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const view = window.visualViewport;
    if (!view) return;
    const place = () => {
      // Zoomed in, the same numbers are about the part you look at.
      const under = view.scale === 1 ? window.innerHeight - view.height - view.offsetTop : 0;
      if (bar.current) bar.current.style.bottom = under > KEYBOARD ? `${Math.round(under)}px` : "";
    };
    place();
    view.addEventListener("resize", place);
    view.addEventListener("scroll", place);
    return () => {
      view.removeEventListener("resize", place);
      view.removeEventListener("scroll", place);
    };
  }, [bar]);
}

/** The keyboard stays when it was there, and does not come when it was not. */
const keepKeyboard = (event: MouseEvent) => event.preventDefault();

/** The bar at the bottom of a page where you write. `to`: see `Outbox`, and `useSent` for where sending leads. */
export function TextBar({ to, about, placeholder, start = "", floating, above, before, hears, kinds = NO_KINDS, busy = null, suggested = null, outdated }: {
  to: string;
  about: About;
  placeholder: string;
  /** What is in it when you wrote nothing yet. */
  start?: string;
  /** Over the page, right above everything here. */
  floating?: ReactNode;
  /** On top of the bar. */
  above?: ReactNode;
  /** On the left of what you write. */
  before?: ReactNode;
  /** Whether the bot can write out voice. Left out as long as that is not known. */
  hears?: boolean;
  /** The files the bot takes. A bot from before files says nothing about them. */
  kinds?: readonly FileKind[];
  /** The session does something now, so what you send waits, or stops that. */
  busy?: InterruptOffer | null;
  /** What the last answer suggests to say. */
  suggested?: SuggestedReply | null;
  outdated: boolean;
}) {
  const outbox = use(LoginContext)?.outbox;
  const sent = useSent(to, about);
  const voice = useVoice(to, hears ?? false);
  const { pictures, files, adding, notice, add, removePicture, removeFile } = useAttached(to, kinds);
  const picker = usePicker(add, kinds.length > 0);
  const dropping = useDropped(add);
  const [text, setText] = useState(() => (outbox && (outbox.draft(to) || start)) ?? "");
  // Words you had sent can come back into it from the page above.
  const back = useOutbox((from) => from.timesPutBack(to), 0);
  const [known, setKnown] = useState(back);
  if (outbox && known !== back) {
    setKnown(back);
    setText(outbox.draft(to));
  }
  const bar = useRef<HTMLElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const costs = useId();
  /** Send was tapped, and the clip you were saying is not there yet. */
  const ending = useRef(false);
  useAboveKeyboard(bar);
  const first = useRef(back);
  useEffect(() => {
    if (first.current === back) return;
    first.current = back;
    field.current?.focus();
  }, [back]);
  // As high as the text, up to what the class allows.
  useLayoutEffect(() => {
    if (!field.current) return;
    field.current.style.height = "auto";
    field.current.style.height = `${field.current.scrollHeight}px`;
  }, [text]);

  const words = text.trim();
  const length = [...words].length;
  const tooLong = length > MAX_CHARS;
  const parts = [...voice.clips, ...pictures, ...files];
  const tooMuch = bytesOf(parts) > MAX_BYTES;
  const nothing = words === "" && parts.length === 0 && voice.state !== "recording";
  const cannotSend = !outbox || nothing || tooLong || tooMuch || adding > 0 || voice.state === "asking";
  const choose = busy !== null && !nothing;
  // Only in an empty field, and not after something you just sent: that is another turn.
  const away = useOutbox((from) => suggested === null || from.isPutAway(to, suggested.id) || from.of(to).length > 0, true);
  const offered = !away && text === "" && nothing && adding === 0 && voice.state === "idle" ? suggested : null;
  const write = (next: string) => {
    setText(next);
    outbox?.keepDraft(to, next);
  };
  const send = async (interrupt = false) => {
    if (cannotSend || ending.current) return;
    // What you are saying goes along. When there is nothing to keep of it, you decide again.
    if (voice.state === "recording") {
      ending.current = true;
      const more = await voice.finish().finally(() => (ending.current = false));
      if (!more) return;
    }
    // Either may have changed while you were still talking.
    const now = [...outbox.draftClips(to), ...outbox.draftPictures(to), ...outbox.draftFiles(to)];
    if (outbox.adding(to).count > 0 || bytesOf(now) > MAX_BYTES) return;
    // When you can see that the conversation went on, these are words you send all the same.
    const from = outbox.draftFrom(to);
    sent(outbox.send(to, about, words, { interrupt, suggested: outdated || from === suggested?.id ? from : null }));
    write("");
  };
  return (
    <footer
      ref={bar}
      className="pointer-events-none sticky bottom-[var(--note,0px)] z-10 space-y-2 bg-linear-to-t from-background from-60% px-2.5 pt-6 pb-[max(0.875rem,env(safe-area-inset-bottom))]"
    >
      {floating}
      {outbox && dropping && <DropHere />}
      {outdated && <Outdated />}
      {above && <div className="pointer-events-auto">{above}</div>}
      <div className="pointer-events-auto rounded-3xl bg-muted shadow-[inset_0_1px_0_#ffffff0f] outline-foreground/45 has-[textarea:focus-visible]:outline-1">
        {tooLong && (
          <p role="status" className="px-4 pt-3 text-sm text-medium">
            {length.toLocaleString("en-US")} characters. {MAX_CHARS.toLocaleString("en-US")} is the most.
          </p>
        )}
        {tooMuch && (
          <p role="status" className="px-4 pt-3 text-sm text-medium">
            This is {bytes(bytesOf(parts))}, too much for one message: {bytes(MAX_BYTES)} is the most. Take something out and send it after
            this one.
          </p>
        )}
        {voice.clips.length > 0 && (
          <div className="max-h-[min(30dvh,10rem)] overflow-y-auto px-2 pt-2">
            <Clips label="Voice clips to send" clips={voice.clips} playable remove={voice.remove} />
          </div>
        )}
        {pictures.length + adding > 0 && (
          <div className="max-h-[min(30dvh,10.5rem)] overflow-y-auto px-3 pt-3">
            <Previews label="Pictures to send" pictures={pictures} adding={adding} remove={removePicture} />
          </div>
        )}
        {files.length > 0 && (
          <div className="max-h-[min(30dvh,10.5rem)] overflow-y-auto px-2 pt-2">
            <FileRows label="Files to send" files={files} remove={removeFile} />
          </div>
        )}
        {parts.some((part) => part.fleeting) && (
          <p role="status" className="px-4 pt-2 text-sm text-medium">
            This browser can't keep what you add here. It is lost when you close this page.
          </p>
        )}
        <p role="status" className="px-4 pt-3 text-sm text-medium wrap-anywhere empty:hidden">
          {notice}
        </p>
        <p role="status" className="px-4 pt-3 text-sm text-medium empty:hidden">
          {voice.notice}
        </p>
        {voice.state === "recording" && <RecordingBar since={voice.since} discard={voice.discard} />}
        {outbox && picker.choice}
        <div className={cn("flex flex-wrap items-end justify-end gap-1 p-0.5", !before && "ps-4")}>
          {before}
          {/* 16 px at least: under that an iPhone zooms in on it. */}
          <div
            className={cn(
              "relative grid min-w-0 flex-1 *:[grid-area:1/1]",
              // On a phone what you write has a line of its own.
              "max-sm:has-[textarea:not(:placeholder-shown)]:order-first max-sm:has-[textarea:not(:placeholder-shown)]:basis-full max-sm:has-[textarea:focus]:order-first max-sm:has-[textarea:focus]:basis-full",
              before && "max-sm:has-[textarea:not(:placeholder-shown)]:px-3.5 max-sm:has-[textarea:focus]:px-3.5",
              offered && "max-sm:order-first max-sm:basis-full",
            )}
          >
            <textarea
              ref={field}
              value={text}
              rows={1}
              disabled={!outbox}
              aria-label="Message"
              placeholder={outbox ? placeholder : "Sample data, nothing can be sent"}
              onChange={(event) => write(event.target.value)}
              onKeyDown={(event) => {
                if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || event.nativeEvent.isComposing) return;
                event.preventDefault();
                void send();
              }}
              className={cn(
                "max-h-[min(40dvh,12rem)] min-h-11 min-w-0 resize-none self-start overflow-y-auto bg-transparent py-2.5 text-base leading-6 outline-none placeholder:text-muted-foreground",
                offered && "placeholder:text-transparent",
              )}
            />
            {offered && (
              <Suggestion
                text={offered.text}
                className={before ? "max-sm:ps-3.5" : undefined}
                take={() => {
                  outbox?.takeSuggested(to, offered);
                  flushSync(() => setText(offered.text));
                  field.current?.focus();
                  field.current?.setSelectionRange(offered.text.length, offered.text.length);
                }}
                putAway={() => {
                  outbox?.putAway(to, offered.id);
                  field.current?.focus();
                }}
              />
            )}
          </div>
          {outbox && picker.button}
          {outbox && hears !== undefined && (
            // One button for both, so a second tap on the same spot ends it.
            <Button
              variant="icon"
              aria-label={voice.state === "recording" ? "Stop recording" : "Record a voice clip"}
              aria-busy={voice.state === "asking"}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => void (voice.state === "recording" ? voice.finish() : voice.start())}
              className={cn("rounded-full [&>svg]:size-5", voice.state === "recording" && "bg-white/12 text-foreground")}
            >
              {voice.state === "recording" ? (
                <Square aria-hidden fill="currentColor" className="scale-75" />
              ) : voice.state === "asking" ? (
                <LoaderCircle aria-hidden className="motion-safe:animate-spin" />
              ) : (
                <Mic aria-hidden />
              )}
            </Button>
          )}
          {!choose && (
            <Button
              variant="icon"
              aria-label="Send"
              disabled={cannotSend}
              onMouseDown={keepKeyboard}
              onClick={() => void send()}
              className="rounded-full bg-foreground text-background hover:bg-foreground/90 hover:text-background disabled:bg-white/8 disabled:text-muted-foreground disabled:opacity-100 [&>svg]:size-5"
            >
              <ArrowUp aria-hidden strokeWidth={2.4} />
            </Button>
          )}
        </div>
        {choose && (
          <div className="space-y-2.5 px-2.5 pt-1.5 pb-2.5">
            <p id={costs} className="px-1.5 text-sm text-medium wrap-anywhere empty:hidden">
              {busy.allowed ? lossOf(busy) && `If you interrupt: ${lossOf(busy)}` : busy.why}
            </p>
            <div className="flex flex-wrap gap-[0.5625rem] *:min-w-fit *:flex-1">
              <Button variant="primary" disabled={cannotSend} onMouseDown={keepKeyboard} onClick={() => void send()}>
                Send after this
              </Button>
              {busy.allowed && (
                <Button
                  aria-describedby={costs}
                  disabled={cannotSend}
                  onMouseDown={keepKeyboard}
                  onClick={() => void send(true)}
                >
                  Interrupt now
                </Button>
              )}
            </div>
          </div>
        )}
      </div>
    </footer>
  );
}

/** Where you write to a session. */
export const Composer = ({ view, outdated, floating }: { view: ThreadView; outdated: boolean; floating: ReactNode }) => (
  <TextBar
    to={view.thread.id}
    about={view.thread}
    placeholder="Message"
    hears={view.voice}
    kinds={view.files}
    busy={view.interrupt ?? null}
    suggested={view.suggested ?? null}
    outdated={outdated}
    floating={floating}
    before={<SessionSettings view={view} />}
  />
);

const NOTHING: readonly Unsent[] = [];
const NONE: ReadonlySet<string> = new Set();

/**
 * What you sent from here, until the thread itself has it. `arrived` is what it
 * has, and `waiting` what still waits there: new words for one of those are with it.
 */
export function OnTheWay({ to, about, arrived = NONE, waiting = NONE }: {
  to: string;
  about: About;
  arrived?: ReadonlySet<string>;
  waiting?: ReadonlySet<string>;
}) {
  const outbox = use(LoginContext)?.outbox;
  const sent = useSent(to, about);
  const all = useOutbox((from) => from.of(to), NOTHING);
  useEffect(() => {
    const over = all.filter((message) => arrived.has(message.id));
    if (over.length > 0) outbox?.remove(to, over.map((message) => message.id));
  }, [outbox, to, arrived, all]);
  const left = all.filter(({ id, rewords }) => !arrived.has(id) && !(rewords && waiting.has(rewords.message)));
  if (!outbox || left.length === 0) return null;
  return (
    <section aria-label="Sent from here" className="space-y-[1.125rem] pt-5">
      {left.some(({ state }) => state === "held" || state === "failed") && <Checking />}
      {left.map((message) => (
        <Sending
          key={message.id}
          to={to}
          message={message}
          repo={about.repo}
          retry={() => sent(outbox.retry(to, message.id))}
          remove={() => outbox.remove(to, [message.id])}
          putBack={() => {
            outbox.putBack(to, message.text);
            outbox.remove(to, [message.id]);
          }}
          leaveOut={(partId) => outbox.leaveOut(to, message.id, partId)}
        />
      ))}
    </section>
  );
}

/** As long as this is there, the bot is asked what became of them. */
function Checking() {
  useCheck();
  return null;
}

function Sending({ to, message, repo, retry, remove, putBack, leaveOut }: {
  to: string;
  message: Unsent;
  repo: string;
  retry: () => void;
  remove: () => void;
  /** For new words that came too late for the message they were for. */
  putBack: () => void;
  leaveOut: (partId: string) => void;
}) {
  const { text, clips, pictures, files, state, rewords } = message;
  const root = useRef<HTMLDivElement>(null);
  // You just sent it, so that is where you want to be. Not when you come back to an old one.
  const [fresh] = useState(state === "sending");
  useEffect(() => {
    if (fresh) root.current?.scrollIntoView({ block: "nearest" });
  }, [fresh]);
  return (
    <div ref={root} className="flex flex-col items-end gap-1.5 ps-8">
      <div
        data-project={projectColor(repo)}
        className={cn(
          "max-w-full space-y-2 rounded-[1.25rem_1.25rem_0.375rem_1.25rem] bg-bubble px-[0.9375rem] py-2.5 text-bubble-text",
          state !== "sent" && "opacity-70",
        )}
      >
        {text !== "" && <Markdown text={text} as="plain" />}
        {clips.length > 0 && (
          <Clips
            label="Voice clips"
            clips={clips}
            playable={state !== "sent"}
            // A clip without words would hold the rest back for good.
            remove={state === "failed" ? leaveOut : undefined}
          />
        )}
        {pictures.length > 0 && (
          <Previews label="Pictures" pictures={pictures} remove={state === "failed" ? leaveOut : undefined} />
        )}
        {files.length > 0 && <FileRows label="Files" files={files} remove={state === "failed" ? leaveOut : undefined} />}
      </div>
      <SendState message={message} />
      {state === "held" && <HeldChoices to={to} message={message} className="items-end" />}
      {(state === "failed" || state === "held") && (
        <div className="flex flex-wrap justify-end gap-2">
          {rewords ? (
            <Button onClick={putBack}>Put it back in the field</Button>
          ) : (
            <Button onClick={retry}>{message.asks ? "Send it now" : "Try again"}</Button>
          )}
          <Button variant="ghost" onClick={remove}>
            Remove
          </Button>
        </div>
      )}
    </div>
  );
}

/** How far it is, or why it did not get there. */
export function SendState({ message }: { message: Unsent }) {
  const { clips, state, problem } = message;
  return (
    <div role="status" className="max-w-full text-[0.8125rem] text-muted-foreground">
      {state === "sending" && (clips.length > 0 ? "Sending, and the bot writes out your voice" : "Sending")}
      {state === "sent" && "Sent"}
      {state === "failed" && (
        <p className="flex items-start gap-1.5 text-medium">
          <StatusIcon status={statusOf("failed")} hidden className="mt-px size-4" />
          <span className="min-w-0 wrap-anywhere">
            {problem !== UNKNOWN && <span className="font-semibold text-foreground">Not sent. </span>}
            {problem}
          </span>
        </p>
      )}
      {state === "held" && (
        <p className="flex items-start gap-1.5 text-medium">
          <StatusIcon status={statusOf("waiting")} hidden className="mt-px size-4" />
          <span className="min-w-0 wrap-anywhere">{heldText(message)}</span>
        </p>
      )}
    </div>
  );
}
