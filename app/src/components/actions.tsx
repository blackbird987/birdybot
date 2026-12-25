import { GitMerge, Square } from "lucide-react";
import { createContext, type ReactNode, use, useEffect, useId, useRef, useState } from "react";
import type { BranchAction, SessionAction, ThreadActions } from "../../contract";
import { newId } from "../lib/outbox";
import { UNKNOWN, whyNotSent } from "../lib/refused";
import { cn } from "../lib/utils";
import { DiscordLink } from "./links";
import { StatusIcon, statusOf } from "./status";
import { Button } from "./ui/button";

/*
 * What can be done to a session besides talking to it: merge or discard its
 * branch, and stop its run. Whether it can be done now is what the bot says
 * (`ThreadResponse.actions`), never what an old message still offers.
 */

/** Does it: the tap's own id, what, and to which run. Rejects when it did not count. */
export type Act = (id: string, action: SessionAction, run: string) => Promise<unknown>;

/** One tap, until the page itself says what came of it. */
interface Attempt {
  id: string;
  action: SessionAction;
  run: string;
  /** `unsure`: no answer came, so it can have arrived all the same. */
  state: "sending" | "sent" | "refused" | "unsure";
  problem: string | null;
  /** What the bot offered when it took it. Null once it took too long to wait for something else. */
  seen: ThreadActions | null;
}

interface Acting {
  actions: ThreadActions;
  attempt: Attempt | null;
  start(action: SessionAction, run: string): void;
}

/** Null where nothing can be sent. */
export const ActingContext = createContext<Acting | null>(null);

/** After this long it is offered again, when nothing else came of it. */
const PATIENCE = 20_000;

function isOver({ action, run, state, seen }: Attempt, actions: ThreadActions): boolean {
  const { stop, branch } = actions;
  const offered = action === "stop" ? stop : (branch?.instance_id ?? null);
  const busy = action !== "stop" && branch?.busy === true;
  switch (state) {
    case "sending":
      return false;
    case "sent":
      return !busy && (seen === null || (action === "stop" ? offered !== run : actions !== seen));
    // It did arrive, or there is nothing left to try again.
    case "unsure":
      return busy || offered !== run;
    // Why not stays to be read, until there is something else to do.
    case "refused":
      return busy || (offered !== null && offered !== run);
  }
}

/** Belongs to the thread and not to a button: the button can go while it is still being done. */
export function useActing(act: Act | null, actions: ThreadActions): Acting | null {
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const newest = useRef(actions);
  useEffect(() => {
    newest.current = actions;
  }, [actions]);
  const over = attempt !== null && isOver(attempt, actions);
  if (over) setAttempt(null);
  useEffect(() => {
    if (attempt?.state !== "sent" || attempt.seen === null) return;
    const timer = window.setTimeout(() => setAttempt((now) => (now === attempt ? { ...now, seen: null } : now)), PATIENCE);
    return () => window.clearTimeout(timer);
  }, [attempt]);
  if (!act) return null;

  const start = (action: SessionAction, run: string) => {
    // One the bot may have taken is the same tap once more. One it took is not.
    const again = attempt?.state === "unsure" && attempt.action === action && attempt.run === run;
    const id = again ? attempt.id : newId();
    const settle = (state: Attempt["state"], problem: string | null) =>
      setAttempt((now) => (now?.id === id ? { ...now, state, problem, seen: newest.current } : now));
    setAttempt({ id, action, run, state: "sending", problem: null, seen: null });
    act(id, action, run).then(
      () => settle("sent", null),
      (error: unknown) => {
        const problem = whyNotSent(error);
        settle(problem === UNKNOWN ? "unsure" : "refused", problem);
      },
    );
  };
  return { actions, attempt: over ? null : attempt, start };
}

const isGoing = (attempt: Attempt | null): attempt is Attempt => attempt?.state === "sending" || attempt?.state === "sent";

/**
 * The second question before something is lost. It is about one run: when
 * something else is offered in the meantime, it is not asked any more.
 */
function useConfirm(run: string | null) {
  const [asked, setAsked] = useState<string | null>(null);
  const goBack = useRef(false);
  return {
    open: run !== null && asked === run,
    ask: () => setAsked(run),
    close(back: boolean) {
      goBack.current = back;
      setAsked(null);
    },
    /** On the button that asks: after Cancel that is where you were. */
    opener(button: HTMLButtonElement | null) {
      if (!button || !goBack.current) return;
      goBack.current = false;
      button.focus();
    },
  };
}

/** `question`: the id of what it asks. */
function Confirm({ question, yes, onYes, onCancel }: { question: string; yes: string; onYes(): void; onCancel(): void }) {
  const cancel = useRef<HTMLButtonElement>(null);
  // Not on the other one: Enter must not go through on its own.
  useEffect(() => cancel.current?.focus(), []);
  return (
    <div role="group" aria-labelledby={question} className="flex flex-wrap gap-[0.5625rem] *:flex-1 *:whitespace-nowrap">
      <Button variant="primary" onClick={onYes}>
        {yes}
      </Button>
      <Button ref={cancel} onClick={onCancel}>
        Cancel
      </Button>
    </div>
  );
}

const CARD = "rounded-[1.125rem] p-4 outline-none";
const NEED = "bg-linear-to-b from-need-from to-need-to pt-[0.9375rem] text-need-text";

const Name = ({ children }: { children: string }) => <span className="font-mono text-[0.9em] wrap-anywhere">{children}</span>;

