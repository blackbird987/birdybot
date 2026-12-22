import { Check, Circle, FileText, KeyRound, Paperclip } from "lucide-react";
import type { ReactNode } from "react";
import type { CardColor } from "../../contract";
import { openActions } from "../lib/facts";
import { type ContentItem, isOpenQuestion } from "../lib/fold";
import { bytes } from "../lib/format";
import { cn } from "../lib/utils";
import { Markdown } from "./markdown";
import { DiscordLink } from "./links";
import { Badge, type Tone } from "./ui/badge";

/** Everything about a message that its text does not say. */
export function flagsOf(item: ContentItem): { label: string; tone?: Tone }[] {
  const flags: { label: string; tone?: Tone }[] = [];
  if (item.type === "said") {
    if (item.untrusted) flags.push({ label: "From the other machine, not trusted", tone: "warning" });
    if (item.automated && !item.untrusted) flags.push({ label: "Automated prompt" });
    if (item.unattributed) flags.push({ label: "Sender unknown", tone: "warning" });
    if (item.testWebhook) flags.push({ label: "Test message" });
    if (item.voice) flags.push({ label: "Voice note" });
    if (item.ref) flags.push({ label: "With a quoted message" });
  }
  if (item.type === "answer") {
    if (item.untrusted) flags.push({ label: "To the other machine" });
    if (item.status === "failed") flags.push({ label: "Failed", tone: "critical" });
    if (item.fallback) flags.push({ label: "Short notice instead of the answer", tone: "warning" });
  }
  if (!item.delivered) {
    flags.push({ label: item.sendError ? `Not delivered: ${item.sendError}` : "Not delivered", tone: "critical" });
  }
  if (item.edited) flags.push({ label: "Edited" });
  return flags;
}

export function Flags({ item, className }: { item: ContentItem; className?: string }) {
  const flags = flagsOf(item);
  if (flags.length === 0) return null;
  return (
    <div className={cn("flex flex-wrap gap-1.5", className)}>
      {flags.map(({ label, tone }) => (
        <Badge key={label} tone={tone}>
          {label}
        </Badge>
      ))}
    </div>
  );
}

const EDGE: Record<CardColor, string> = {
  green: "border-s-good",
  gold: "border-s-warning",
  blurple: "border-s-primary",
  red: "border-s-critical",
};

function FileRow({ icon, children }: { icon: ReactNode; children: ReactNode }) {
  return (
    <li className="flex items-start gap-2 text-[0.92em] text-muted-foreground [&_svg]:mt-[0.2em] [&_svg]:size-4 [&_svg]:shrink-0">
      {icon}
      <span className="min-w-0 wrap-anywhere">{children}</span>
    </li>
  );
}

/** What was offered and what was picked. You answer in Discord, not here. */
function Choices({ item, discordUrl }: { item: ContentItem; discordUrl: string }) {
  const choices = item.buttons.filter((b) => b.choice);
  if (choices.length === 0) return null;
  const open = isOpenQuestion(item);
  return (
    <div className="space-y-2">
      <ul className="space-y-1" aria-label={open ? "Choices" : "Choices, closed"}>
        {choices.map(({ data, label, picked }) => {
          const Icon = picked ? Check : Circle;
          return (
            <li
              key={data}
              className={cn(
                "flex items-center gap-2 [&_svg]:size-4 [&_svg]:shrink-0",
                picked ? "font-medium [&_svg]:text-good-ink" : "text-muted-foreground",
              )}
            >
              <Icon aria-hidden />
              <span>
                {label}
                {picked && <span className="text-good-ink"> (picked)</span>}
              </span>
            </li>
          );
        })}
      </ul>
      {open && <DiscordLink href={discordUrl}>Pick in Discord</DiscordLink>}
    </div>
  );
}

/** The inside of a message. How it sits on the page is up to the look. */
export function MessageBody({ item, discordUrl }: { item: ContentItem; discordUrl: string }) {
  const actions = openActions(item);
  return (
    <div className="min-w-0 space-y-3">
      {item.type === "card" && item.title && <h3 className="text-[1.1em] font-semibold wrap-anywhere">{item.title}</h3>}
      {item.body && <Markdown text={item.body} />}
      {item.type === "answer" && item.errorText && (
        <pre
          tabIndex={0}
          aria-label="Error"
          className="overflow-x-auto rounded-lg border border-critical/60 bg-critical/10 p-3 font-mono text-[0.8125rem] leading-normal"
        >
          {item.errorText}
        </pre>
      )}
      {item.type === "card" && item.fields.length > 0 && (
        <dl className={cn("space-y-3 border-s-3 ps-3", EDGE[item.color])}>
          {item.fields.map(([name, value], n) => (
            <div key={n}>
              <dt className="text-[0.85em] font-semibold text-muted-foreground wrap-anywhere">{name}</dt>
              <dd>
                <Markdown text={value} />
              </dd>
            </div>
          ))}
        </dl>
      )}
      {item.type === "files" && (
        <ul className="space-y-1">
          {item.files.map(({ name, size }, n) => (
            <FileRow key={n} icon={<FileText aria-hidden />}>
              <span className="text-foreground">{name}</span>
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
      <Choices item={item} discordUrl={discordUrl} />
      {actions.length > 0 && <DiscordLink href={discordUrl}>{actions.join(" or ")} in Discord</DiscordLink>}
      {item.type === "card" && item.footer && (
        <p className="text-[0.85em] text-muted-foreground">{item.footer}</p>
      )}
    </div>
  );
}
