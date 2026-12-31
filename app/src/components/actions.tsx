import { Ellipsis, GitMerge, Hourglass, MessageSquareText, Split, Square } from "lucide-react";
import { createContext, type ReactNode, type Ref, use, useEffect, useRef, useState } from "react";
import type { BranchAction, ItemAction, MoreAction, RestingItem, SessionAction, ThreadActions, WaitingItem } from "../../contract";
import { askAgain, type ThreadView, useData } from "../lib/data";
import { CLOSE_ANYWAY, CLOSE_FAMILY, HELD_START, ITEM, MARK, MISS_KINDS, RENAME, SESSION, type Words } from "../lib/doing";
import { LoginContext, onlySample } from "../lib/login";
import { NoteContext, useHere, useLeave } from "../lib/note";
import { expectRestart } from "../lib/restart";
import { restText } from "../lib/resting";
import { threadHref } from "../lib/router";
import { named } from "../lib/several";
import { cn } from "../lib/utils";
import { waitingText } from "../lib/waiting";
import { type Act, type Acting, attemptOf, CARD, isGoing, NEED, type Offer, type Option, Options, useActing } from "./acting";
import { AlsoClose, type Closable, useClose } from "./closing";
import { ItemFacts } from "./item-facts";
import type { Heading } from "./links";
import { Rename } from "./rename";
import { Sheet, useSheet } from "./sheet";
import { type Status, StatusIcon, statusOf, waitingStatus } from "./status";
import { Button } from "./ui/button";

/*
 * What can be done to a session besides talking to it, and to what waits and
 * is not a session. The bot says what can be done now (`ThreadResponse.actions`,
 * `WaitingItem.actions`), and what a button says is in lib/doing.ts.
 */

const NOTHING: Acting<SessionAction> = { offer: { target: () => null, busy: () => false, said: null }, attempt: null, start: () => {} };

/** Of the session that is open. */
export const ActingContext = createContext<Acting<SessionAction>>(NOTHING);

/** Its answers that got past everything, or can be marked as that. */
export const MissedContext = createContext<ThreadActions["missed"]>(undefined);

/** What the bot says that can be done to a session now. */
export const sessionOffer = (actions: ThreadActions): Offer<SessionAction> => ({
  said: actions,
  busy: (action) => (action === "merge" || action === "discard") && actions.branch?.busy === true,
  target(action, from) {
    switch (action) {
      case "stop":
        return actions.stop;
      case "merge":
      case "discard":
        return actions.branch?.instance_id ?? null;
      case "branch":
        return (from === undefined ? actions.can.branch : actions.answers[from]) ?? null;
      case "missed":
        return from !== undefined && actions.missed?.[from] === null ? from : null;
      case "missed_meaning":
      case "missed_narrow":
      case "missed_bug": {
        const mark = from === undefined ? null : actions.missed?.[from];
        return mark && mark.kind === null ? mark.id : null;
      }
      // About one message, which has its own offer.
      case "send_now":
      case "cancel_waiting":
        return null;
      default:
        return actions.can[action] ?? null;
    }
  },
});

/** The page of a session, for `useSessionAct`. A list has none: there you stay where you are. */
interface OwnPage {
  refresh: (() => void) | undefined;
  /** For closing it. `left`: something is left undone by that, and it was said. `also`: go along with it. */
  closing?: { left: boolean; also: readonly Closable[] };
}

/**
 * Has the bot do something to a session, and does here what comes with it:
 * like after a message you leave one that gets to work.
 */
