import { type ReactNode, use, useId } from "react";
import type { LiveSession, Outcome, RestingItem, SnoozedItem, WaitingItem } from "../../contract";
import { useData } from "../lib/data";
import { backWhen } from "../lib/later";
import { listOf, PickContext, type Picked, PickListContext, useFrozen } from "../lib/picking";
import { restText } from "../lib/resting";
import { askedAt, type Entry, type Groups, noticesText, restingText, workingText } from "../lib/sessions";
import { noticeText, waitingText } from "../lib/waiting";
import { isGoing, Options } from "./acting";
import { itemGoing, useItemActing, WaitMenu } from "./actions";
import { FamilyFold } from "./family";
import { FromTheBot } from "./from-bot";
import { ItemFacts } from "./item-facts";
import { BackToInbox, LaterButton, type PutOff } from "./later";
import { More } from "./more";
import { FoldArrow, Slide, Unfold, useFold } from "./motion";
import { NotSent, useStuck } from "./not-sent";
import { Panel, Section } from "./panel";
import { SelectButton } from "./picking";
import { Row, type RowProps, type RowTo, startedElsewhere } from "./row";
import { type Status, statusOf, StatusIcon, waitingStatus } from "./status";

const PLACE = "row";

type Member = WaitingItem | LiveSession | RestingItem;

/** A family goes by its parent, whichever member it is that runs or rests. */
function about({ family, thread }: Entry, of?: Member): RowTo {
  const known = family?.parent ?? thread;
  if (known) return known;
  return { id: of?.thread_id ?? null, title: of?.title ?? "", repo: of?.repo ?? null };
}

/** And then the member is named with what it says. */
const saying = (to: RowTo, of: Member, text: string): string =>
  of.thread_id === to.id || of.thread_id === null ? text : [of.title, text].filter(Boolean).join(": ");

/** The session that asks can be put off, and in a family that is only the one member. */
const asking = ({ thread_id: id, title }: WaitingItem): PutOff | null => (id === null ? null : { id, title, until: null, short: false });

/** How an entry reads as a row. One that works or goes on by itself can not be closed or put off, so it is not one to pick. */
export function rowOf(entry: Entry, now: number): Omit<RowProps, "place"> & { pick?: Picked } {
  const { waiting: [item, ...more], live, resting, family, thread } = entry;
  const from = family ? null : startedElsewhere(thread);
  if (item) {
    // It opens where the question is, also when that is one of a family.
    const member = family !== null && item.thread_id !== family.parent.id;
    const said = waitingText(item, now);
    const session = asking(item);
    const { thread_id: id, title, target } = item;
    return {
      status: waitingStatus(item.kind),
      to: member ? { id: item.thread_id, title: item.title, repo: item.repo } : about(entry, item),
      line: more.length > 0 ? `${said} (and ${more.length} more)` : said,
      time: askedAt(entry),
      from: member ? family.parent : from,
      side: session && <LaterButton session={session} className="-my-2 -me-3" />,
      ...(id !== null && target !== null && { pick: { id, title, target } }),
    };
  }
  const own = (s: Member) => s.thread_id === family?.parent.id;
  // What the parent does itself goes first, and that it waits for the others is part of that.
  const rest = resting.find(own);
  const run = live.find(own) ?? (rest ? undefined : live[0]);
  if (run) {
    const status = statusOf(run.state);
    const to = about(entry, run);
    const said = saying(to, run, run.headline);
    // It is under what works, so only what is not quite that says so.
    const line = run.state === "running" ? said : `${status.label}: ${said}`;
    return { status, to, line, time: run.started_at, from };
  }
  const waits = rest ?? resting[0];
  if (waits) {
    const to = about(entry, waits);
    return {
      status: statusOf("resting"), to, line: saying(to, waits, restText(waits, now)), from,
      side: <WaitMenu key={waits.id} item={waits} />,
    };
  }
  const shown = family?.parent ?? thread;
  return {
    status: statusOf(shown?.state ?? "completed"),
    to: about(entry),
    line: shown?.last_line,
    time: shown?.last_activity_at,
    from,
    ...(shown && { pick: { id: shown.id, title: shown.title, target: shown.target } }),
  };
}

