import { MessageSquareQuote, Mic, X } from "lucide-react";
import { createContext, type ReactNode, use, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import type { AnswerItem, SaidItem } from "../lib/fold";
import { duration } from "../lib/format";
import { LoginContext, useOutbox } from "../lib/login";
import { countOf, MAX_REMARKS, nameOf, type Piece, type Pieces, PiecesContext, type Remark, type Remarks } from "../lib/pieces";
import { cn } from "../lib/utils";
import { Bar, FIELD, useGrowing } from "./bar";
import { Markdown } from "./markdown";
import { Button } from "./ui/button";
import { Clips, MicButton, RecordingBar, useVoice } from "./voice";

/*
 * Saying something about parts of an answer: you tap one, the field at the
 * bottom is for that until you let go of it, and what you said stands under it.
 * All of it goes in one message (composer.tsx).
 */

interface Marked {
  /** The event of the answer. */
  answer: number;
  piece: Piece;
  /** Go on in the field: you asked to write, and did not only point. */
  write: boolean;
}

interface Remarking {
  to: string;
  marked: Marked | null;
  /** The answer whose pieces are buttons now. */
  picking: number | null;
  /** You tapped another answer than the one you have remarks on. */
  other: boolean;
  mark(next: Marked): void;
  letGo(): void;
  pick(answer: number | null): void;
}

/** Null: nothing here can be replied to. */
export const RemarkingContext = createContext<Remarking | null>(null);
export const useRemarking = (): Remarking | null => use(RemarkingContext);

/** Around the messages of `to` and the bar under them. */
export function Remarking({ to, children }: { to: string; children: ReactNode }) {
  const outbox = use(LoginContext)?.outbox;
  const [marked, setMarked] = useState<Marked | null>(null);
  const [picking, setPicking] = useState<number | null>(null);
  const [other, setOther] = useState(false);
  const on = useOutbox((from) => from.draftRemarks(to)?.answer ?? null, null);
  // They were sent or dropped, so there is no other answer any more.
  if (other && on === null) setOther(false);

  const mark = useCallback(
    (next: Marked) => {
      const busyWith = outbox?.draftRemarks(to)?.answer ?? next.answer;
      setOther(busyWith !== next.answer);
      setMarked((was) =>
        busyWith !== next.answer || (was?.answer === next.answer && was.piece.from === next.piece.from) ? null : next,
      );
    },
    [outbox, to],
  );
  const letGo = useCallback(() => {
    if (marked && picking !== null) {
      document.querySelector<HTMLElement>(`[data-from="${marked.piece.from}"] > [data-remark]`)?.focus();
    }
    setMarked(null);
  }, [marked, picking]);
  const pick = useCallback((answer: number | null) => {
    setPicking(answer);
    setMarked(null);
  }, []);
  const active = marked !== null || picking !== null;
  useEffect(() => {
    if (!active) return;
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing || document.querySelector("dialog[open]")) return;
      if (marked) letGo();
      else pick(null);
    };
    document.addEventListener("keydown", escape);
    return () => document.removeEventListener("keydown", escape);
  }, [active, marked, letGo, pick]);
  const value = useMemo(
    () => (outbox ? { to, marked, picking, other, mark, letGo, pick } : null),
    [outbox, to, marked, picking, other, mark, letGo, pick],
  );
  return <RemarkingContext value={value}>{children}</RemarkingContext>;
}

/** The event of an answer you can make remarks on. The bot looks a piece up in what the session wrote then. */
const answerOf = ({ key, body, edited, untrusted }: AnswerItem): number | null => {
  const id = /^e(\d+)$/.exec(key)?.[1];
  return id === undefined || edited || untrusted || body === "" ? null : Number(id);
};

/** Around the text of an answer. `children` gets the button that makes its pieces buttons, or null. */
export function RemarksOn({ item, children }: { item: AnswerItem; children: (button: ReactNode) => ReactNode }) {
  const remarking = useRemarking();
  const answer = remarking && answerOf(item);
  const remarks = useOutbox((from) => (remarking ? from.draftRemarks(remarking.to) : null), null);
  const on = remarks?.answer === answer ? remarks : null;
  const pieces = useMemo<Pieces | null>(() => {
    if (!remarking || answer === null) return null;
    const { to, marked, picking, mark } = remarking;
    const from = marked?.answer === answer ? marked.piece.from : null;
    return {
      marked: from,
      picking: picking === answer,
      tap: (piece, write) => mark({ answer, piece, write }),
      under(at) {
        const remark = at === from ? undefined : on?.items.find((one) => one.piece.from === at);
        return remark && <OnPiece to={to} remark={remark} change={() => mark({ answer, piece: remark.piece, write: true })} />;
      },
    };
  }, [remarking, answer, on]);
  // With and without, what is in it stays what it was: it can become possible while you read it.
  return (
    <PiecesContext value={pieces}>
      {children(
        remarking && pieces && <Button
          variant="ghost"
          aria-pressed={pieces.picking}
          onClick={() => remarking.pick(pieces.picking ? null : answer)}
          className="-my-3 -ms-2 px-2 text-[0.8125rem] text-muted-foreground [&>svg]:size-[1.125rem]"
        >
          <MessageSquareQuote aria-hidden />
          {pieces.picking ? "Done" : "Reply to a part"}
        </Button>,
      )}
    </PiecesContext>
  );
}