export function useSessionAct(session: Heading | null, page?: OwnPage): Act<SessionAction> {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const here = useHere();
  const leave = useLeave();
  const close = useClose();
  return async (tap, { action, target, from, words }) => {
    if (!login || !session) return onlySample();
    const { id, title, repo } = session;
    if (action === "close") {
      const { left = false, also = [] } = page?.closing ?? {};
      const closed = await close([{ id, title, target, confirmed: left }, ...also], tap).finally(() => page?.refresh?.());
      if (page && closed.includes(id)) leave();
      return;
    }
    const { thread_id: to, at } = await login.act(id, tap, { action, target, from: action === "branch" ? (from ?? null) : null }).finally(() => {
      page?.refresh?.();
      askAgain();
    });
    if (action === "branch") {
      if (here()) window.location.hash = threadHref(to);
      else show({ text: `A new session from ${title} is ready`, href: threadHref(to) });
      return;
    }
    if (words.works) login.outbox.went({ threadId: id, title, repo, at });
    const over = words.works === true || action === "queue";
    if (words.done !== undefined && (over || !page)) {
      show({ text: `${title || "This session"} ${words.done}`, href: threadHref(id), ...(over && { done: [id] }) });
    }
    if (over && page) leave();
  };
}

/** `need`: it stands out, because it waits for you. */
function Card({ ref, label, title, status, need, children, options }: {
  ref?: Ref<HTMLElement>;
  label: string;
  title: ReactNode;
  status: Status;
  need: boolean;
  children?: ReactNode;
  options: ReactNode;
}) {
  return (
    <section
      ref={ref}
      tabIndex={ref ? -1 : undefined}
      aria-label={label}
      className={cn(CARD, need ? NEED : "border bg-card", "flex flex-col gap-3.5")}
    >
      <div className="flex gap-3 text-[0.96875rem] leading-[1.45]">
        <StatusIcon status={status} hidden={!need} />
        <div className="min-w-0 flex-1 space-y-1">
          <h2 className="font-semibold wrap-anywhere">{title}</h2>
          {children}
        </div>
      </div>
      {options}
    </section>
  );
}

const Name = ({ children }: { children: string }) => <span className="font-mono text-[0.9em] wrap-anywhere">{children}</span>;

/** A branch that is ready: merge it or throw it away. `again`: that was tried, and another way on goes first. */
function Branch({ branch: { instance_id: target, name, into, busy }, again }: { branch: BranchAction; again: boolean }) {
  const acting = use(ActingContext);
  const place = useRef<HTMLElement>(null);
  const options: Option<SessionAction>[] = [
    { action: "merge", target, words: SESSION.merge },
    {
      action: "discard",
      target,
      words: SESSION.discard,
      confirm: {
        ...SESSION.discard.confirm!,
        more: (
          <p>
            That deletes <Name>{name}</Name> and everything on it, and it can't be undone.
          </p>
        ),
      },
    },
  ];
  const attempt = attemptOf(acting, options);
  if (busy || isGoing(attempt)) {
    const { asking, going } = attempt?.option.words ?? { asking: "", going: "It is being merged or discarded" };
    return (
      <Card
        ref={place}
        label="Branch"
        title={
          <span role="status">
            {attempt?.state === "sending" ? asking : going}: <Name>{name}</Name>
          </span>
        }
        status={statusOf("running")}
        need={false}
        options={null}
      />
    );
  }
  return (
    <Card
      ref={place}
      label="Branch"
      title={again ? "Or try the merge once more" : "Merge this work?"}
      status={again ? { tone: "quiet", label: "Branch", Icon: GitMerge } : { tone: "need", label: "Needs you", Icon: GitMerge }}
      need={!again}
      options={<Options acting={acting} options={options} need={!again} place={place} />}
    >
      <p className="text-[0.9375rem] wrap-anywhere">
        It is on <Name>{name}</Name>
        {into !== null && (
          <>
            {" "}
            and goes into <Name>{into}</Name>
          </>
        )}
      </p>
    </Card>
  );
}

/** Those the bot offers now. */
const offered = (actions: ThreadActions["can"], words: { readonly [action in MoreAction]?: Option<SessionAction>["words"] }) =>
  (Object.keys(words) as MoreAction[]).flatMap((action): Option<SessionAction>[] => {
    const target = actions[action];
    return target === undefined ? [] : [{ action, target, words: words[action]! }];
  });

/** A start that waits, and not a session that waits for something. */
const isHeldStart = ({ why }: RestingItem): boolean => why === "usage" || why === "brake" || why === "restart";
const waitWords = (resting: RestingItem | null) => {
  const { start_now, stop_waiting } = !resting || isHeldStart(resting) ? HELD_START : SESSION;
  return { start_now, stop_waiting };
};

