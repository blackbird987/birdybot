import { X } from "lucide-react";
import { type ReactNode, useEffect, useId, useRef, useState } from "react";
import type { FamilySummary, ThreadSummary } from "../../contract";
import { closeTo, threadHref } from "../lib/router";
import { familyRounds, familyText } from "../lib/sessions";
import { cn } from "../lib/utils";
import { Members } from "./family";
import { IN_SHEET } from "./links";
import { Panel } from "./panel";
import { Row } from "./row";
import { statusOf } from "./status";
import { buttonVariants } from "./ui/button";

function Group({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="px-2 text-sm font-semibold text-medium">{title}</h3>
      <Panel>{children}</Panel>
    </section>
  );
}

function FamilyList({ family, thread }: { family: FamilySummary; thread: ThreadSummary }) {
  const { parent } = family;
  const isParent = parent.id === thread.id;
  const rounds = familyRounds(family, thread);
  const mine = isParent ? rounds[0]?.round : thread.parent?.round;
  const nameOf = (round: number | null) => {
    if (round === null) return "Branches";
    if (round !== mine) return `Round ${round}`;
    return isParent ? "Latest round" : "This round";
  };
  // The round you are in first, then the newest.
  rounds.sort((a, b) => Number(b.round === mine) - Number(a.round === mine));
  return (
    <div className="space-y-5 px-3 pb-[max(1.25rem,env(safe-area-inset-bottom))]">
      <Group title="Started from">
        {isParent ? (
          <p aria-current="page" className="bg-card px-4 py-3 font-semibold wrap-anywhere">
            {parent.title}
            <span className="block text-sm font-normal text-muted-foreground">You are here</span>
          </p>
        ) : (
          <Row status={statusOf(parent.state)} to={parent} place={IN_SHEET} line={parent.last_line} className="bg-card" />
        )}
      </Group>
      {rounds.map(({ round, active, done }) => (
        <Group key={round} title={nameOf(round)}>
          <div className="bg-card">
            <Members family={family} active={active} done={done} round={round} place={IN_SHEET} current={thread.id} />
          </div>
        </Group>
      ))}
    </div>
  );
}

/**
 * Everything the family of a thread holds, on top of that thread. Whether it is
 * open is in the address, so the browser's Back closes it.
 */
export function FamilySheet({ family, thread, open }: { family: FamilySummary; thread: ThreadSummary; open: boolean }) {
  const title = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  /** Closing is under way, and must not be asked for twice. */
  const closing = useRef(false);
  // It stays while it slides away, and is not there before it was asked for.
  const [filled, setFilled] = useState(open);
  if (open && !filled) setFilled(true);

  useEffect(() => {
    closing.current = false;
    const sheet = dialog.current;
    if (!sheet || sheet.open === open) return;
    if (open) sheet.showModal();
    else sheet.close();
  }, [open]);

  const close = () => {
    if (!open || closing.current) return;
    closing.current = true;
    closeTo(threadHref(thread.id));
  };
  return (
    <dialog
      ref={dialog}
      aria-labelledby={title}
      // The address decides, so Escape asks for that instead of closing it here.
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClose={close}
      onClick={(event) => {
        // What is in the sheet covers all of it, so this is next to it.
        if (event.target === event.currentTarget) close();
      }}
      className="sheet"
    >
      {filled && (
        <div className="flex max-h-[inherit] flex-col">
          <div className="flex items-start gap-3 py-2 ps-5 pe-3">
            <div className="min-w-0 flex-1 py-2">
              <h2 id={title} className="line-clamp-2 text-[1.0625rem] leading-snug font-bold tracking-[-0.02em] wrap-anywhere">
                {family.parent.title}
              </h2>
              <p className="text-sm text-muted-foreground">{familyText(family)}</p>
            </div>
            <button type="button" aria-label="Close" onClick={close} className={cn(buttonVariants({ variant: "icon" }))}>
              <X aria-hidden />
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
            <FamilyList family={family} thread={thread} />
          </div>
        </div>
      )}
    </dialog>
  );
}
