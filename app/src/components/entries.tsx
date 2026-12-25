import { type ReactNode, use } from "react";
import type { LiveSession, SnoozedItem, WaitingItem } from "../../contract";
import { useData } from "../lib/data";
import { backAt } from "../lib/later";
import { LoginContext } from "../lib/login";
import type { Entry, Groups } from "../lib/sessions";
import { workingText } from "../lib/sessions";
import { settledHere, wantsAnswer } from "../lib/waiting";
import { FamilyFold } from "./family";
import { BackToInbox, LaterButton, type PutOff } from "./later";
import { DiscordLink, useThreadLink } from "./links";
import { More } from "./more";
import { FoldArrow, Slide, Unfold, useFold } from "./motion";
import { NotSent, useStuck } from "./not-sent";
import { Panel, Section } from "./panel";
import { leadsTo, Row, RowHead, type RowProps, type RowTo } from "./row";
import { type Status, statusOf, StatusIcon, waitingStatus } from "./status";
import { buttonVariants } from "./ui/button";

const PLACE = "row";

/** A family goes by its parent, whichever member it is that asks or runs. */
function about({ family, thread }: Entry, of?: WaitingItem | LiveSession): RowTo {
  const known = family?.parent ?? thread;
  if (known) return known;
  return { id: of?.thread_id ?? null, title: of?.title ?? "", repo: of?.repo ?? null };
}

/** And then the member is named with what it says. */
const saying = (to: RowTo, of: WaitingItem | LiveSession, text: string): string =>
  of.thread_id === to.id || of.thread_id === null ? text : [of.title, text].filter(Boolean).join(": ");

/** The session that asks can be put off, and in a family that is only the one member. */
const asking = ({ thread_id: id, title }: WaitingItem): PutOff | null => (id === null ? null : { id, title, until: null });

type Props = { entry: Entry; here?: string | undefined };

/** How an entry reads as a row. */
function rowOf(entry: Entry): Omit<RowProps, "place"> {
  const { waiting: [item], live, family, thread } = entry;
  const from = family ? null : thread?.parent;
  if (item) {
    const status = waitingStatus(item.kind);
    const to = about(entry, item);
    const said = saying(to, item, item.detail);
    // Amber and white say what it is, these two do not.
    const line = status.tone === "fail" || status.tone === "quiet" ? [status.label, said].filter(Boolean).join(": ") : said;
    const session = asking(item);
    return { status, to, line, time: item.since, from, side: session && <LaterButton session={session} className="-my-2 -me-3" /> };
  }
  const run = live.find((s) => s.thread_id === family?.parent.id) ?? live[0];
  if (run) {
    const status = statusOf(run.state);
    const to = about(entry, run);
    const said = saying(to, run, run.headline);
    // It is under what works, so only what is not quite that says so.
    const line = run.state === "running" ? said : `${status.label}: ${said}`;
    return { status, to, line, time: run.started_at, from };
  }
  const shown = family?.parent ?? thread;
  return {
    status: statusOf(shown?.state ?? "completed"),
    to: about(entry),
    line: shown?.last_line,
    time: shown?.last_activity_at,
    from,
  };
}

/** One entry in its own panel, with its family under it. */
const EntryPanel = ({ entry, children }: { entry: Entry; children: ReactNode }) => (
  <Slide>
    <Panel>
      {children}
      {entry.family && <FamilyFold family={entry.family} />}
    </Panel>
  </Slide>
);

/** As rows. Those next to each other share a panel, a family has its own. */
function EntryRows({ entries, here }: { entries: readonly Entry[]; here?: string | undefined }) {
  const panels: Entry[][] = [];
  for (const entry of entries) {
    const last = panels.at(-1);
    if (last && !entry.family && !last[0]!.family) last.push(entry);
    else panels.push([entry]);
  }
  return panels.map((group) => {
    const [first] = group;
    if (first!.family) {
      return (
        <EntryPanel key={first!.key} entry={first!}>
          <Row {...rowOf(first!)} place={PLACE} here={here} />
        </EntryPanel>
      );
    }
    return (
      <Slide key={first!.key}>
        <Panel>
          <ul className="divided">
            {group.map((entry) => (
              <li key={entry.key}>
                <Row {...rowOf(entry)} place={PLACE} here={here} />
              </li>
            ))}
          </ul>
        </Panel>
      </Slide>
    );
  });
}

/** `settle`: what to call it when this is where the thing is settled, and not only read. */
function OpenHere({ to, settle }: { to: NonNullable<ReturnType<typeof leadsTo>>; settle: string | null }) {
  const { href, onClick } = useThreadLink(to, PLACE);
  return (
    <a href={href} onClick={onClick} className={buttonVariants({ variant: settle ? "need" : "soft" })}>
      {settle ?? "Read here"}
    </a>
  );
}