/** What the session waits for, and what can be done about that. */
function Wait({ view: { resting, item, actions } }: { view: ThreadView }) {
  const acting = use(ActingContext);
  const now = useData().now();
  const asks = actions.can.queue !== undefined;
  const { start_now, stop_waiting } = waitWords(asks ? null : resting);
  const options = offered(actions.can, { start_now, ...(asks && { queue: SESSION.queue }), stop_waiting });
  if (!resting && options.length === 0) return null;
  const need = asks || item?.kind === "late_wait" || item?.kind === "owner_wait";
  const title = item && need ? waitingText(item, now) : resting ? restText(resting, now) : "This has not started yet";
  return (
    <Card
      label="Waiting"
      title={title}
      status={item && need ? waitingStatus(item.kind) : { tone: "quiet", label: "Waiting", Icon: Hourglass }}
      need={need}
      options={options.length > 0 && <Options acting={acting} options={options} need={need} />}
    />
  );
}

/** What a session stands still at, and the way on from there. */
const STUCK = {
  resume: { kind: "resume_parent", title: "The sessions it started are done" },
  continue: { kind: "chain_paused", title: "The chain is paused" },
  continue_anyway: { kind: "chain_paused", title: "A check stopped the chain" },
  resolve: { kind: "merge_failed", title: "This could not be merged" },
  retry: { kind: "failed_run", title: "The last run did not finish" },
} as const;

function GoOn({ view: { item, actions } }: { view: ThreadView }) {
  const acting = use(ActingContext);
  const { resume, continue: goOn, continue_anyway, resolve, retry } = SESSION;
  const options = offered(actions.can, { resume, continue: goOn, continue_anyway, resolve, retry });
  const [first] = options;
  if (!first) return null;
  const { kind, title } = STUCK[first.action as keyof typeof STUCK];
  const need = item?.kind === kind;
  return (
    <Card
      label="Going on"
      title={title}
      status={need ? waitingStatus(kind) : { tone: "quiet", label: "Stopped", Icon: statusOf("stalled").Icon! }}
      need={need}
      options={<Options acting={acting} options={options} need={need} />}
    >
      {need && item.detail && kind !== "resume_parent" && <p className="text-[0.9375rem] wrap-anywhere">{item.detail}</p>}
    </Card>
  );
}

/** Little room left in the conversation, or a summary that is ready to go on with. */
function NearlyFull({ view: { full, actions } }: { view: ThreadView }) {
  const acting = use(ActingContext);
  const place = useRef<HTMLElement>(null);
  if (!full) return null;
  const ready = full.next === "fresh";
  const { fresh_start, fresh_back } = SESSION;
  const options = full.why_not === null ? offered(actions.can, ready ? { fresh_back } : { fresh_start }) : [];
  return (
    <Card
      ref={place}
      label="Room in this conversation"
      title={ready ? "Your next message starts fresh" : "This conversation is nearly full"}
      status={{ tone: "quiet", label: "Good to know", Icon: MessageSquareText }}
      need={false}
      options={options.length > 0 && <Options acting={acting} options={options} place={place} />}
    >
      <p className="text-[0.9375rem] text-muted-foreground wrap-anywhere">
        {ready
          ? "It goes to a new conversation that knows only the summary above. Nothing here is lost."
          : "Soon it is shortened by itself, and details can get lost. You can also start fresh here, with a summary you read first."}
      </p>
      {full.why_not !== null && <p className="text-[0.9375rem] wrap-anywhere">Not now: {full.why_not}</p>}
    </Card>
  );
}

/** The bot itself restarts with this, and then nothing answers for a while. */
const restarts = ({ kind, about }: WaitingItem): boolean =>
  kind === "update_ready" || about.some(({ what, lines }) => what === "command" && lines.join() === "self");

/** What is going on with it, whoever asked for that. */
export function itemGoing(item: WaitingItem): string {
  if (restarts(item)) return "The bot updates and restarts";
  if (item.key.startsWith("notice:")) return ITEM.run_again.going;
  return item.kind === "peer_run_once" ? ITEM.run.going : ITEM.deploy.going;
}

