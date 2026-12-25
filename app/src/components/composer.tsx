import { ArrowUp, ExternalLink } from "lucide-react";
import {
  type ReactNode, type RefObject, use, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore,
} from "react";
import type { ThreadSummary } from "../../contract";
import { LoginContext } from "../lib/login";
import { useLeave, useSentNote } from "../lib/note";
import { type About, type Delivered, MAX_CHARS, type Unsent } from "../lib/outbox";
import { projectColor } from "../lib/project";
import { UNKNOWN } from "../lib/refused";
import { cn } from "../lib/utils";
import { DiscordLink } from "./links";
import { Markdown } from "./markdown";
import { Outdated } from "./page";
import { statusOf, StatusIcon } from "./status";
import { Button, buttonVariants } from "./ui/button";

/** Less than this is a browser's own bar that slides, and no keyboard. */
const KEYBOARD = 80;

/** For something that is being sent to `to`: says so, and leaves. */
function useSent(to: string, { title, repo }: About): (sent: Promise<Delivered>) => void {
  const note = useSentNote();
  const leave = useLeave();
  return (sent) => {
    note(to, { title, repo }, sent);
    leave();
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

/**
 * The bar at the bottom of a page where you write. `to`: see `Outbox`. Once you
 * sent it you are done here, so that leads back to where you came from.
 */
export function TextBar({ to, about, placeholder, start = "", before, outdated }: {
  to: string;
  about: About;
  placeholder: string;
  /** What is in it when you wrote nothing yet. */
  start?: string;
  /** On the left of what you write. */
  before?: ReactNode;
  outdated: boolean;
}) {
  const outbox = use(LoginContext)?.outbox;
  const sent = useSent(to, about);
  const [text, setText] = useState(() => (outbox && (outbox.draft(to) || start)) ?? "");
  const bar = useRef<HTMLElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  useAboveKeyboard(bar);
  // As high as the text, up to what the class allows.
  useLayoutEffect(() => {
    if (!field.current) return;
    field.current.style.height = "auto";
    field.current.style.height = `${field.current.scrollHeight}px`;
  }, [text]);

  const words = text.trim();
  const length = [...words].length;
  const tooLong = length > MAX_CHARS;
  const write = (next: string) => {
    setText(next);
    outbox?.keepDraft(to, next);
  };
  const send = () => {
    if (!outbox || words === "" || tooLong) return;
    sent(outbox.send(to, about, words));
    write("");
  };
  return (
    <footer
      ref={bar}
      className="pointer-events-none sticky bottom-[var(--note,0px)] z-10 space-y-2 bg-linear-to-t from-background from-60% px-2.5 pt-6 pb-[max(0.875rem,env(safe-area-inset-bottom))]"
    >
      {outdated && <Outdated />}
      <div className="pointer-events-auto rounded-3xl bg-muted shadow-[inset_0_1px_0_#ffffff0f] outline-foreground/45 has-[textarea:focus-visible]:outline-1">
        {tooLong && (
          <p role="status" className="px-4 pt-3 text-sm text-medium">
            {length.toLocaleString("en-US")} characters. {MAX_CHARS.toLocaleString("en-US")} is the most.
          </p>
        )}
        <div className={cn("flex items-end gap-1 p-0.5", !before && "ps-4")}>
          {before}
          {/* 16 px at least: under that an iPhone zooms in on it. */}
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
              send();
            }}
            className="max-h-[min(40dvh,12rem)] min-h-11 min-w-0 flex-1 resize-none overflow-y-auto bg-transparent py-2.5 text-base leading-6 outline-none placeholder:text-muted-foreground"
          />
          <Button
            variant="icon"
            aria-label="Send"
            disabled={!outbox || words === "" || tooLong}
            // The keyboard stays when it was there, and does not come when it was not.
            onMouseDown={(event) => event.preventDefault()}
            onClick={send}
            className="rounded-full bg-foreground text-background hover:bg-foreground/90 hover:text-background disabled:bg-white/8 disabled:text-muted-foreground disabled:opacity-100 [&>svg]:size-5"
          >
            <ArrowUp aria-hidden strokeWidth={2.4} />
          </Button>
        </div>
      </div>
    </footer>
  );
}

/** Where you write to a session. */
export const Composer = ({ thread, outdated }: { thread: ThreadSummary; outdated: boolean }) => (
  <TextBar
    to={thread.id}
    about={thread}
    placeholder="Message this session"
    outdated={outdated}
    before={
      <a
        href={thread.discord_url}
        target="_blank"
        rel="noopener noreferrer"
        aria-label="Open in Discord"
        className={cn(buttonVariants({ variant: "icon" }), "rounded-full [&>svg]:size-[1.125rem]")}
      >
        <ExternalLink aria-hidden />
      </a>
    }
  />
);

const NOTHING: readonly Unsent[] = [];
const never = () => () => {};

const NONE: ReadonlySet<string> = new Set();

/** What you sent from here, until the thread itself has it. `arrived` is what it has. */
export function OnTheWay({ to, about, discord = null, arrived = NONE }: {
  to: string;
  about: About;
  /** Where the thread is in Discord, null when there is none yet. */
  discord?: string | null;
  arrived?: ReadonlySet<string>;
}) {
  const outbox = use(LoginContext)?.outbox;
  const sent = useSent(to, about);
  const all = useSyncExternalStore(outbox?.subscribe ?? never, () => outbox?.of(to) ?? NOTHING);
  useEffect(() => {
    const over = all.filter((message) => arrived.has(message.id));
    if (over.length > 0) outbox?.remove(to, over.map((message) => message.id));
  }, [outbox, to, arrived, all]);
  const waiting = all.filter((message) => !arrived.has(message.id));
  if (!outbox || waiting.length === 0) return null;
  return (
    <section aria-label="Sent from here" className="space-y-[1.125rem] pt-5">
      {waiting.map((message) => (
        <Waiting
          key={message.id}
          message={message}
          repo={about.repo}
          discord={discord}
          retry={() => sent(outbox.retry(to, message.id))}
          remove={() => outbox.remove(to, [message.id])}
        />
      ))}
    </section>
  );
}

function Waiting({ message, repo, discord, retry, remove }: {
  message: Unsent;
  repo: string;
  discord: string | null;
  retry: () => void;
  remove: () => void;
}) {
  const { text, state, problem } = message;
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
          "max-w-full rounded-[1.25rem_1.25rem_0.375rem_1.25rem] bg-bubble px-[0.9375rem] py-2.5 text-bubble-text",
          state !== "sent" && "opacity-70",
        )}
      >
        <Markdown text={text} as="plain" />
      </div>
      <div role="status" className="max-w-full text-[0.8125rem] text-muted-foreground">
        {state === "sending" && "Sending"}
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
            <span className="min-w-0">This may hold a secret, so it was not sent yet.</span>
          </p>
        )}
      </div>
      {(state === "failed" || state === "held") && (
        <div className="flex flex-wrap justify-end gap-2">
          {state === "held" && discord && (
            <DiscordLink href={discord} variant="need">
              Answer in Discord
            </DiscordLink>
          )}
          <Button onClick={retry}>Try again</Button>
          <Button variant="ghost" onClick={remove}>
            Remove
          </Button>
        </div>
      )}
    </div>
  );
}