/** One entry in its own panel, with its family under it. That is left alone while you pick. */
function EntryPanel({ entry, children }: { entry: Entry; children: ReactNode }) {
  const list = use(PickListContext);
  const at = use(PickContext).now?.at;
  const picking = list !== null && at === list;
  return (
    <Slide>
      <Panel>
        {children}
        {entry.family && (
          <div inert={picking} className={picking ? "opacity-40" : undefined}>
            <FamilyFold family={entry.family} />
          </div>
        )}
      </Panel>
    </Slide>
  );
}

/** As rows. Those next to each other share a panel, a family has its own. */
export function EntryRows({ entries, here }: { entries: readonly Entry[]; here?: string | undefined }) {
  const now = useData().now();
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
          <Row {...rowOf(first!, now)} place={PLACE} here={here} />
        </EntryPanel>
      );
    }
    return (
      <Slide key={first!.key}>
        <Panel>
          <ul className="divided">
            {group.map((entry) => (
              <li key={entry.key}>
                <Row {...rowOf(entry, now)} place={PLACE} here={here} />
              </li>
            ))}
          </ul>
        </Panel>
      </Slide>
    );
  });
}

/** One of them. What it is about and what can be done opens in place. */
function Notice({ item, here, alone }: { item: WaitingItem; here: string | undefined; alone: boolean }) {
  const { key, kind, title, repo, detail, since, busy, about } = item;
  const now = useData().now();
  const [open, toggle] = useFold(`notice:${key}`, alone);
  // Not in what opens: a tap goes on when that is closed again.
  const { acting, options } = useItemActing(item);
  const going = busy ? itemGoing(item) : isGoing(acting.attempt) ? acting.attempt.option.words.going : null;
  return (
    <li className="bg-card">
      <Row
        status={going === null ? waitingStatus(kind) : { ...statusOf("running"), label: going }}
        to={{ id: null, title, repo }}
        place={PLACE}
        here={here}
        line={going ?? noticeText(item, now)}
        time={since}
        fold={{ open, toggle }}
      />
      {open && (
        <Unfold>
          <div className="space-y-3.5 ps-[3.1875rem] pe-4 pb-4 text-[0.9375rem] leading-[1.45] text-medium">
            {about.length === 0 && detail && <p className="wrap-anywhere">{detail}</p>}
            <ItemFacts item={item} />
            {options.length > 0 && <Options acting={acting} options={options} />}
          </div>
        </Unfold>
      )}
    </li>
  );
}

/** What waits and is not a session, so it leads nowhere. */
export function NoticeRows({ items, here }: { items: readonly WaitingItem[]; here?: string | undefined }) {
  return (
    <Slide>
      <Panel>
        <ul className="divided">
          {items.map((item) => (
            <Notice key={item.key} item={item} here={here} alone={items.length === 1} />
          ))}
        </ul>
      </Panel>
    </Slide>
  );
}

/** What came of something that took a while. The bot says it for a quarter of an hour. */
export function OutcomeRows({ items, here }: { items: readonly Outcome[]; here?: string | undefined }) {
  return (
    <Slide>
      <Panel>
        <ul className="divided">
          {items.map(({ key, repo, title, text, ok, at }) => (
            <li key={key} className="bg-card">
              <Row
                status={statusOf(ok ? "completed" : "failed")}
                to={{ id: null, title, repo }}
                place={PLACE}
                here={here}
                time={at}
                className={text ? "pb-1" : undefined}
              />
              {/* All of it: an error that is cut off says nothing. */}
              {text && <p className="ps-[3.1875rem] pe-4 pb-3 text-sm text-medium wrap-anywhere whitespace-pre-line">{text}</p>}
            </li>
          ))}
        </ul>
      </Panel>
    </Slide>
  );
}

const ROWS = 6;
const INBOX_ROWS = 12;