/** What you said about a piece, right under it. */
function OnPiece({ to, remark: { piece, text, clip }, change }: { to: string; remark: Remark; change: () => void }) {
  const outbox = use(LoginContext)?.outbox;
  const name = nameOf(piece.text);
  return (
    <div role="group" aria-label="Your remark" className="relative my-2 border-s-3 border-project ps-3 text-[0.9375rem]">
      {text !== "" && <p>{text}</p>}
      {clip && <Clips label="Your voice clip" clips={[clip]} playable />}
      <div className="-ms-3 flex flex-wrap">
        <Button variant="ghost" aria-label={`Change your remark on: ${name}`} onClick={change}>
          Change
        </Button>
        <Button variant="ghost" aria-label={`Remove your remark on: ${name}`} onClick={() => outbox?.dropRemarks(to, piece)}>
          Remove
        </Button>
      </div>
    </div>
  );
}

/** The bar while a piece is marked. What you write is kept at every letter, so letting go loses nothing. */
export function RemarkBar({ marked: { answer, piece, write }, hears, outdated, floating }: {
  marked: Marked;
  /** See `TextBar`. */
  hears: boolean | undefined;
  outdated: boolean;
  floating?: ReactNode;
}) {
  const outbox = use(LoginContext)?.outbox;
  const { to, letGo } = useRemarking()!;
  const remarks = useOutbox((from) => from.draftRemarks(to), null);
  const mine = remarks?.answer === answer ? remarks.items.find((one) => one.piece.from === piece.from) : undefined;
  const full = !mine && (remarks?.items.length ?? 0) >= MAX_REMARKS;
  const part = useMemo(() => ({ answer, piece }), [answer, piece]);
  const voice = useVoice(to, hears ?? false, part);
  const [text, setText] = useState(mine?.text ?? "");
  const field = useRef<HTMLTextAreaElement>(null);
  const about = useId();
  useGrowing(field, text);
  useEffect(() => {
    if (write) field.current?.focus();
  }, [write]);
  const clip = mine?.clip ?? null;
  const add = async () => {
    // Too short to keep, so you decide again.
    if (voice.state === "recording" && !(await voice.finish())) return;
    letGo();
  };
  return (
    <Bar floating={floating} outdated={outdated}>
      <div className="flex items-start gap-2 ps-4 pt-0.5 pe-0.5">
        <div className="min-w-0 flex-1 pt-2.5">
          <div role="status">
            <h2 className="text-[0.9375rem] font-semibold">Remark on this</h2>
          </div>
          <p id={about} className="truncate text-sm text-muted-foreground">
            {nameOf(piece.text)}
          </p>
        </div>
        <Button variant="icon" aria-label="Close this remark" onClick={letGo} className="rounded-full [&>svg]:size-5">
          <X aria-hidden />
        </Button>
      </div>
      {full ? (
        <p role="status" className="px-4 pt-2 pb-3.5 text-sm text-medium">
          {countOf(MAX_REMARKS)} is the most in one message. Send those first.
        </p>
      ) : (
        <>
          {clip?.fleeting && (
            <p role="status" className="px-4 pt-2 text-sm text-medium">
              This browser can't keep what you add here. It is lost when you close this page.
            </p>
          )}
          <p role="status" className="px-4 pt-2 text-sm text-medium empty:hidden">
            {voice.notice}
          </p>
          {voice.state === "recording" && <RecordingBar since={voice.since} discard={voice.discard} />}
          <div className="flex flex-wrap items-end gap-1 px-0.5 pb-0.5 ps-4">
            {clip ? (
              <div className="flex-1 py-1.5">
                <Clips label="Your remark" clips={[clip]} playable remove={() => outbox?.dropRemarks(to, piece)} />
              </div>
            ) : (
              <textarea
                ref={field}
                value={text}
                rows={1}
                disabled={voice.state === "recording"}
                aria-label="Remark on this"
                aria-describedby={about}
                placeholder="Your remark"
                onChange={(event) => {
                  setText(event.target.value);
                  outbox?.remark(to, answer, piece, event.target.value);
                }}
                onKeyDown={(event) => {
                  if (event.key !== "Enter" || !(event.ctrlKey || event.metaKey) || event.nativeEvent.isComposing || !mine) return;
                  event.preventDefault();
                  void add();
                }}
                className={cn(FIELD, "flex-1")}
              />
            )}
            {hears !== undefined && !clip && text === "" && <MicButton voice={voice} />}
            <Button
              variant="primary"
              disabled={(!mine && voice.state !== "recording") || voice.state === "asking"}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => void add()}
              className="rounded-full"
            >
              Add remark
            </Button>
          </div>
        </>
      )}
    </Bar>
  );
}