function progress(attempt: Attempt | null, { name, into }: BranchAction): ReactNode {
  const branch = <Name>{name}</Name>;
  if (!attempt) return <>{branch} is being merged or discarded</>;
  const sending = attempt.state === "sending";
  if (attempt.action === "discard") return sending ? <>Asking to discard {branch}</> : <>Discarding {branch}</>;
  if (sending) return <>Asking to merge {branch}</>;
  return into === null ? <>Merging {branch}</> : <>Merging {branch} into <Name>{into}</Name></>;
}

/** A branch that is ready: merge it or throw it away. */
function Branch({ branch, discordUrl }: { branch: BranchAction; discordUrl: string }) {
  const acting = use(ActingContext);
  const card = useRef<HTMLElement>(null);
  const question = useId();
  const { instance_id: run, name, into, busy } = branch;
  const confirm = useConfirm(run);
  const attempt = acting?.attempt && acting.attempt.action !== "stop" ? acting.attempt : null;
  const going = isGoing(attempt) ? attempt : null;
  const start = (action: SessionAction) => {
    // What was tapped goes away.
    card.current?.focus({ preventScroll: true });
    confirm.close(false);
    acting?.start(action, run);
  };
  if (busy || going) {
    return (
      <section ref={card} tabIndex={-1} aria-label="Branch" className={cn(CARD, "flex gap-3 bg-card text-[0.9375rem]")}>
        <StatusIcon status={statusOf("running")} hidden />
        <p role="status" className="min-w-0 flex-1 wrap-anywhere">
          {progress(going, branch)}
        </p>
      </section>
    );
  }
  return (
    <section ref={card} tabIndex={-1} aria-label="Branch" className={cn(CARD, NEED, "flex flex-col gap-3.5")}>
      <div className="flex gap-3 text-[0.96875rem] leading-[1.45]">
        <StatusIcon status={{ tone: "need", label: "Needs you", Icon: GitMerge }} />
        <div id={question} className="min-w-0 flex-1">
          <h2 className="font-semibold">{confirm.open ? "Discard this work?" : "Merge this work?"}</h2>
          <p className="text-[0.9375rem] wrap-anywhere">
            {confirm.open ? (
              <>
                That deletes <Name>{name}</Name> and everything on it, and it can't be undone.
              </>
            ) : (
              <>
                It is on <Name>{name}</Name>
                {into !== null && (
                  <>
                    {" "}
                    and goes into <Name>{into}</Name>
                  </>
                )}
              </>
            )}
          </p>
        </div>
      </div>
      {!acting ? (
        <DiscordLink href={discordUrl} variant="need" className="w-full">
          Merge or Discard in Discord
        </DiscordLink>
      ) : confirm.open ? (
        <Confirm question={question} yes="Discard the work" onYes={() => start("discard")} onCancel={() => confirm.close(true)} />
      ) : (
        <div className="flex flex-wrap gap-[0.5625rem] *:flex-1">
          <Button variant="need" onClick={() => start("merge")}>
            Merge
          </Button>
          <Button ref={confirm.opener} onClick={confirm.ask}>
            Discard
          </Button>
        </div>
      )}
      <p role="status" className="text-sm empty:hidden">
        {attempt?.problem}
      </p>
    </section>
  );
}

/**
 * The end of a thread: its branch, when that can be merged or discarded.
 * `elsewhere` is what only Discord offers for it, by button label.
 */
export function BranchCard({ branch, elsewhere, discordUrl }: {
  branch: BranchAction | null;
  elsewhere: readonly string[];
  discordUrl: string;
}) {
  const acting = use(ActingContext);
  const attempt = acting?.attempt;
  // Where it was tapped is gone, and why it was refused is not said anywhere else.
  const homeless = attempt?.problem && (attempt.action === "stop" ? acting?.actions.stop !== attempt.run : !branch);
  return (
    <div className="mt-5 space-y-3 empty:hidden">
      {branch && <Branch branch={branch} discordUrl={discordUrl} />}
      {!branch && elsewhere.length > 0 && (
        <section aria-label="Branch" className={cn(CARD, NEED, "space-y-3.5")}>
          <div className="flex gap-3 text-[0.96875rem] leading-[1.45]">
            <StatusIcon status={statusOf("waiting")} />
            <p className="min-w-0 flex-1">This waits for you, and only Discord can do it now</p>
          </div>
          <DiscordLink href={discordUrl} variant="need" className="w-full">
            {elsewhere.join(" or ")} in Discord
          </DiscordLink>
        </section>
      )}
      {homeless && (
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
  const place = useRef<HTMLDivElement>(null);
  const question = useId();
  const run = acting?.actions.stop ?? null;
  const confirm = useConfirm(run);
  if (!acting || run === null) return null;
  const attempt = acting.attempt?.action === "stop" ? acting.attempt : null;
  const stop = () => {
    place.current?.focus({ preventScroll: true });
    confirm.close(false);
    acting.start("stop", run);
  };
  return (
    <div ref={place} tabIndex={-1} className="flex flex-col gap-3 border-t bg-card p-4 pt-3 outline-none">
      {confirm.open ? (
        <>
          <p id={question} className="text-[0.9375rem] leading-[1.45]">
            Stop this run? It ends where it is now.
          </p>
          <Confirm question={question} yes="Stop the run" onYes={stop} onCancel={() => confirm.close(true)} />
        </>
      ) : (
        !isGoing(attempt) && (
          <Button ref={confirm.opener} className="w-full" onClick={confirm.ask}>
            <Square aria-hidden />
            Stop
          </Button>
        )
      )}
      <p role="status" className="text-sm text-medium empty:hidden">
        {attempt?.state === "sending" && "Asking to stop"}
        {attempt?.state === "sent" && "Stopping"}
        {attempt?.problem}
      </p>
    </div>
  );
}