/** Something that needs the owner, with room for what it asks. */
function NeedCard({ entry, here }: Props) {
  const canSend = use(LoginContext) !== null;
  const [item, ...more] = entry.waiting;
  const row = rowOf(entry);
  const { status, to, line } = row;
  if (!item || status.tone !== "need") {
    return (
      <EntryPanel entry={entry}>
        <Row {...row} place={PLACE} here={here} className={status.tone === "fail" ? "bg-fail-card" : "bg-card"} />
      </EntryPanel>
    );
  }
  const heading = leadsTo(to);
  // The one that asks, which in a family is not always the one on the card.
  const asker = leadsTo({ id: item.thread_id, title: item.title, repo: item.repo });
  const settle = canSend && asker ? settledHere(item.kind) : null;
  const session = asking(item);
  return (
    <EntryPanel entry={entry}>
      <div className="bg-linear-to-b from-need-from to-need-to">
        <div className="relative px-4 pt-[0.9375rem] pb-3.5">
          <RowHead {...row} place={PLACE} here={here} line={status.label} side={null} />
          {line && <p className="mt-2.5 line-clamp-4 text-[0.9375rem] text-need-text wrap-anywhere">{line}</p>}
          {more.length > 0 && <p className="mt-1 text-sm text-need-text/80">and {more.length} more open here</p>}
        </div>
        <div className="flex flex-wrap gap-[0.5625rem] px-4 pb-4 *:flex-1 *:whitespace-nowrap">
          {asker && settle && <OpenHere to={asker} settle={settle} />}
          {item.discord_url && (
            <DiscordLink href={item.discord_url} variant={settle ? "soft" : "need"}>
              {wantsAnswer(item.kind) && !settle ? "Answer in Discord" : "Open in Discord"}
            </DiscordLink>
          )}
          {heading && !settle && <OpenHere to={heading} settle={null} />}
          {session && <LaterButton session={session} variant="soft" />}
        </div>
      </div>
    </EntryPanel>
  );
}

const CARDS = 3;
const ROWS = 6;

/** A group with nothing to do in it now: one line, until you want to see it. */
function Folded({ name, status, title, children }: { name: string; status: Status; title: string; children: ReactNode }) {
  const [open, toggle] = useFold(name);
  return (
    <Slide>
      <section className="px-3 pt-[1.375rem]">
        <h2>
          <button
            type="button"
            aria-expanded={open}
            onClick={toggle}
            className="flex min-h-12 w-full items-center gap-[0.8125rem] rounded-[1.125rem] border px-4 py-2.5 text-start text-[0.9375rem] font-medium text-medium hover:bg-muted"
          >
            <StatusIcon status={status} hidden />
            <span className="min-w-0 flex-1">{title}</span>
            <FoldArrow open={open} />
          </button>
        </h2>
        {open && (
          <Unfold>
            <div className="space-y-2 pt-2">{children}</div>
          </Unfold>
        )}
      </section>
    </Slide>
  );
}

/** What is put off, and when it is back. */
function SnoozedRows({ items, here }: { items: readonly SnoozedItem[]; here?: string | undefined }) {
  const now = useData().now();
  return (
    <Slide>
      <Panel>
        <ul className="divided">
          {items.map(({ key, kind, thread_id: id, title, repo, until }) => (
            <li key={key}>
              <Row
                status={waitingStatus(kind)}
                to={{ id, title, repo }}
                place={PLACE}
                here={here}
                line={`Back ${backAt(until, now)}`}
                side={id !== null && <BackToInbox session={{ id, title, until }} />}
              />
            </li>
          ))}
        </ul>
      </Panel>
    </Slide>
  );
}

/**
 * What is active, on top of every page. It is an inbox: first what you can do
 * something about, then one line for what works, then what you keep at hand,
 * and last one line for what you put off.
 * `here`: the project whose page this is.
 */
export function ActiveGroups({ groups, here }: { groups: Groups; here?: string }) {
  const { needsYou, running, yourTurn, pinned, snoozed } = groups;
  const stuck = useStuck(here);
  const rows = (name: string, title: string, entries: Entry[]) =>
    entries.length > 0 && (
      <Section title={title} count={entries.length}>
        <More name={name} items={entries} first={ROWS}>
          {(shown) => <EntryRows entries={shown} here={here} />}
        </More>
      </Section>
    );
  return (
    <>
      <NotSent messages={stuck} />
      {needsYou.length > 0 && (
        <Section title="Needs you" count={needsYou.length} className="text-need">
          <More name="needs" items={needsYou} first={CARDS}>
            {(shown) => (
              <>
                {shown.slice(0, CARDS).map((entry) => (
                  <NeedCard key={entry.key} entry={entry} here={here} />
                ))}
                <EntryRows entries={shown.slice(CARDS)} here={here} />
              </>
            )}
          </More>
        </Section>
      )}
      {rows("turn", "Your turn", yourTurn)}
      {running.length > 0 && (
        <Folded name="running" status={statusOf("running")} title={workingText(running)}>
          <More name="working" items={running} first={ROWS}>
            {(shown) => <EntryRows entries={shown} here={here} />}
          </More>
        </Folded>
      )}
      {rows("pinned", "Pinned", pinned)}
      {snoozed.length > 0 && (
        <Folded name="snoozed" status={statusOf("snoozed")} title={`${snoozed.length} snoozed`}>
          <More name="put-off" items={snoozed} first={ROWS}>
            {(shown) => <SnoozedRows items={shown} here={here} />}
          </More>
        </Folded>
      )}
    </>
  );
}