/** Once more, by name: which key goes to which project. */
function handingOver({ about }: WaitingItem) {
  const said = (which: string) => about.find(({ what }) => what === which)?.lines[0];
  const [key, project] = [said("key"), said("project")];
  return key && project ? { ...ITEM.allow.confirm!, title: `Let ${project} use ${key}?` } : undefined;
}

/** Once more, with who is at work there: a deploy does not wait for a session. */
function deploying({ about }: WaitingItem, label: string): Words {
  const working = about.find(({ what }) => what === "working")?.lines ?? [];
  const who = working.length > 1 ? `${working.length} sessions are` : `"${working[0]}" is`;
  const text = `This runs the command above.${working.length > 0 ? ` ${who} working in this project, and this does not wait for that.` : ""}`;
  return { ...ITEM.deploy, label, confirm: { title: `${label} now?`, text, yes: label } };
}

/** What can be done about something that is not a session. `label`: what the project calls its deploy. */
export function useItemActing(item: WaitingItem, refresh?: () => void, label = ITEM.deploy.label): { acting: Acting<ItemAction>; options: Option<ItemAction>[] } {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const target = item.stamp ?? item.key;
  const offer: Offer<ItemAction> = {
    said: item,
    busy: () => item.busy,
    target: (action) => (item.actions.includes(action) ? target : null),
  };
  const act: Act<ItemAction> = async (tap, { action, words }) => {
    if (!login) return onlySample();
    await login.actOn(item.key, tap, action, item.stamp).finally(() => {
      refresh?.();
      askAgain();
    });
    if ((action === "deploy" || action === "apply") && restarts(item)) expectRestart();
    if (words.done !== undefined) show({ text: words.done });
  };
  const restarting = item.busy && restarts(item);
  useEffect(() => {
    if (restarting) expectRestart();
  }, [restarting]);
  const options = item.actions.map((action) => ({
    action,
    target,
    words: action === "deploy" && !restarts(item) ? deploying(item, label) : ITEM[action],
    ...(action === "allow" && { confirm: handingOver(item) }),
  }));
  return { acting: useActing(act, offer), options };
}

/** A question that came from the session, and is not in its conversation: it wants a key. */
function Asked({ item, refresh }: { item: WaitingItem; refresh: () => void }) {
  const now = useData().now();
  const { acting, options } = useItemActing(item, refresh);
  return (
    <Card
      label="Request"
      title={waitingText({ ...item, detail: "" }, now)}
      status={waitingStatus(item.kind)}
      need
      options={<Options acting={acting} options={options} need />}
    >
      <ItemFacts item={item} />
    </Card>
  );
}

/** The end of a session: what waits for you there, and what can be done about it. */
export function ThreadEnd({ view }: { view: ThreadView }) {
  const { offer, attempt } = use(ActingContext);
  const { item, actions, refresh } = view;
  // Where it was tapped can be gone, and then nothing else says why it did not count.
  const gone = attempt !== null && offer.target(attempt.option.action, attempt.option.from) !== attempt.option.target;
  return (
    <div className="mt-5 space-y-3 empty:hidden">
      {actions.can.resolve !== undefined && <GoOn view={view} />}
      {actions.branch && <Branch branch={actions.branch} again={actions.can.resolve !== undefined} />}
      {item && item.actions.length > 0 && <Asked key={item.key} item={item} refresh={refresh} />}
      <Wait view={view} />
      {actions.can.resolve === undefined && <GoOn view={view} />}
      <NearlyFull view={view} />
      {gone && attempt.problem && (
        <p role="status" className="rounded-[1.125rem] bg-card p-4 text-[0.9375rem] text-medium wrap-anywhere">
          {attempt.problem}
        </p>
      )}
    </div>
  );
}

/** At the bottom of the panel of a run that is going. */
export function StopRun() {
  const acting = use(ActingContext);
  const target = acting.offer.target("stop");
  if (target === null) return null;
  return (
    <div className="border-t bg-card p-4 pt-3">
      <Options
        acting={acting}
        options={[{ action: "stop", target, words: SESSION.stop, icon: <Square aria-hidden /> }]}
      />
    </div>
  );
}