/** Above the field, as long as there are remarks. `send` is null when the buttons under the field do that. */
export function RemarksRow({ remarks, earlier, send, disabled, drop }: {
  remarks: Remarks;
  /** They are on an answer that is not the last one any more. */
  earlier: boolean;
  send: (() => void) | null;
  disabled: boolean;
  drop: () => void;
}) {
  const other = useRemarking()?.other ?? false;
  const [sure, setSure] = useState(false);
  const count = countOf(remarks.items.length);
  return (
    <div role="group" aria-label="Your remarks" className="space-y-1.5 border-b border-foreground/8 p-2.5">
      <p role="status" className="px-1.5 text-sm text-medium empty:hidden">
        {other
          ? `You have ${count} on another answer. Send or remove them first.`
          : earlier && "They are about an earlier answer than the last one."}
      </p>
      <div className="flex flex-wrap items-center gap-1.5">
        {sure ? (
          <>
            <Button onClick={drop} className="flex-1">
              Remove {count}
            </Button>
            <Button variant="ghost" onClick={() => setSure(false)}>
              Keep
            </Button>
          </>
        ) : (
          <>
            {send ? (
              <Button variant="primary" disabled={disabled} onMouseDown={(event) => event.preventDefault()} onClick={send} className="flex-1">
                Send {count}
              </Button>
            ) : (
              <p className="flex-1 px-1.5 text-[0.9375rem] font-semibold">{count} to send</p>
            )}
            <Button variant="ghost" aria-label={`Remove ${count}`} onClick={() => setSure(true)}>
              Remove
            </Button>
          </>
        )}
      </div>
    </div>
  );
}

/** A piece and what was said about it, in a message. */
const Quoted = ({ piece, children }: { piece: string; children: ReactNode }) => (
  <>
    <p className="line-clamp-2 border-s-2 border-current/40 ps-2.5 text-sm opacity-75 wrap-anywhere">{nameOf(piece)}</p>
    {children}
  </>
);

/** Remarks that the session has. */
export const SaidRemarks = ({ remarks: { items, text } }: { remarks: NonNullable<SaidItem["remarks"]> }) => (
  <>
    <ul aria-label="Remarks" className="space-y-3">
      {items.map((one, at) => (
        <li key={at} className="space-y-1">
          <Quoted piece={one.piece}>
            <Markdown text={one.text} as="said" />
          </Quoted>
        </li>
      ))}
    </ul>
    {text !== "" && <Markdown text={text} as="said" />}
  </>
);

/** Those that are on their way, or could not go. `leaveOut` takes one out of the message. */
export const SentRemarks = ({ remarks: { items }, playable, leaveOut }: {
  remarks: Remarks;
  playable: boolean;
  leaveOut?: ((id: string) => void) | undefined;
}) => (
  <ul aria-label="Remarks" className="space-y-3">
    {items.map(({ id, piece, text, clip }) => (
      <li key={id} className="space-y-1">
        <Quoted piece={piece.text}>
          {text !== "" && <Markdown text={text} as="plain" />}
          {clip && (playable ? <Clips label="Voice clip" clips={[clip]} playable /> : <SpokenLine seconds={clip.seconds} />)}
          {leaveOut && (
            <Button variant="ghost" aria-label={`Leave out the remark on: ${nameOf(piece.text)}`} onClick={() => leaveOut(id)} className="-ms-3">
              Leave out
            </Button>
          )}
        </Quoted>
      </li>
    ))}
  </ul>
);

const SpokenLine = ({ seconds }: { seconds: number }) => (
  <p className="flex items-center gap-1.5 text-sm">
    <Mic aria-hidden className="size-4 shrink-0" />
    Voice clip, {duration(seconds)}
  </p>
);

/** `3 remarks`, for a list. */
export const RemarksLine = ({ remarks }: { remarks: Remarks }) => (
  <p className="mt-0.5 flex items-center gap-1.5 text-[0.9375rem] text-muted-foreground">
    <MessageSquareQuote aria-hidden className="size-4 shrink-0" />
    {countOf(remarks.items.length)}
  </p>
);
