import { AlarmClock, Check, X } from "lucide-react";
import { type ReactNode, use, useEffect, useMemo, useRef, useState } from "react";
import { useHere } from "../lib/note";
import { newId } from "../lib/outbox";
import { INBOX_LIST, PickContext, type Picked, type Picking } from "../lib/picking";
import { UNKNOWN, whyNotSent } from "../lib/refused";
import { addStep, dropStep } from "../lib/router";
import { sessions } from "../lib/several";
import { useSidebar } from "../lib/wide";
import { useClose } from "./closing";
import { Choices } from "./later";
import { Sheet, useSheet } from "./sheet";
import { Button } from "./ui/button";

/** What is picked, for the lists, the rows in them and the bar. Back and Escape end it, and so does another page. */
export function PickScope({ children }: { children: ReactNode }) {
  const [now, setNow] = useState<Picking | null>(null);
  const on = now !== null;
  const picker = useMemo(() => {
    const stop = () => {
      setNow(null);
      dropStep();
    };
    return {
      now,
      start: (at: string, first?: Picked) => {
        if (!on) addStep();
        setNow({ at, picked: new Map(first && [[first.id, first]]) });
      },
      toggle: (row: Picked) =>
        setNow((before) => {
          if (!before) return before;
          const picked = new Map(before.picked);
          if (!picked.delete(row.id)) picked.set(row.id, row);
          return { ...before, picked };
        }),
      stop,
    };
  }, [now, on]);
  const { stop } = picker;
  useEffect(() => {
    if (!on) return;
    const gone = () => setNow(null);
    const onKey = (event: KeyboardEvent) => {
      // A sheet that is open closes first.
      if (event.key === "Escape" && !event.defaultPrevented && !document.querySelector("dialog[open]")) stop();
    };
    window.addEventListener("popstate", gone);
    window.addEventListener("hashchange", gone);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("popstate", gone);
      window.removeEventListener("hashchange", gone);
      window.removeEventListener("keydown", onKey);
    };
  }, [on, stop]);
  return <PickContext value={picker}>{children}</PickContext>;
}

const buttonOf = (list: string): string => `select-${list}`;

/** A way to pick without holding a row. For a finger it is not drawn: a screen reader still finds it. */
export function SelectButton({ list }: { list: string }) {
  const { now, start, stop } = use(PickContext);
  const on = now?.at === list;
  return (
    <div className="flex justify-end pointer-coarse:not-has-focus-visible:sr-only">
      <Button id={buttonOf(list)} variant="ghost" onClick={() => (on ? stop() : start(list))}>
        {on ? "Cancel" : "Select"}
      </Button>
    </div>
  );
}

/** In the place of the icon of a row. That one stays, for what it says. */
export const PickMark = ({ checked, children }: { checked: boolean; children: ReactNode }) => (
  <span className="relative flex shrink-0">
    {children}
    <span
      aria-hidden
      className={
        checked
          ? "absolute -inset-0.5 grid place-items-center rounded-full bg-foreground text-background"
          : "absolute -inset-0.5 rounded-full border-2 border-muted-foreground bg-card"
      }
    >
      {checked && <Check className="size-4" strokeWidth={3} />}
    </span>
  </span>
);

/** What to do with those that are picked. At the bottom of the screen, above a note. */
function Bar({ now }: { now: Picking }) {
  const { stop } = use(PickContext);
  const close = useClose();
  const sheet = useSheet();
  const bar = useRef<HTMLDivElement>(null);
  const [going, setGoing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  /** The bot may have closed them: another try has to be the same tap. */
  const unsure = useRef<{ of: string; tap: string } | null>(null);
  const those = [...now.picked.values()];
  const none = those.length === 0;
  /** An answer can come after you cancelled, and what you pick then is something else. */
  const here = useHere();
  const leave = () => {
    if (!here()) return;
    const inBar = bar.current?.contains(document.activeElement) ?? false;
    stop();
    if (inBar) document.getElementById(buttonOf(now.at))?.focus({ preventScroll: true });
  };
  const closeAll = async () => {
    const of = those.map(({ id }) => id).join();
    const tap = unsure.current?.of === of ? unsure.current.tap : newId();
    setGoing(true);
    setProblem(null);
    try {
      await close(those, tap);
      leave();
    } catch (error) {
      const why = whyNotSent(error);
      unsure.current = why === UNKNOWN ? { of, tap } : null;
      setProblem(why);
      setGoing(false);
    }
  };
  return (
    <div ref={bar} role="group" aria-label="Picked sessions" className="sticky bottom-[var(--note,0px)] z-20 bg-background">
      <div className="ease-content mx-auto max-w-2xl border-t px-2 pt-1.5 pb-[max(0.375rem,env(safe-area-inset-bottom))]">
        <div className="flex items-center gap-2">
          <Button variant="icon" aria-label="Cancel" onClick={leave}>
            <X aria-hidden />
          </Button>
          <p role="status" className="min-w-0 flex-1 text-[0.9375rem] font-semibold tabular-nums">
            {those.length} selected
          </p>
          <Button aria-haspopup="dialog" disabled={none || going} onClick={sheet.open}>
            <AlarmClock aria-hidden />
            Later
          </Button>
          <Button variant="primary" disabled={none || going} onClick={() => void closeAll()}>
            {going ? "Closing" : "Close"}
          </Button>
        </div>
        <p role="status" className="px-3 pt-1 text-sm text-medium empty:hidden">
          {problem}
        </p>
      </div>
      <Sheet dialog={sheet.dialog} title="Later" line={sessions(those.length)} close={sheet.close}>
        {sheet.opened > 0 && (
          <Choices
            key={sheet.opened}
            those={those.map(({ id, title }) => ({ id, title, until: null, short: false }))}
            onDone={() => {
              sheet.close();
              leave();
            }}
          />
        )}
      </Sheet>
    </div>
  );
}

/** `beside`: at the end of the list that is next to a page. It is in one place at a time. */
export function PickBar({ beside = false }: { beside?: boolean }) {
  const { now } = use(PickContext);
  const sidebar = useSidebar();
  return now && (sidebar && now.at === INBOX_LIST) === beside ? <Bar key={now.at} now={now} /> : null;
}
