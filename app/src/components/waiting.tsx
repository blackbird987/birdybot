import { type ReactNode, use, useEffect, useId, useRef, useState } from "react";
import type { AttachmentInfo, InterruptOffer, WaitingMessage } from "../../contract";
import { type ThreadView, useData } from "../lib/data";
import { CHANGE, SESSION } from "../lib/doing";
import { bytes, since } from "../lib/format";
import { LoginContext, onlySample, useOutbox } from "../lib/login";
import { goesByItself, isLate, MAX_CHARS, needsYes, type Unsent } from "../lib/outbox";
import { lossOf, wordless } from "../lib/queue";
import { type Act, type Acting, type Option, Options, useActing } from "./acting";
import { SendState } from "./composer";
import { HeldChoices } from "./held";
import { Markdown } from "./markdown";
import { statusOf, StatusIcon } from "./status";
import { Button } from "./ui/button";

/*
 * What waits until the session is done with what it does now. Until then it can
 * still be changed, taken back or sent right away. When one of those comes too
 * late the bot says so, and words that were typed here are never thrown away.
 */

type Action = WaitingMessage["can"][number];

const WORDS = { send_now: SESSION.send_now, cancel_waiting: SESSION.cancel_waiting, change: CHANGE };
const NOTHING: readonly Unsent[] = [];

/** Something that was typed for a message, or taken back with it. */
interface Kept {
  id: string;
  text: string;
  files: readonly AttachmentInfo[];
}

const names = (files: readonly AttachmentInfo[]): string => files.map((file) => file.name).join(", ");

const CARD = "space-y-3 rounded-[1.125rem] border bg-card p-4 outline-none";

const Words = ({ text }: { text: string }) => (
  <div className="max-h-[40dvh] overflow-y-auto text-[0.9375rem]">
    <Markdown text={text} as="plain" />
  </div>
);

/** Words that did not go to the session, with a way to use them again. */
function Again({ title, kept: { text, files }, onBack, onLeave }: {
  title: string;
  kept: Kept;
  onBack: () => void;
  onLeave: () => void;
}) {
  return (
    <li className={CARD}>
      <p role="status" className="text-[0.9375rem] font-semibold">
        {title}
      </p>
      {text !== "" && <Words text={text} />}
      {files.length > 0 && (
        <p className="text-sm text-medium wrap-anywhere">
          {names(files)} went with it. Add {files.length === 1 ? "it" : "them"} again if you still want that.
        </p>
      )}
      <div className="flex flex-wrap gap-[0.5625rem] *:min-w-fit *:flex-1">
        {text !== "" && <Button onClick={onBack}>Put it back in the field</Button>}
        <Button variant="ghost" onClick={onLeave}>
          {text === "" ? "Got it" : "Leave it"}
        </Button>
      </div>
    </li>
  );
}

/** A field for the new words, in the place of the old ones. */
function Change({ text, onText, onSave, onCancel }: {
  text: string;
  onText: (text: string) => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  const field = useRef<HTMLTextAreaElement>(null);
  const said = useId();
  useEffect(() => {
    const box = field.current;
    box?.focus();
    box?.setSelectionRange(box.value.length, box.value.length);
  }, []);
  /** The field goes away, and the card it is in stays. */
  const leave = (then: () => void) => {
    field.current?.closest("li")?.focus({ preventScroll: true });
    then();
  };
  const length = [...text.trim()].length;
  const cannot = length === 0 || length > MAX_CHARS;
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!cannot) leave(onSave);
      }}
    >
      {/* 16 px at least: under that an iPhone zooms in on it. */}
      <textarea
        ref={field}
        value={text}
        rows={3}
        aria-label="New words"
        aria-describedby={said}
        onChange={(event) => onText(event.target.value)}
        onKeyDown={(event) => {
          if (event.nativeEvent.isComposing) return;
          if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) event.currentTarget.form?.requestSubmit();
          else if (event.key !== "Escape") return;
          else leave(onCancel);
          event.preventDefault();
        }}
        className="field-sizing-content max-h-[40dvh] min-h-20 w-full resize-none overflow-y-auto rounded-xl bg-muted px-3.5 py-2.5 text-base leading-6"
      />
      <p id={said} className="text-sm text-medium empty:hidden">
        {length > MAX_CHARS &&
          `${length.toLocaleString("en-US")} characters. ${MAX_CHARS.toLocaleString("en-US")} is the most.`}
      </p>
      <div className="flex flex-wrap gap-[0.5625rem] *:min-w-fit *:flex-1">
        <Button type="submit" variant="primary" disabled={cannot}>
          Save
        </Button>
        <Button onClick={() => leave(onCancel)}>Keep it as it was</Button>
      </div>
    </form>
  );
}

