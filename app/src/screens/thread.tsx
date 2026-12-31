import { Bot, ChevronDown, ChevronRight, ChevronUp, Clock, Network } from "lucide-react";
import { Component, type ReactNode, use, useCallback, useEffect, useMemo, useRef } from "react";
import type { FamilySummary, LiveSession, SessionAction, ThreadSummary } from "../../contract";
import { type Act, useActing } from "../components/acting";
import {
  ActingContext, AnswerOffers, BranchFrom, MissedContext, MissedMenu, SessionMenu, sessionOffer, StopRun, ThreadEnd, useSessionAct,
} from "../components/actions";
import { Composer, OnTheWay } from "../components/composer";
import { CopyButton } from "../components/copy-button";
import { FamilySheet } from "../components/family-sheet";
import { GalleryContext } from "../components/gallery";
import { LaterButton } from "../components/later";
import type { Heading } from "../components/links";
import { LinkedContext } from "../components/markdown";
import { Ask, Flags, MessageBody, type Pick, PickContext } from "../components/message";
import { FoldArrow, GlidingTitle, Unfold, useFold, useSteadyFold } from "../components/motion";
import { type Side, ToNewest, useNewest } from "../components/newest";
import { Content, HomeLink, Loading, Message, useTitle } from "../components/page";
import { ProjectName } from "../components/project";
import { Remarking, RemarksOn } from "../components/remarks";
import { lineText, runText, StatusIcon, statusOf } from "../components/status";
import { LiveLink, TopBar } from "../components/top-bar";
import { Button } from "../components/ui/button";
import { Viewer } from "../components/viewer";
import { Waiting } from "../components/waiting";
import { type Before, type ThreadView, useData, useThread } from "../lib/data";
import { costOf, dollars, threadFacts } from "../lib/facts";
import {
  type AnswerItem, type ContentItem, type FilesItem, groupTurns, isContent, isOpenQuestion, isRunOver, placeOf, type QuietItem, type SaidItem,
  type Turn, type ViewItem,
} from "../lib/fold";
import { headline, minutes, when } from "../lib/format";
import { LoginContext, onlySample } from "../lib/login";
import { LIVE } from "../lib/newest";
import { NoteContext, useLeave } from "../lib/note";
import { usePageMemory } from "../lib/pages";
import { projectColor } from "../lib/project";
import { familyHref, type PicturePlace, threadHref } from "../lib/router";
import { familySize } from "../lib/sessions";
import { useSeen } from "../lib/shown";
import { asksOwner, loneNote, promptKind, splitQuestion, type StepsBlock, turnBlocks, turnState, turnTitle } from "../lib/turns";
import { cn } from "../lib/utils";

/** What every part of a thread needs to know about the thread it is in. */
type Around = { thread: ThreadSummary; live: LiveSession | null };

function Time({ ts, children }: { ts: number; children?: ReactNode }) {
  return (
    <p className="text-[0.8125rem] text-muted-foreground">
      <time dateTime={new Date(ts * 1000).toISOString()}>{when(ts, useData().now())}</time>
      {children}
    </p>
  );
}

/**
 * What no person wrote. It can be pages long, and it is for the session and
 * not for you, so it is one line until you want to read it.
 */
function Prompt({ item }: { item: SaidItem }) {
  const [open, toggle] = useFold(`prompt:${item.key}`);
  return (
    <section
      aria-label="Automated prompt"
      className={cn("overflow-hidden rounded-[1.125rem] border bg-card", item.untrusted && "border-dashed border-muted-foreground")}
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="flex min-h-11 w-full items-center gap-2.5 px-4 text-start text-sm hover:bg-muted"
      >
        <Bot aria-hidden className="size-4 shrink-0 text-muted-foreground" />
        <span className="max-w-[70%] shrink-0 truncate font-medium text-medium">{promptKind(item)}</span>
        <span className="min-w-0 flex-1 truncate text-muted-foreground">{headline(item.body)}</span>
        <FoldArrow open={open} />
      </button>
      {open && (
        <Unfold>
          <div className="space-y-3 border-t bg-card px-4 py-3">
            <MessageBody item={item} />
            <Flags item={item} />
            <Time ts={item.ts} />
          </div>
        </Unfold>
      )}
    </section>
  );
}

