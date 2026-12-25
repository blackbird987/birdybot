import { type ReactNode, useEffect, useRef, useState } from "react";
import type { FamilySummary, ThreadSummary } from "../../contract";
import { closeTo, threadHref } from "../lib/router";
import { familyRounds, familyText, roundIn } from "../lib/sessions";
import { Members } from "./family";
import { IN_SHEET } from "./links";
import { Panel } from "./panel";
import { Row } from "./row";
import { Sheet } from "./sheet";
import { statusOf } from "./status";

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
  const mine = isParent ? rounds[0]?.round : roundIn(family, thread);
  const nameOf = (round: number | null) => {
    if (round === null) return "Branches";
    if (round !== mine) return `Round ${round}`;
    return isParent ? "Latest round" : "This round";
  };
  // The round you are in first, then the newest.
  rounds.sort((a, b) => Number(b.round === mine) - Number(a.round === mine));
  return (
    <div className="space-y-5">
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
    <Sheet
      dialog={dialog}
      title={family.parent.title}
      line={familyText(family)}
      close={close}
      // The address decides, so Escape asks for that instead of closing it here.
      onCancel={(event) => {
        event.preventDefault();
        close();
      }}
      onClose={close}
    >
      {filled && <FamilyList family={family} thread={thread} />}
    </Sheet>
  );
}