/** On an answer: a new session that knows everything up to there. `message`: of the answer. */
export function BranchFrom({ message }: { message: string }) {
  const acting = use(ActingContext);
  const target = acting.offer.target("branch", message);
  if (target === null) return null;
  const option: Option<SessionAction> = { action: "branch", target, words: SESSION.branch, from: message };
  const attempt = attemptOf(acting, [option]);
  const problem = attempt?.problem;
  return (
    <>
      <Button
        variant="icon"
        aria-label="New session from this answer"
        disabled={isGoing(attempt)}
        className="-my-3 [&>svg]:size-[1.125rem]"
        onClick={() => acting.start(option)}
      >
        <Split aria-hidden className="rotate-90" />
      </Button>
      <p role="status" className="min-w-0 basis-full text-sm text-medium empty:hidden">
        {isGoing(attempt) ? attempt.option.words.going : problem}
      </p>
    </>
  );
}

/** What opens a sheet with more to do, at the end of a row or a header. */
function MoreButton<A extends string>({ sheet, label, title, line, acting, options, className, children }: {
  sheet: ReturnType<typeof useSheet>;
  label: string;
  title: string;
  line: string;
  acting: Acting<A>;
  options: readonly Option<A>[];
  className?: string;
  /** In place of the options, for the one that opened it. */
  children?: ReactNode;
}) {
  return (
    <>
      <Button
        variant="icon"
        aria-haspopup="dialog"
        aria-label={label}
        // Over the link that covers a whole row.
        className={cn("relative [&>svg]:size-5", className)}
        onClick={sheet.open}
      >
        <Ellipsis aria-hidden />
      </Button>
      <Sheet dialog={sheet.dialog} title={title} line={line} close={sheet.close}>
        {sheet.opened > 0 && (children || <Options key={sheet.opened} acting={acting} options={options} rows />)}
      </Sheet>
    </>
  );
}

const MISSES = Object.values(MISS_KINDS);

/** At the end of its row: that this answer got past everything, and what kind of miss it was. `run`: that wrote it. */
export function MissedMenu({ run }: { run: string }) {
  const acting = use(ActingContext);
  const noted = use(MissedContext)?.[run];
  const sheet = useSheet();
  if (noted === undefined) return null;
  const about = (action: SessionAction): Option<SessionAction>[] => {
    const target = acting.offer.target(action, run);
    return target === null ? [] : [{ action, target, words: SESSION[action], from: run }];
  };
  const kind = noted?.kind ? MISS_KINDS[noted.kind] : undefined;
  const [title, line] =
    noted === null
      ? ["This answer", "Marking it only counts what the checks let through. Nothing starts."]
      : noted.kind === null
        ? ["What kind of miss was it?", "It is noted. You can leave this open."]
        : ["Noted", "This answer counts as one that got past everything."];
  return (
    <>
      <MoreButton
        sheet={sheet}
        label="More about this answer"
        title={title}
        line={line}
        acting={acting}
        options={["missed" as const, ...MISSES].flatMap(about)}
        className="-my-3 [&>svg]:size-[1.125rem]"
      />
      {noted && (
        <p className="min-w-0 basis-full text-sm text-medium">
          Noted: this got past everything{kind && ` (${SESSION[kind].label.toLowerCase()})`}
        </p>
      )}
    </>
  );
}

/** Under the answer they are about: what the bot can go on with from there. */
export function AnswerOffers({ run }: { run: string }) {
  const acting = use(ActingContext);
  const options = (["build_and_ship", "tldr", "where"] as const).flatMap((action): Option<SessionAction>[] =>
    acting.offer.target(action) === run ? [{ action, target: run, words: SESSION[action] }] : [],
  );
  if (options.length === 0) return null;
  return <Options acting={acting} options={options} />;
}

/** What closing leaves undone, one line each. */
const leftOpen = ({ open, branch }: ThreadActions): string[] => [
  ...(branch ? [`The branch ${branch.name} is not merged`] : []),
  ...open,
];