/** What a person said, the owner's on the right. Never folded. */
function Bubble({ item, thread }: { item: SaidItem; thread: ThreadSummary }) {
  const own = item.actor === "owner";
  return (
    <div className={cn("flex flex-col gap-1.5", own ? "items-end ps-8" : "items-start pe-8")}>
      {item.actor === "guest" && <p className="text-[0.8125rem] text-muted-foreground">Guest</p>}
      <div
        data-project={projectColor(thread.repo)}
        className={cn(
          "max-w-full px-[0.9375rem] py-2.5",
          own
            ? "rounded-[1.25rem_1.25rem_0.375rem_1.25rem] bg-bubble text-bubble-text"
            : "rounded-[1.25rem_1.25rem_1.25rem_0.375rem] border bg-card",
          item.untrusted && "border-dashed border-muted-foreground",
        )}
      >
        <MessageBody item={item} />
      </div>
      <Flags item={item} />
      <Time ts={item.ts} />
    </div>
  );
}

/** A quiet line between two rules. */
const Between = ({ children }: { children: ReactNode }) => (
  <p className="flex items-center gap-3 text-center text-sm text-muted-foreground before:h-px before:flex-1 before:bg-border after:h-px after:flex-1 after:bg-border">
    <span className="max-w-[75%] wrap-anywhere">{children}</span>
  </p>
);

function Step({ item }: { item: ViewItem }) {
  const status = statusOf(item.type === "run" ? item.state : "completed");
  return (
    <StepRow icon={<StatusIcon status={status} hidden={item.type !== "run"} className="size-[1.375rem] bg-card p-0.5" />}>
      {isContent(item) ? <MessageBody item={item} /> : <span className="wrap-anywhere">{lineText(item)}</span>}
    </StepRow>
  );
}

const StepRow = ({ icon, spot, children }: { icon: ReactNode; spot?: string; children: ReactNode }) => (
  <li
    data-spot={spot}
    className="relative flex gap-3 py-[0.34375rem] text-[0.9375rem] text-medium before:absolute before:inset-y-0 before:start-2.5 before:w-0.5 before:bg-rail first:before:top-3 last:before:bottom-auto last:before:h-3"
  >
    <span className="relative">{icon}</span>
    <div className="min-w-0 flex-1">{children}</div>
  </li>
);

/**
 * What a run did on the way to its answer, step by step. Open while it goes
 * on or when it failed, for everything else the answer is what counts.
 */
function Steps({ block, live, open: whole }: { block: StepsBlock; live: LiveSession | null; open: boolean }) {
  const now = useData().now();
  const { run, steps, took } = block;
  const going = live && !isRunOver(run.state) ? live : null;
  // One that ends while you read it stays open.
  const [open, toggle] = useSteadyFold(`steps:${block.key}`, whole && (going !== null || run.state === "failed"));
  const status = statusOf(going?.state ?? run.state);
  if (steps.length === 0 && !going) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <StatusIcon status={status} hidden className="size-4" />
        <span className="min-w-0 wrap-anywhere">{runText(run)}</span>
      </p>
    );
  }
  const count = steps.length + (going ? 1 : 0);
  const time = going ? now - going.started_at : took;
  const waits = going?.state === "queued";
  return (
    <section aria-label="Steps" data-spot={going && !open ? LIVE : undefined} className="overflow-hidden rounded-[1.125rem]">
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="flex min-h-[3.125rem] w-full items-center gap-2.5 bg-card px-4 text-start hover:bg-muted"
      >
        <StatusIcon status={status} hidden className="size-5" />
        <span className="font-semibold">{status.label}</span>
        <span className="min-w-0 flex-1 truncate text-[0.8125rem] text-muted-foreground">
          {!waits && `${count} ${count === 1 ? "step" : "steps"}`}
          {time !== null && `${waits ? "for" : " in"} ${minutes(time)}`}
        </span>
        <FoldArrow open={open} />
      </button>
      {open && (
        <Unfold>
          <ol className="bg-card px-4 pb-3">
            {steps.map((item) => (
              <Step key={item.key} item={item} />
            ))}
            {going && (
              <StepRow
                spot={LIVE}
                icon={<StatusIcon status={statusOf(going.state)} hidden className="size-[1.375rem] bg-card p-0.5" />}
              >
                <p className="font-semibold text-foreground wrap-anywhere">{going.headline}</p>
                <p className="text-sm text-muted-foreground wrap-anywhere">{going.activity}</p>
              </StepRow>
            )}
          </ol>
        </Unfold>
      )}
      {going && <StopRun />}
    </section>
  );
}