/** A group with nothing to do in it now: one line, until you want to see it. */
export function Folded({ name, status, title, fold, children }: {
  name: string;
  status?: Status;
  title: string;
  /** From who has to know whether it is open. */
  fold?: ReturnType<typeof useFold>;
  children: ReactNode;
}) {
  const own = useFold(name);
  const [open, toggle] = fold ?? own;
  return (
    <Slide>
      <section>
        <h2>
          <button
            type="button"
            aria-expanded={open}
            onClick={toggle}
            className="flex min-h-12 w-full items-center gap-[0.8125rem] rounded-[1.125rem] border px-4 py-2.5 text-start text-[0.9375rem] font-medium text-medium hover:bg-muted"
          >
            {status && <StatusIcon status={status} hidden />}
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
          {items.map(({ key, kind, thread_id: id, title, repo, until, when_short: short }) => (
            <li key={key}>
              <Row
                status={waitingStatus(kind)}
                to={{ id, title, repo }}
                place={PLACE}
                here={here}
                line={`Back ${backWhen({ until, short }, now)}`}
                side={id !== null && <BackToInbox session={{ id, title, until, short }} />}
              />
            </li>
          ))}
        </ul>
      </Panel>
    </Slide>
  );
}

/** Lines that belong together. */
const Lines = ({ children }: { children: ReactNode }) => <div className="space-y-2 px-3 pt-[1.375rem] empty:hidden">{children}</div>;

/**
 * What is active, on top of every page. First one line each for what works,
 * what goes on by itself and what waits and is not a session. Then what the bot
 * has to say itself, all of it in the open. Then the inbox:
 * what you can do something about, the newest first. Then what you keep at
 * hand, and last one line for what you put off.
 * `here`: the project whose page this is. Only there: all pinned ones together
 * are in the list of projects.
 */
export function ActiveGroups({ groups, here }: { groups: Groups; here?: string }) {
  const { inbox, working, resting, pinned, snoozed, bot, notices, outcomes } = groups;
  const now = useData().now();
  const list = listOf(here);
  // The groups are kept as they were by who has the whole answer.
  const stuck = useFrozen(list, useStuck(here));
  const heading = useId();
  const line = (name: string, status: Status, title: string, entries: readonly Entry[]) =>
    entries.length > 0 && (
      <Folded name={name} status={status} title={title}>
        <More name={name} items={entries} first={ROWS}>
          {(shown) => <EntryRows entries={shown} here={here} />}
        </More>
      </Folded>
    );
  return (
    <PickListContext value={list}>
      <NotSent messages={stuck} />
      <Lines>
        {line("working", statusOf("running"), workingText(working), working)}
        {line("resting", statusOf("resting"), restingText(resting, now), resting)}
        {notices.length > 0 && (
          <Folded name="notices" status={waitingStatus(notices[0]!.kind)} title={noticesText(notices)}>
            <NoticeRows items={notices} here={here} />
          </Folded>
        )}
        {outcomes.length > 0 && <OutcomeRows items={outcomes} here={here} />}
      </Lines>
      <FromTheBot items={bot} here={here} />
      {inbox.length > 0 && (
        <Slide>
          <section aria-labelledby={heading} className="space-y-2 px-3 pt-[1.375rem]">
            {/* Only something else above it makes it worth a name. */}
            <h2 id={heading} className={bot.length > 0 ? "px-2 text-sm font-semibold" : "sr-only"}>
              Inbox
            </h2>
            <SelectButton list={list} />
            <More name="inbox" items={inbox} first={INBOX_ROWS}>
              {(shown) => <EntryRows entries={shown} here={here} />}
            </More>
          </section>
        </Slide>
      )}
      {here !== undefined && pinned.length > 0 && (
        <Section title="Pinned" count={pinned.length}>
          {inbox.length === 0 && <SelectButton list={list} />}
          <More name="pinned" items={pinned} first={ROWS}>
            {(shown) => <EntryRows entries={shown} here={here} />}
          </More>
        </Section>
      )}
      {snoozed.length > 0 && (
        <Lines>
          <Folded name="snoozed" status={statusOf("snoozed")} title={`${snoozed.length} snoozed`}>
            <More name="put-off" items={snoozed} first={ROWS}>
              {(shown) => <SnoozedRows items={shown} here={here} />}
            </More>
          </Folded>
        </Lines>
      )}
    </PickListContext>
  );
}