type Mark = keyof typeof MARK;
type MenuAction = SessionAction | Mark | "rename";
const isMark = (action: MenuAction): action is Mark => action in MARK;

/** What can be done to a whole session, whatever is going on in it. */
export function SessionMenu({ session, pinned, actions, refresh }: {
  session: Heading;
  pinned: boolean;
  actions: ThreadActions;
  refresh: (() => void) | undefined;
}) {
  const login = use(LoginContext);
  const show = use(NoteContext);
  const sheet = useSheet();
  const { id: thread, title } = session;
  const { started } = actions;
  const [along, setAlong] = useState(true);
  /** The opening of the sheet in which it is given a name. The next one starts with the options. */
  const [naming, setNaming] = useState(0);
  const left = leftOpen(actions);
  const also = along ? started.map(({ thread: id, target, title }) => ({ id, target, title })) : [];
  const toSession = useSessionAct(session, { refresh, closing: { left: left.length > 0, also } });
  const mark = pinned ? "unpin" : "pin";
  const act: Act<MenuAction> = async (tap, option) => {
    const { action } = option;
    // That one is done from its own field.
    if (action === "rename") return;
    if (!isMark(action)) return toSession(tap, { ...option, action });
    if (!login) return onlySample();
    await login.pin(thread, tap, action === "pin").finally(() => {
      refresh?.();
      askAgain();
    });
    sheet.close();
    show({ text: `${named(title)} is ${action === "pin" ? "pinned" : "not pinned any more"}` });
  };
  const offer = sessionOffer(actions);
  const acting = useActing<MenuAction>(act, {
    // The pin is not part of what can be done, so that alone does not say it changed.
    said: `${pinned}:${JSON.stringify(actions)}`,
    busy: (action) => action !== "rename" && !isMark(action) && offer.busy(action),
    target: (action, from) => (action === "rename" || isMark(action) ? (action === mark ? thread : null) : offer.target(action, from)),
  });
  const can = offered(actions.can, { where: SESSION.where, branch: SESSION.branch, close: SESSION.close }).map((option) =>
    option.action === "close" && left.length + started.length > 0
      ? {
          ...option,
          confirm: {
            ...(left.length > 0 ? CLOSE_ANYWAY : CLOSE_FAMILY),
            more: (
              <>
                {left.length > 0 && (
                  <>
                    <p>This is still open:</p>
                    <ul className="list-disc space-y-1 ps-5">
                      {left.map((line, n) => (
                        <li key={n}>{line}</li>
                      ))}
                    </ul>
                  </>
                )}
                {started.length > 0 && <AlsoClose started={started} checked={along} onChange={setAlong} />}
              </>
            ),
          },
        }
      : option,
  );
  const options: Option<MenuAction>[] = [
    { action: mark, target: thread, words: MARK[mark] },
    { action: "rename", target: thread, words: RENAME, open: () => setNaming(sheet.opened) },
    ...can,
  ];
  return (
    <MoreButton sheet={sheet} label="More" title={title} line={session.repo} acting={acting} options={options} className="-me-2">
      {naming > 0 && naming === sheet.opened && (
        <Rename
          id={thread}
          title={title}
          onDone={() => {
            refresh?.();
            sheet.close();
          }}
          onCancel={sheet.close}
        />
      )}
    </MoreButton>
  );
}

/** The same for a session that waits, from its row in a list. */
export function WaitMenu({ item }: { item: RestingItem }) {
  const { id: target, thread_id: id, title, repo, can } = item;
  const now = useData().now();
  const sheet = useSheet();
  const act = useSessionAct({ id, title, repo });
  const acting = useActing<SessionAction>(act, {
    said: item,
    busy: () => false,
    target: (action) => ((can as SessionAction[]).includes(action) ? target : null),
  });
  if (can.length === 0) return null;
  const words = waitWords(item);
  return (
    <MoreButton
      sheet={sheet}
      label={`Options: ${title || "this session"}`}
      title={title || "This session"}
      line={restText(item, now)}
      acting={acting}
      options={can.map((action) => ({ action, target, words: words[action] }))}
      className="-my-2 -me-3"
    />
  );
}