const NONE_LINKED = {};

/** `pictures`: what was posted with it. */
function Answer({ item, pictures, repo }: { item: AnswerItem; pictures: readonly FilesItem[]; repo: string }) {
  const asks = isOpenQuestion(item);
  const { before, question } = asks ? splitQuestion(item.body) : { before: item.body, question: null };
  const cost = costOf(item);
  return (
    <article data-project={projectColor(repo)} className="space-y-3">
      <RemarksOn item={item}>
        {(replyToPart) => (
          <>
            <MessageBody item={item} text={before} />
            {pictures.map((posted) => (
              <Posted key={posted.key} item={posted} />
            ))}
            <Flags item={item} />
            <div className="flex min-h-5 flex-wrap items-center gap-x-1">
              <Time ts={item.ts}>
                {item.meta.Duration && `, took ${item.meta.Duration}`}
                {cost !== null && `, ${dollars(cost)}`}
              </Time>
              <CopyButton text={item.body} whole="Copy the whole answer" />
              {item.messageId !== null && <BranchFrom message={item.messageId} />}
              {item.instanceId !== null && <MissedMenu run={item.instanceId} />}
              {replyToPart}
            </div>
          </>
        )}
      </RemarksOn>
      {item.instanceId !== null && <AnswerOffers run={item.instanceId} />}
      {asks && (
        <Ask item={item}>
          <p className="wrap-anywhere">{question ?? "Pick one"}</p>
        </Ask>
      )}
    </article>
  );
}

function Posted({ item }: { item: ContentItem }) {
  if (isOpenQuestion(item)) {
    return (
      <Ask item={item}>
        <MessageBody item={item} />
        <Flags item={item} />
      </Ask>
    );
  }
  return (
    <div className={cn("space-y-3", item.type === "card" && "rounded-[1.125rem] bg-card p-4")}>
      <MessageBody item={item} />
      <Flags item={item} />
    </div>
  );
}

/** Checks that found nothing new: one line, whatever the number of them. */
function Quiet({ item, thread }: { item: QuietItem; thread: ThreadSummary }) {
  const [open, toggle] = useFold(`quiet:${item.key}`);
  return (
    <section aria-label="Checks">
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="flex min-h-11 w-full items-center gap-2.5 text-start text-sm text-muted-foreground hover:text-foreground"
      >
        <Clock aria-hidden className="size-4 shrink-0" />
        <span className="min-w-0 truncate">{lineText(item)}</span>
        <FoldArrow open={open} className="text-current" />
      </button>
      {open && (
        <Unfold>
          <ol className="space-y-5 border-s-2 border-rail ps-3.5 pb-1">
            {item.checks.map((check) => (
              <li key={check.key} className="space-y-3">
                <Blocks items={check.items} open={false} thread={thread} live={null} />
              </li>
            ))}
          </ol>
        </Unfold>
      )}
    </section>
  );
}

