import type { ReactNode } from "react";
import type { LiveSession, WaitingItem } from "../../contract";
import type { Entry, Groups } from "../lib/sessions";
import { wantsAnswer } from "../lib/waiting";
import { FamilyFold } from "./family";
import { DiscordLink, useThreadLink } from "./links";
import { More } from "./more";
import { Slide } from "./motion";
import { Panel, Section } from "./panel";
import { leadsTo, Row, RowHead, type RowProps, type RowTo } from "./row";
import { statusOf, waitingStatus } from "./status";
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

type Props = { entry: Entry; here?: string | undefined };

/** How an entry reads as a row. */
function rowOf({ waiting: [item], live, ...entry }: Entry): Omit<RowProps, "place"> & { item?: WaitingItem } {
  const from = entry.family ? null : entry.thread?.parent;
  if (item) {
    const status = waitingStatus(item.kind);
    const to = about({ ...entry, waiting: [], live }, item);
    const said = saying(to, item, item.detail);
    // Amber and white say what it is, these two do not.
    const line = status.tone === "fail" || status.tone === "quiet" ? [status.label, said].filter(Boolean).join(": ") : said;
    return { item, status, to, line, time: item.since, from };
  }
  const run = live.find((s) => s.thread_id === entry.family?.parent.id) ?? live[0];
  if (run) {
    const status = statusOf(run.state);
    const to = about({ ...entry, waiting: [], live }, run);
    const line = saying(to, run, run.headline);
    return { status, to, line: run.state === "stalled" ? `${status.label}: ${line}` : line, time: run.started_at, from };
  }
  const thread = entry.family?.parent ?? entry.thread;
  return {
    status: statusOf(thread?.state ?? "completed"),
    to: about({ ...entry, waiting: [], live }),
    line: thread?.last_line,
    time: thread?.last_activity_at,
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

function ReadHere({ to }: { to: NonNullable<ReturnType<typeof leadsTo>> }) {
  const { href, onClick } = useThreadLink(to, PLACE);
  return (
    <a href={href} onClick={onClick} className={buttonVariants()}>
      Read here
    </a>
  );
}

/** Something that needs the owner, with room for what it asks. */
function NeedCard({ entry, here }: Props) {
  const { item, line, ...row } = rowOf(entry);
  if (!item || row.status.tone !== "need") {
    const { item: _, ...plain } = rowOf(entry);
    return (
      <EntryPanel entry={entry}>
        <Row {...plain} place={PLACE} here={here} className={row.status.tone === "fail" ? "bg-fail-card" : "bg-card"} />
      </EntryPanel>
    );
  }
  const heading = leadsTo(row.to);
  const more = entry.waiting.length - 1;
  return (
    <EntryPanel entry={entry}>
      <div className="bg-linear-to-b from-need-from to-need-to">
        <div className="relative px-4 pt-[0.9375rem] pb-3.5">
          <RowHead {...row} place={PLACE} here={here} line={row.status.label} />
          {line && <p className="mt-2.5 line-clamp-4 text-[0.9375rem] text-need-text wrap-anywhere">{line}</p>}
          {more > 0 && <p className="mt-1 text-sm text-need-text/80">and {more} more open here</p>}
        </div>
        <div className="flex flex-wrap gap-[0.5625rem] px-4 pb-4 *:flex-1 *:whitespace-nowrap">
          {item.discord_url && (
            <DiscordLink href={item.discord_url} variant="need">
              {wantsAnswer(item.kind) ? "Answer in Discord" : "Open in Discord"}
            </DiscordLink>
          )}
          {heading && <ReadHere to={heading} />}
        </div>
      </div>
    </EntryPanel>
  );
}

const CARDS = 3;
const ROWS = 6;

/** What is active, on top of every page: needs you, running, your turn. */
export function ActiveGroups({ groups, here }: { groups: Groups; here?: string }) {
  const { needsYou, running, yourTurn, pinned } = groups;
  const rows = (name: string, title: string, entries: Entry[], className?: string) =>
    entries.length > 0 && (
      <Section title={title} count={entries.length} {...(className ? { className } : {})}>
        <More name={name} items={entries} first={ROWS}>
          {(shown) => <EntryRows entries={shown} here={here} />}
        </More>
      </Section>
    );
  return (
    <>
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
      {rows("running", "Running", running, "text-run")}
      {rows("turn", "Your turn", yourTurn)}
      {rows("pinned", "Pinned", pinned)}
    </>
  );
}
