import { Check, Circle, KeyRound, Paperclip } from "lucide-react";
import { createContext, type ReactNode, use, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { type ContentItem, isOpenQuestion } from "../lib/fold";
import { onlySample } from "../lib/login";
import { newId } from "../lib/outbox";
import { Refused, whyNotSent } from "../lib/refused";
import { cn } from "../lib/utils";
import { LATE } from "./away";
import { Gallery } from "./gallery";
import { AnswerText, Markdown } from "./markdown";
import { SaidRemarks } from "./remarks";
import { SentFile } from "./sent-files";
import { statusOf, StatusIcon } from "./status";

/** Everything about a message that its text does not say. `bad` is what went wrong. */
function flagsOf(item: ContentItem): { label: string; bad?: boolean }[] {
  const flags: { label: string; bad?: boolean }[] = [];
  if (item.type === "said") {
    if (item.untrusted) flags.push({ label: "From the other machine, not trusted" });
    if (item.automated && !item.untrusted) flags.push({ label: "Automated prompt" });
    if (item.unattributed) flags.push({ label: "Sender unknown" });
    if (item.testWebhook) flags.push({ label: "Test message" });
    if (item.voice) flags.push({ label: "Voice note" });
    if (item.ref) flags.push({ label: "With a quoted message" });
    if (item.cancelled) flags.push({ label: "Cancelled before the session got it" });
  }
  if (item.type === "answer") {
    if (item.untrusted) flags.push({ label: "To the other machine" });
    if (item.status === "failed") flags.push({ label: "Failed", bad: true });
    if (item.fallback) flags.push({ label: "Short notice instead of the answer" });
  }
  if (!item.delivered) {
    flags.push({ label: item.sendError ? `Not delivered: ${item.sendError}` : "Not delivered", bad: true });
  }
  if (item.late) flags.push({ label: LATE });
  if (item.edited) flags.push({ label: "Edited" });
  return flags;
}

export function Flags({ item, className }: { item: ContentItem; className?: string }) {
  const flags = flagsOf(item);
  if (flags.length === 0) return null;
  return (
    <ul className={cn("flex flex-wrap gap-1.5", className)}>
      {flags.map(({ label, bad }) => (
        <li
          key={label}
          className="inline-flex min-w-0 items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[0.8125rem] text-medium"
        >
          {bad && <StatusIcon status={statusOf("failed")} hidden className="size-3.5" />}
          <span className="min-w-0 wrap-anywhere">{label}</span>
        </li>
      ))}
    </ul>
  );
}

function FileRow({ icon, children }: { icon: ReactNode; children: ReactNode }) {
  return (
    <li className="flex items-start gap-2 text-[0.92em] opacity-80 [&_svg]:mt-[0.2em] [&_svg]:size-4 [&_svg]:shrink-0">
      {icon}
      <span className="min-w-0 wrap-anywhere">{children}</span>
    </li>
  );
}

/** Those of `files` that are no picture you can see, with their place among all of them. */
const others = <T,>(files: readonly T[], { pictures }: { pictures: readonly { at: number }[] }): [at: number, file: T][] =>
  [...files.entries()].filter(([n]) => !pictures.some(({ at }) => at === n));

/** What was offered, and what was picked, once that is over. */
function Choices({ item }: { item: ContentItem }) {
  const choices = item.buttons.filter((b) => b.choice);
  if (choices.length === 0) return null;
  return (
    <ul className="space-y-1.5 text-[0.9375rem]" aria-label="Choices, closed">
      {choices.map(({ data, label, picked }) => {
        const Icon = picked ? Check : Circle;
        return (
          <li key={data} className="flex items-start gap-2.5 [&_svg]:mt-[0.3em] [&_svg]:size-3.5 [&_svg]:shrink-0">
            <Icon aria-hidden />
            <span className={cn("min-w-0 wrap-anywhere", picked && "font-semibold")}>
              {label}
              {picked && " (picked)"}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** The inside of a message. What it asks of the owner is up to `Ask`. */
export function MessageBody({ item, text = item.body }: { item: ContentItem; text?: string }) {
  const titled = item.type === "card" && item.title !== "";
  const files = item.type === "files" ? others(item.files, item) : [];
  const attached = item.type === "said" ? others(item.attachments, item) : [];
  return (
    <div className="min-w-0 space-y-3">
      {/* What is written with a picture is about it, and what is in a card is not. */}
      {item.type !== "card" && <Gallery item={item} />}
      {titled && (
        <h3 className="flex gap-2 text-[1.0625rem] leading-snug font-bold tracking-[-0.02em]">
          {/* The only colour of a card that means something here. */}
          {item.color === "red" && <StatusIcon status={statusOf("failed")} hidden className="mt-0.5 size-5" />}
          <span className="min-w-0 wrap-anywhere">{item.title}</span>
        </h3>
      )}
      {text && item.type === "answer" && <AnswerText id={item.key} text={text} />}
      {item.type === "said" && item.remarks && <SaidRemarks remarks={item.remarks} />}
      {text && item.type !== "answer" && !(item.type === "said" && item.remarks) && (
        <Markdown text={text} as={titled ? "inside" : item.type === "said" && !item.automated ? "said" : "plain"} />
      )}
      {item.type === "answer" && item.errorText && (
        <pre
          tabIndex={0}
          aria-label="Error"
          className="overflow-x-auto rounded-[0.875rem] border border-fail/40 bg-fail-card p-3.5 font-mono text-[0.8rem] leading-[1.7]"
        >
          {item.errorText}
        </pre>
      )}
      {item.type === "card" && item.fields.length > 0 && (
        <dl className="space-y-3 border-s-2 border-rail ps-3.5">
          {item.fields.map(([name, value], n) => (
            <div key={n}>
              <dt className="text-[0.8125rem] font-semibold text-muted-foreground wrap-anywhere">{name}</dt>
              <dd>
                <Markdown text={value} as={titled ? "inside" : "plain"} />
              </dd>
            </div>
          ))}
        </dl>
      )}
      {item.type === "card" && <Gallery item={item} />}
      {files.length > 0 && (
        <ul className="space-y-1">
          {files.map(([n, file]) => (
            <SentFile key={n} item={item} at={n} file={file} />
          ))}
        </ul>
      )}
      {item.type === "said" && (attached.length > 0 || item.envSummary) && (
        <ul className="space-y-1">
          {attached.map(([n, name]) => (
            <FileRow key={n} icon={<Paperclip aria-hidden />}>
              {name}
            </FileRow>
          ))}
          {item.envSummary && <FileRow icon={<KeyRound aria-hidden />}>{item.envSummary}</FileRow>}
        </ul>
      )}
      {!isOpenQuestion(item) && <Choices item={item} />}
      {item.type === "card" && item.footer && <p className="text-[0.8125rem] text-muted-foreground">{item.footer}</p>}
    </div>
  );
}

/** Answers an open question of this thread: a tap's own id, and the button. Rejects when it did not count. */
export type Pick = (id: string, button: string) => Promise<unknown>;
export const PickContext = createContext<Pick>(onlySample);

/** What became of a tap on an answer. Once per question, also where its answers are there twice. */
function useTap() {
  const pick = use(PickContext);
  /** One id per answer, so a second try is still the same tap. */
  const ids = useRef(new Map<string, string>());
  const [tapped, setTapped] = useState<string | null>(null);
  const [state, setState] = useState<"open" | "sending" | "sent" | "stale">("open");
  const [problem, setProblem] = useState<string | null>(null);
  const answer = async (button: string) => {
    const id = ids.current.get(button) ?? newId();
    ids.current.set(button, id);
    setTapped(button);
    setState("sending");
    setProblem(null);
    try {
      await pick(id, button);
      // Until the page brings the pick itself.
      setState("sent");
    } catch (error) {
      setState(error instanceof Refused && error.code === "stale" ? "stale" : "open");
      setProblem(whyNotSent(error));
    }
  };
  return { tapped, state, problem, answer };
}

/** The answers of an open question, to tap. `beside`: next to each other where they fit. */
function Answers({ item, tap: { tapped, state, problem, answer }, beside = false }: { item: ContentItem; tap: ReturnType<typeof useTap>; beside?: boolean }) {
  return (
    <div className="space-y-2.5">
      <ul className={beside ? "flex flex-wrap gap-2" : "space-y-2"} aria-label="Choices">
        {item.buttons.map(({ data, label, choice }) => {
          if (!choice) return null;
          const on = tapped === data && (state === "sending" || state === "sent");
          const Icon = on && state === "sent" ? Check : Circle;
          return (
            <li key={data} className={cn(beside && "min-w-0 grow basis-[9rem]")}>
              <button
                type="button"
                disabled={state !== "open"}
                onClick={() => void answer(data)}
                className={cn(
                  "flex min-h-11 w-full items-start gap-2.5 rounded-[0.8125rem] border border-need/45 bg-need/8 px-3.5 py-2.5 text-start text-[0.9375rem] leading-6 font-medium transition-colors enabled:hover:bg-need/16 [&_svg]:mt-[0.3em] [&_svg]:size-3.5 [&_svg]:shrink-0 [&_svg]:text-need",
                  on ? "border-need bg-need/16" : "disabled:opacity-50",
                )}
              >
                <Icon aria-hidden />
                <span className="min-w-0 wrap-anywhere">{label}</span>
              </button>
            </li>
          );
        })}
      </ul>
      <p role="status" className="text-sm empty:hidden">
        {state === "sending" && "Sending your answer"}
        {state === "sent" && "Sent"}
        {problem}
      </p>
    </div>
  );
}

/** A question for the owner, with its answers to tap. `under`: the place under an open page it came with, see `useUnderPage`. */
export function Ask({ item, under = null, children }: { item: ContentItem; under?: Element | null; children: ReactNode }) {
  const tap = useTap();
  return (
    <div className="space-y-3.5 rounded-[1.125rem] bg-linear-to-b from-need-from to-need-to p-4 pt-[0.9375rem] text-need-text">
      <div className="flex gap-3 text-[0.96875rem] leading-[1.45]">
        <StatusIcon status={statusOf("waiting")} />
        <div className="min-w-0 flex-1 space-y-3">{children}</div>
      </div>
      <Answers item={item} tap={tap} />
      {under &&
        createPortal(
          <div className="space-y-2.5 text-[0.9375rem] leading-snug text-need-text">
            {children}
            <Answers item={item} tap={tap} beside />
          </div>,
          under,
        )}
    </div>
  );
}

/** Under an open page whose question is over: what was picked, here or anywhere else. */
export function PickedUnder({ item, under }: { item: ContentItem; under: Element | null }) {
  const picked = item.buttons.find((button) => button.choice && button.picked);
  if (!under || !picked) return null;
  return createPortal(
    <p role="status" className="text-[0.9375rem] text-medium wrap-anywhere">
      Picked: {picked.label}
    </p>,
    under,
  );
}