function Item({ item, pictures = [], thread }: { item: ViewItem; pictures?: readonly FilesItem[]; thread: ThreadSummary }) {
  switch (item.type) {
    case "said":
      return item.automated ? <Prompt item={item} /> : <Bubble item={item} thread={thread} />;
    case "answer":
      return <Answer item={item} pictures={pictures} repo={thread.repo} />;
    case "note":
    case "card":
    case "files":
      return <Posted item={item} />;
    case "tap":
      return (
        <p className="ms-auto w-fit max-w-[85%] rounded-[1.25rem_1.25rem_0.375rem_1.25rem] border px-[0.9375rem] py-2 text-[0.9375rem] text-medium wrap-anywhere">
          {lineText(item)}
        </p>
      );
    case "quiet":
      return <Quiet item={item} thread={thread} />;
    default:
      return <Between>{lineText(item)}</Between>;
  }
}

/** `open`: with the steps that matter now, see `Steps`. A `data-spot` is where `useNewest` can lead. */
function TurnBody({ turn, open, thread, live }: Around & { turn: Turn; open: boolean }) {
  return (
    <div className="space-y-[1.125rem]">
      {turn.opener && <Item item={turn.opener} thread={thread} />}
      <Blocks items={turn.items} open={open} thread={thread} live={live} />
    </div>
  );
}

const Blocks = ({ items, open, thread, live }: Around & { items: readonly ViewItem[]; open: boolean }) =>
  turnBlocks(items).map((block) =>
    block.type === "steps" ? (
      <Steps key={block.key} block={block} open={open} live={live} />
    ) : (
      <div key={block.key} data-spot={block.key}>
        <Item item={block.item} pictures={block.pictures} thread={thread} />
      </div>
    ),
  );

/** An earlier turn: one line until you want to read it. */
function OlderTurn({ turn, thread }: { turn: Turn; thread: ThreadSummary }) {
  const [open, toggle] = useFold(`turn:${turn.key}`, turn.items.some(asksOwner));
  return (
    <section>
      <h2>
        <button
          type="button"
          aria-expanded={open}
          onClick={toggle}
          className="flex min-h-11 w-full items-center gap-3 text-sm text-muted-foreground before:h-px before:min-w-4 before:flex-1 before:bg-border after:h-px after:min-w-4 after:flex-1 after:bg-border hover:text-foreground"
        >
          <span className="flex min-w-0 items-center gap-2">
            <StatusIcon status={statusOf(turnState(turn))} className="size-[1.0625rem]" />
            <span className="truncate">{turnTitle(turn)}</span>
            <FoldArrow open={open} className="size-3.5 text-current" />
          </span>
        </button>
      </h2>
      {open && (
        <Unfold>
          <div className="bg-background pt-3 pb-5">
            <TurnBody turn={turn} open={false} thread={thread} live={null} />
          </div>
        </Unfold>
      )}
    </section>
  );
}

/** A session without a message on the page: they are still being read, or could not be, or there are none. */
function NoMessages({ view: { thread, before } }: { view: ThreadView }) {
  if (before.more && before.state !== "failed") return <Loading />;
  return (
    <section className="space-y-3 py-3">
      <h2 role={before.more ? "alert" : undefined} className="font-semibold">
        {before.more ? UNREAD : "There are no messages here"}
      </h2>
      {thread.last_line && <p className="text-medium wrap-anywhere">{thread.last_line}</p>}
      {before.more && <Button onClick={before.load}>Try again</Button>}
    </section>
  );
}

const UNREAD = "The older messages can't be read right now.";

/** What is above the first message on the page: the way to the ones before it. */
function ThreadStart({ before: { more, state, load } }: { before: Before }) {
  if (!more) return null;
  return (
    <div className="pb-3">
      <Button className="w-full" disabled={state === "loading"} onClick={load}>
        {state === "loading" ? "Loading" : state === "failed" ? "Try again" : "Load older messages"}
      </Button>
      {state === "failed" && (
        <p role="alert" className="mt-2 text-sm text-medium">
          {UNREAD}
        </p>
      )}
    </div>
  );
}