function One({ message, text, interrupt, acting, onChange, children }: {
  message: WaitingMessage;
  text: string;
  interrupt: InterruptOffer | null;
  acting: Acting<Action>;
  /** Left out where nothing can be sent. */
  onChange?: (() => void) | undefined;
  /** In the place of its words and its buttons, while they are being changed. */
  children?: ReactNode;
}) {
  const place = useRef<HTMLLIElement>(null);
  const now = useData().now();
  const { id, by, attachments, state, can } = message;
  const lost = interrupt && lossOf(interrupt);
  const options = can.flatMap((action): Option<Action>[] => {
    const option = { action, target: id, from: id, words: WORDS[action] };
    if (action === "change") return onChange ? [{ ...option, open: onChange }] : [];
    if (action !== "send_now") return [option];
    // Nothing is asked when nothing but the turn itself ends with it.
    return [{ ...option, confirm: lost === null ? null : { title: "Interrupt what runs now?", text: lost, yes: "Send it now", no: "Not now" } }];
  });
  const without = wordless(message);
  return (
    <li ref={place} tabIndex={-1} className={CARD}>
      {children ?? (
        <>
          {text === "" ? without && <p className="text-[0.9375rem] wrap-anywhere">{without}</p> : <Words text={text} />}
          {attachments.length > 0 && (
            <ul aria-label="Goes with it" className="space-y-0.5 text-sm text-medium">
              {attachments.map((file, n) => (
                <li key={n} className="wrap-anywhere">
                  {file.name}
                  {file.size !== null && <span className="text-muted-foreground">, {bytes(file.size)}</span>}
                </li>
              ))}
            </ul>
          )}
          <p className="text-[0.8125rem] text-muted-foreground">
            {state === "next" && "Goes as soon as what runs now has stopped. "}
            {state === "changing" && "Stays here until the bot has its new words. "}
            {by === null ? "Sent" : `Sent by ${by}`} {since(message.since, now)}
          </p>
          <Options acting={acting} options={options} place={place} />
        </>
      )}
    </li>
  );
}

