import { ChevronRight } from "lucide-react";
import { useCallback, useEffect } from "react";
import type { FamilyDone, FamilySummary, Round, ThreadSummary } from "../../contract";
import { useData, usePaged } from "../lib/data";
import { projectColor } from "../lib/project";
import { doneByRepo, familyText, sortMembers } from "../lib/sessions";
import { cn } from "../lib/utils";
import { More, PagedRows } from "./more";
import { FoldArrow, Unfold, useFold } from "./motion";
import { RowTitle, SubLine } from "./row";
import { familyStatus, StatusIcon, statusOf } from "./status";

/** From the row above to this one. It ends in a corner at the last. */
const CONNECTOR =
  "before:absolute before:start-[1.5625rem] before:top-0 before:h-full before:w-0.5 before:bg-rail " +
  "after:absolute after:start-[1.5625rem] after:top-1/2 after:h-0.5 after:w-[0.9375rem] after:-translate-y-px after:bg-rail " +
  "last:before:h-1/2 last:before:w-[0.9375rem] last:before:rounded-es-[0.625rem] last:before:border-s-2 last:before:border-b-2 last:before:border-rail last:before:bg-transparent last:after:hidden";

interface MemberProps {
  member: ThreadSummary;
  /** The parent's project, a name says when a member lives elsewhere. */
  home: string;
  place: string;
  /** The thread that is open now. */
  current?: string | undefined;
}

function Member({ member, home, place, current }: MemberProps) {
  const status = statusOf(member.state);
  return (
    <div className="relative flex min-h-[3.25rem] items-center gap-3 py-[0.5625rem] ps-[3.125rem] pe-4">
      <StatusIcon status={status} className="size-5" />
      <div className="min-w-0 flex-1">
        <p className="text-[0.96875rem] leading-[1.35] font-semibold tracking-[-0.018em]">
          {member.id === current ? (
            <span aria-current="page" className="line-clamp-2 wrap-anywhere">
              {member.title}
            </span>
          ) : (
            <RowTitle to={member} place={place} />
          )}
        </p>
        <SubLine repo={member.repo} here={home}>
          {member.id === current ? "You are here" : member.last_line || status.label}
        </SubLine>
      </div>
      {member.id !== current && <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />}
    </div>
  );
}

const DASHES = 26;

/** One dash per session in its project's colour. In a big family one is for several. */
function Dashes({ groups }: { groups: { repo: string; count: number }[] }) {
  const total = groups.reduce((sum, g) => sum + g.count, 0);
  const each = Math.max(1, Math.ceil(total / DASHES));
  return (
    <span aria-hidden className="mt-2 flex gap-[0.5625rem] opacity-60">
      {groups.map(({ repo, count }) => {
        const dashes = Math.max(1, Math.round(count / each));
        return (
          <span key={repo} data-project={projectColor(repo)} className="flex max-w-40 gap-[0.1875rem]" style={{ flex: dashes }}>
            {Array.from({ length: dashes }, (_, n) => (
              <span key={n} className="h-[0.3125rem] flex-1 rounded-[0.1875rem] bg-project" />
            ))}
          </span>
        );
      })}
    </span>
  );
}

interface DoneProps extends Omit<MemberProps, "member" | "home"> {
  family: FamilySummary;
  done: readonly FamilyDone[];
  /** Only of this wave. Left out: of the whole family. */
  round?: Round | null;
}

function DoneMembers({ family, done, round, place, current }: DoneProps) {
  const parent = family.parent;
  const name = `${parent.id}:${round === undefined ? "all" : (round ?? "branches")}`;
  const [open, toggle] = useFold(`${place}:done:${name}`);
  const groups = doneByRepo(done);
  const count = groups.reduce((sum, g) => sum + g.count, 0);
  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="relative flex min-h-11 w-full items-start gap-3 py-[0.6875rem] ps-[3.125rem] pe-4 text-start hover:bg-muted"
      >
        <StatusIcon status={statusOf("completed")} hidden className="size-5" />
        <span className="min-w-0 flex-1 text-[0.90625rem] leading-5 text-medium">
          {count} done{groups.length > 1 && ` in ${groups.length} projects`}
          <Dashes groups={groups} />
        </span>
        <FoldArrow open={open} className="mt-0.5" />
      </button>
      {open && (
        <Unfold>
          <div className="bg-card">
            <DoneList family={family} round={round} name={name} count={count} place={place} current={current} />
          </div>
        </Unfold>
      )}
    </>
  );
}

interface DoneListProps extends Omit<DoneProps, "done" | "round"> {
  name: string;
  count: number;
  round: Round | null | undefined;
}

function DoneList({ family, round, name, count, place, current }: DoneListProps) {
  const data = useData();
  const { id, repo } = family.parent;
  const load = useCallback(
    async (cursor: string | null) => {
      const page = await data.family(id, round === undefined ? { cursor } : { round, cursor });
      return page && { items: page.members, cursor: page.cursor };
    },
    [data, id, round],
  );
  const paged = usePaged(`family:${name}`, null, load, (m) => m.id);
  const empty = paged.items.length === 0;
  useEffect(() => {
    if (empty) paged.loadMore();
    else paged.refresh();
    // When it opens, and when someone is done since. For the rest there is the button.
  }, [count]);
  return (
    <div className="pb-1">
      <PagedRows name={`family:${name}`} paged={paged} first={30}>
        {(items) => (
          <ul>
            {/* The one you are reading has its own row above these. */}
            {items.filter(({ id }) => id !== current).map((member) => (
              <li key={member.id}>
                <Member member={member} home={repo} place={place} current={current} />
              </li>
            ))}
          </ul>
        )}
      </PagedRows>
    </div>
  );
}

/** What is not done row by row, and the rest as one row. */
export function Members({ family, active, done, round, place, current }: DoneProps & { active: readonly ThreadSummary[] }) {
  const home = family.parent.repo;
  return (
    <More name={`${place}:members:${family.parent.id}:${round}`} items={active} first={15}>
      {(shown) => (
        <ul>
          {shown.map((member) => (
            <li key={member.id} className={cn("relative", CONNECTOR)}>
              <Member member={member} home={home} place={place} current={current} />
            </li>
          ))}
          {done.length > 0 && (
            <li className={cn("relative", CONNECTOR, "before:h-7 last:before:h-7 last:after:hidden")}>
              <DoneMembers
                family={family}
                done={done}
                place={place}
                current={current}
                {...(round === undefined ? {} : { round })}
              />
            </li>
          )}
        </ul>
      )}
    </More>
  );
}

/** Of the rows in it, to tell them from the row of the family itself. */
const PLACE = "member";

/** The foot of a family's row: how many, and on a tap which ones. */
export function FamilyFold({ family }: { family: FamilySummary }) {
  const [open, toggle] = useFold(`family:${family.parent.id}`);
  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        onClick={toggle}
        className="flex min-h-11 w-full items-center gap-[0.8125rem] bg-card px-4 py-[0.6875rem] text-start text-[0.90625rem] text-medium hover:bg-muted"
      >
        <StatusIcon status={familyStatus(family)} hidden className="mx-px size-5" />
        <span className="min-w-0 flex-1">{familyText(family)}</span>
        <FoldArrow open={open} />
      </button>
      {open && (
        <Unfold>
          <div className="rounded-b-panel bg-card pb-1">
            <Members family={family} active={sortMembers(family.active)} done={family.done} place={PLACE} />
          </div>
        </Unfold>
      )}
    </>
  );
}