/**
 * Keeps what you read where it is on the screen when more comes in above it.
 * Most browsers do that too, but not at the very top, where the button is. So
 * theirs is off while the page changes, or it would be done twice.
 */
class Steady extends Component<{ items: readonly ViewItem[]; children: ReactNode }> {
  override getSnapshotBeforeUpdate({ items: [was] }: Steady["props"]): number | null {
    const at = was ? placeOf(was, this.props.items) : -1;
    if (at <= 0) return null;
    const { style, scrollHeight } = document.documentElement;
    style.overflowAnchor = "none";
    return scrollHeight;
  }
  override componentDidUpdate(_props: unknown, _state: unknown, before: number | null) {
    if (before === null) return;
    const { style, scrollHeight } = document.documentElement;
    window.scrollBy({ top: scrollHeight - before, behavior: "instant" });
    style.overflowAnchor = "";
  }
  override render() {
    return this.props.children;
  }
}

function Facts({ view }: { view: ThreadView }) {
  const now = useData().now();
  const { thread, live, items, has_earlier, log_started_at } = view;
  const { cost, branch } = threadFacts(items);
  const facts: [string, string][] = [
    [cost !== null && (has_earlier || log_started_at !== null) ? "Cost, this part" : "Cost", cost === null ? "Unknown" : dollars(cost)],
    live ? [live.state === "queued" ? "Queued for" : "Running for", minutes(now - live.started_at)] : ["Last activity", when(thread.last_activity_at, now)],
    ["Branch", branch ?? "None"],
  ];
  return (
    <section aria-label="About this session" className="mt-6 border-t pt-4">
      <dl className="grid grid-cols-3 gap-3 text-[0.8125rem]">
        {facts.map(([name, value]) => (
          <div key={name} className="min-w-0">
            <dt className="text-muted-foreground">{name}</dt>
            <dd className="text-medium wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** The family this thread is in, always in reach. Opens the sheet. */
function FamilyStrip({ family, id }: { family: FamilySummary; id: string }) {
  const { parent, counts } = family;
  const size = familySize(family);
  const running = counts.running > 0 && `${counts.running} running`;
  return (
    <a
      href={familyHref(id)}
      className="mx-3 mt-0.5 mb-2 flex min-h-11 items-center gap-2.5 rounded-[0.875rem] bg-card px-3.5 text-sm font-medium text-medium hover:bg-muted"
    >
      <Network aria-hidden className="size-[1.125rem] shrink-0 text-muted-foreground" />
      <span className="min-w-0 flex-1 truncate">
        {parent.id === id ? (
          `${size} ${size === 1 ? "session" : "sessions"} from here`
        ) : (
          <>
            Part of <ProjectName name={parent.repo}>{parent.title}</ProjectName>
          </>
        )}
      </span>
      {running && <span className="shrink-0 text-[0.8125rem] text-muted-foreground tabular-nums">{running}</span>}
      <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
    </a>
  );
}

/**
 * What the session does now, while that is out of sight. It hangs from the bar
 * and takes no room of its own, so nothing moves when it comes or goes. Its
 * words change all the time and are not read out: the bar says when the state
 * is another one.
 */
function NowLine({ live, side, go }: { live: LiveSession; side: Side; go: () => void }) {
  const now = useData().now();
  if (side === "here") return null;
  const Arrow = side === "below" ? ChevronDown : ChevronUp;
  return (
    <button
      type="button"
      onClick={go}
      className="absolute inset-x-3 top-full flex min-h-[3.25rem] items-center gap-3 rounded-[0.875rem] border bg-card px-3.5 py-1.5 text-start shadow-lg hover:bg-muted"
    >
      <StatusIcon status={statusOf(live.state)} hidden className="size-5" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-[0.9375rem] font-semibold">{live.headline}</span>
        <span className="block truncate text-[0.8125rem] text-muted-foreground">{live.activity}</span>
      </span>
      <span aria-hidden className="shrink-0 text-[0.8125rem] text-muted-foreground tabular-nums">
        {minutes(now - live.started_at)}
      </span>
      <Arrow aria-hidden className="size-4 shrink-0 text-muted-foreground" />
    </button>
  );
}

/** Also there while the messages are not, from what the row said that led here. */
const Header = ({ heading, state, live, menu, children }: {
  heading: Heading;
  state: string | null;
  /** Its project has a Live page. */
  live: boolean;
  /** What can be done to all of it. */
  menu?: ReactNode;
  children?: ReactNode;
}) => (
  <TopBar
    repo={heading.repo}
    title={
      <GlidingTitle id={heading.id} on>
        <span className="line-clamp-2 w-fit max-w-full wrap-anywhere">{heading.title}</span>
      </GlidingTitle>
    }
    line={
      // Always there, so that a screen reader says it once when it is another one.
      <span role="status" className="inline-flex shrink-0 items-center gap-1.5">
        {state && (
          <>
            <StatusIcon status={statusOf(state)} hidden className="size-3.5" />
            {statusOf(state).label}
          </>
        )}
      </span>
    }
    side={
      <>
        {live && <LiveLink repo={heading.repo} />}
        {menu}
      </>
    }
  >
    {children}
  </TopBar>
);

/**
 * The first turn that is drawn whole. The last one is, and it stays that way
 * when others come after it: it must not fold up while somebody reads it.
 */
function useFirstWhole(turns: readonly Turn[]): number {
  const { kept } = usePageMemory();
  const known = turns.findIndex((turn) => turn.key === kept.get("whole"));
  const first = known < 0 ? turns.length - 1 : known;
  const key = turns[first]?.key;
  useEffect(() => {
    if (key !== undefined) kept.set("whole", key);
  }, [kept, key]);
  return first;
}

function Thread({ view, act }: { view: ThreadView; act: Act<SessionAction> }) {
  const { thread, live, items, actions } = view;
  const acting = useActing(act, sessionOffer(actions));
  const turns = groupTurns(items);
  const { waiting } = view;
  /** What the bot has of what was sent from here, and what of all of that still waits. */
  const arrived = useMemo(
    () =>
      new Set([
        ...items.flatMap((item) => (item.type === "said" && item.clientId !== null ? [item.clientId] : [])),
        ...(waiting ?? []).flatMap((message) => message.client_id ?? []),
      ]),
    [items, waiting],
  );
  const queued = useMemo(() => new Set(waiting?.map((message) => message.id)), [waiting]);
  const whole = useFirstWhole(turns);
  const last = turns.at(-1);
  // It can have started on an earlier page, and then there is no run to put it with.
  const shown = last?.items.some((item) => item.type === "run" && !isRunOver(item.state));
  const page = (
    <main className="px-4 pt-3">
      {last ? <ThreadStart before={view.before} /> : <NoMessages view={view} />}
      {turns.map((turn, n) =>
        n < whole && !loneNote(turn) ? (
          <OlderTurn key={turn.key} turn={turn} thread={thread} />
        ) : (
          <section key={turn.key} data-spot={turn.key} className="pt-3">
            <h2 className="sr-only">{turnTitle(turn)}</h2>
            <TurnBody turn={turn} open thread={thread} live={turn === last ? live : null} />
          </section>
        ),
      )}
      {live && !shown && (
        <section aria-label="Running" data-spot={LIVE} className="mt-5 overflow-hidden rounded-[1.125rem]">
          <p className="flex gap-3 bg-card p-4 text-[0.9375rem]">
            <StatusIcon status={statusOf(live.state)} />
            <span className="min-w-0 wrap-anywhere">
              <span className="block font-semibold">{live.headline}</span>
              <span className="text-sm text-muted-foreground">{live.activity}</span>
            </span>
          </p>
          <StopRun />
        </section>
      )}
      <Waiting view={view} />
      <OnTheWay to={thread.id} about={thread} arrived={arrived} waiting={queued} />
      <ThreadEnd view={view} />
      <Facts view={view} />
    </main>
  );
  return (
    <ActingContext value={acting}>
      <MissedContext value={actions.missed}>
        <Steady items={items}>{page}</Steady>
      </MissedContext>
    </ActingContext>
  );
}

/** What comes after a question is answered: the same as after a message, once it is certain. */
function useAnswered(about: Heading | null): (at: number | null) => void {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const leave = useLeave();
  const { id, title, repo } = about ?? { id: "", title: "", repo: "" };
  return useCallback(
    (at) => {
      login?.outbox.went({ threadId: id, title, repo, at });
      show({ text: `Sent to ${title}`, href: threadHref(id), done: [id] });
      leave();
    },
    [login, show, leave, id, title, repo],
  );
}

/** `family` and `picture`: what is open on top of it. */
type Shown = { id: string; family: boolean; picture: PicturePlace | null };

export const ThreadScreen = (shown: Shown) => (
  <Remarking key={shown.id} to={shown.id}>
    <WholeThread {...shown} />
  </Remarking>
);

function WholeThread({ id, family: familyOpen, picture }: Shown) {
  const page = usePageMemory();
  const root = useRef<HTMLDivElement>(null);
  const loaded = useThread(id);
  useSeen(id, loaded);
  const view = loaded.state === "ready" ? loaded.value : null;
  const heading = view?.thread ?? page.heading;
  const login = use(LoginContext);
  const refresh = view?.refresh;
  const answered = useAnswered(heading);
  const leave = useLeave();
  const later = view?.actions.later;
  const pick = useMemo<Pick>(
    () => async (tap, button) => {
      if (!login) return onlySample();
      const { at } = await login.pick(id, tap, button).finally(refresh);
      answered(at);
    },
    [login, id, refresh, answered],
  );
  const act = useSessionAct(heading, { refresh });
  useTitle(heading?.title ?? "Thread");
  const newest = useNewest(root, loaded);
  if (loaded.state === "ready" && !view) {
    return (
      <Message title="This thread does not exist">
        <HomeLink />
      </Message>
    );
  }
  return (
    <div ref={root} className="mx-auto flex min-h-dvh max-w-2xl flex-col">
      {heading && (
        <Header
          heading={heading}
          state={view && (view.live?.state ?? view.thread.state)}
          live={view?.live_page ?? false}
          menu={
            view && (
              <>
                {later && (
                  <LaterButton
                    session={{ id, title: heading.title, until: later.until, short: later.when_short }}
                    className="last:-me-2"
                    onDone={(until) => until !== null && leave()}
                  />
                )}
                <SessionMenu session={heading} pinned={view.thread.pinned} actions={view.actions} refresh={refresh} />
              </>
            )
          }
        >
          {view?.family && <FamilyStrip family={view.family} id={id} />}
          {view?.live && <NowLine live={view.live} side={newest.live} go={() => newest.go(LIVE)} />}
        </Header>
      )}
      <div className="flex-1">
        <PickContext value={pick}>
          <GalleryContext value={id}>
            <LinkedContext value={view?.linked ?? NONE_LINKED}>
              <Content loaded={loaded} footer>
                {(value) => value && <Thread view={value} act={act} />}
              </Content>
            </LinkedContext>
          </GalleryContext>
        </PickContext>
      </div>
      {view && (
        <Composer
          key={id}
          view={view}
          outdated={loaded.state === "ready" && loaded.outdated}
          floating={<ToNewest side={newest.side} go={newest.go} />}
        />
      )}
      {view?.family && <FamilySheet family={view.family} thread={view.thread} open={familyOpen} />}
      <Viewer threadId={id} items={view?.items ?? []} place={picture} />
    </div>
  );
}