/** Of one session. Also there while nothing waits: something can just have been taken back. */
export function Waiting({ view }: { view: ThreadView }) {
  const { thread, waiting = [], interrupt = null, refresh } = view;
  const { id: to, title, repo } = thread;
  const login = use(LoginContext);
  const outbox = login?.outbox;
  const heading = useId();
  const changes = useOutbox((from) => from.of(to), NOTHING).filter((m) => m.rewords !== null);
  const [cancelled, setCancelled] = useState<readonly Kept[]>([]);
  const [editing, setEditing] = useState<(Kept & { revision: number }) | null>(null);
  /** What the bot took a moment ago, until it says that itself. */
  const [taken, setTaken] = useState<{ id: string; revision: number; text: string } | null>(null);
  const textOf = (m: WaitingMessage) => (taken?.id === m.id && taken.revision === m.revision ? taken.text : m.text);

  const act: Act<Action> = async (tap, { action, target }) => {
    if (!login || action === "change") return onlySample();
    const message = waiting.find((m) => m.id === target);
    await login.act(to, tap, { action, target, from: null }).finally(refresh);
    if (action === "cancel_waiting" && message) {
      setCancelled((all) => [...all, { id: target, text: textOf(message), files: message.attachments }]);
    }
  };
  const acting = useActing(act, {
    said: JSON.stringify(waiting),
    busy: () => false,
    target: (action, from) => (waiting.some((m) => m.id === from && m.can.includes(action)) ? (from ?? null) : null),
  });
  const save = async ({ id, revision, text }: Kept & { revision: number }, old: string) => {
    const words = text.trim();
    setEditing(null);
    if (!outbox || words === old.trim()) return;
    const { state } = await outbox.reword(to, { title, repo }, { message: id, revision }, words);
    if (state === "sent") setTaken({ id, revision, text: words });
    refresh();
  };
  const edit = ({ id, revision }: WaitingMessage, text: string) => setEditing({ id, revision, text, files: [] });
  const putBack = (text: string) => outbox?.putBack(to, text);

  const { attempt } = acting;
  // Of one that is not here any more nobody else would say why it did not count.
  const late = attempt?.problem && !waiting.some((m) => m.id === attempt.option.from) ? attempt.problem : null;
  const lost = editing && !waiting.some((m) => m.id === editing.id && m.can.includes("change")) ? editing : null;
  const gone = cancelled.filter(({ id }) => !waiting.some((m) => m.id === id));
  if (waiting.length === 0 && gone.length === 0 && late === null && lost === null) return null;
  return (
    <section aria-labelledby={heading} className="space-y-2.5 pt-6">
      <h2 id={heading} className="flex items-center gap-2 text-sm font-semibold text-medium">
        <StatusIcon status={statusOf("queued")} hidden className="size-4" />
        {waiting.length > 0 ? "Waiting until this is done" : "Not waiting any more"}
      </h2>
      {waiting.length > 0 && interrupt?.allowed === false && interrupt.why && (
        <p className="text-sm text-muted-foreground wrap-anywhere">{interrupt.why}</p>
      )}
      {late !== null && (
        <p role="status" className="text-[0.9375rem] wrap-anywhere">
          {late}
        </p>
      )}
      <ul className="space-y-2.5">
        {lost && (
          <Again
            title="This one can't be changed any more. Your new words are still here."
            kept={{ ...lost, files: [] }}
            onBack={() => {
              putBack(lost.text);
              setEditing(null);
            }}
            onLeave={() => setEditing(null)}
          />
        )}
        {gone.map((kept) => {
          const leave = () => setCancelled((all) => all.filter(({ id }) => id !== kept.id));
          return (
            <Again
              key={kept.id}
              title="Cancelled. The session did not get it."
              kept={kept}
              onBack={() => {
                putBack(kept.text);
                leave();
              }}
              onLeave={leave}
            />
          );
        })}
        {waiting.map((message) => {
          const change = changes.findLast((m) => m.rewords?.message === message.id);
          const open = editing?.id === message.id && editing !== lost ? editing : null;
          return (
            <One
              key={message.id}
              message={message}
              text={textOf(message)}
              interrupt={interrupt}
              acting={acting}
              onChange={outbox && (() => edit(message, textOf(message)))}
            >
              {open ? (
                <Change
                  text={open.text}
                  onText={(text) => setEditing({ ...open, text })}
                  onSave={() => void save(open, textOf(message))}
                  onCancel={() => setEditing(null)}
                />
              ) : (
                change && (
                  <>
                    <Words text={change.text} />
                    <SendState message={change} />
                    {change.state === "held" && <HeldChoices to={to} message={change} />}
                    <div className="flex flex-wrap gap-[0.5625rem] *:min-w-fit *:flex-1 empty:hidden">
                      {change.state === "failed" && (
                        <>
                          {goesByItself(change) || isLate(change) ? (
                            <Button onClick={() => void outbox?.retry(to, change.id).finally(refresh)}>
                              {needsYes(change) ? "Send it now" : "Try again"}
                            </Button>
                          ) : (
                            <Button onClick={() => edit(message, change.text)}>Change it again</Button>
                          )}
                          <Button variant="ghost" onClick={() => outbox?.remove(to, [change.id])}>
                            Keep it as it was
                          </Button>
                        </>
                      )}
                    </div>
                    {change.state === "held" && (
                      <Options
                        acting={acting}
                        options={[{ action: "cancel_waiting", target: message.id, from: message.id, words: WORDS.cancel_waiting }]}
                      />
                    )}
                  </>
                )
              )}
            </One>
          );
        })}
      </ul>
    </section>
  );
}
