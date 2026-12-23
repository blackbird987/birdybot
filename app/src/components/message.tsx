import { Check, Circle, FileText, KeyRound, Paperclip } from "lucide-react";
import type { ReactNode } from "react";
import { openActions } from "../lib/facts";
import { type ContentItem, isOpenQuestion } from "../lib/fold";
import { bytes } from "../lib/format";
import { cn } from "../lib/utils";
import { DiscordLink } from "./links";
import { Markdown } from "./markdown";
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
  }
  if (item.type === "answer") {
    if (item.untrusted) flags.push({ label: "To the other machine" });
    if (item.status === "failed") flags.push({ label: "Failed", bad: true });
    if (item.fallback) flags.push({ label: "Short notice instead of the answer" });
  }
  if (!item.delivered) {
    flags.push({ label: item.sendError ? `Not delivered: ${item.sendError}` : "Not delivered", bad: true });
  }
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

/** What was offered, and what was picked. */
function Choices({ item }: { item: ContentItem }) {
  const choices = item.buttons.filter((b) => b.choice);
  if (choices.length === 0) return null;
  return (
    <ul className="space-y-1.5 text-[0.9375rem]" aria-label={isOpenQuestion(item) ? "Choices" : "Choices, closed"}>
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
  return (
    <div className="min-w-0 space-y-3">
      {titled && (
        <h3 className="flex gap-2 text-[1.0625rem] leading-snug font-bold tracking-[-0.02em]">
          {/* The only colour of a card that means something here. */}
          {item.color === "red" && <StatusIcon status={statusOf("failed")} hidden className="mt-0.5 size-5" />}
          <span className="min-w-0 wrap-anywhere">{item.title}</span>
        </h3>
      )}
      {text && <Markdown text={text} as={item.type === "answer" ? "answer" : titled ? "inside" : "plain"} />}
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
      {item.type === "files" && (
        <ul className="space-y-1">
          {item.files.map(({ name, size }, n) => (
            <FileRow key={n} icon={<FileText aria-hidden />}>
              {name}
              {size !== undefined && `, ${bytes(size)}`}
            </FileRow>
          ))}
        </ul>
      )}
      {item.type === "said" && (item.attachments.length > 0 || item.envSummary) && (
        <ul className="space-y-1">
          {item.attachments.map((name, n) => (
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

/** Something that waits on the owner. You answer it in Discord, and the link says so. */
export function Ask({ item, discordUrl, children }: { item: ContentItem; discordUrl: string; children: ReactNode }) {
  const pick = isOpenQuestion(item);
  return (
    <div className="space-y-3.5 rounded-[1.125rem] bg-linear-to-b from-need-from to-need-to p-4 pt-[0.9375rem] text-need-text">
      <div className="flex gap-3 text-[0.96875rem] leading-[1.45]">
        <StatusIcon status={statusOf("waiting")} />
        <div className="min-w-0 flex-1 space-y-3">
          {children}
          {pick && <Choices item={item} />}
        </div>
      </div>
      <DiscordLink href={discordUrl} variant="need" className="w-full">
        {pick ? "Answer in Discord" : `${openActions(item).join(" or ")} in Discord`}
      </DiscordLink>
    </div>
  );
}
