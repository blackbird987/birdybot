import { use, useEffect } from "react";
import { useData } from "../lib/data";
import { LoginContext, useOutbox } from "../lib/login";
import { useSentNote } from "../lib/note";
import type { Addressed } from "../lib/outbox";
import type { OnItsWay } from "../lib/overlay";
import { UNKNOWN } from "../lib/refused";
import { placeHref } from "../lib/router";
import { HeldChoices, heldText } from "./held";
import { More } from "./more";
import { Slide } from "./motion";
import { Panel, Section } from "./panel";
import { FilesLine, PicturesLine } from "./pictures";
import { ProjectMark } from "./project";
import { RemarksLine } from "./remarks";
import { statusOf, StatusIcon } from "./status";
import { Button, buttonVariants } from "./ui/button";
import { ClipsLine } from "./voice";

const NONE: readonly never[] = [];

/** What did not get out, in every thread or only in those of `repo`. */
export function useStuck(repo?: string): readonly Addressed[] {
  const all = useOutbox<readonly Addressed[]>((outbox) => outbox.stuck(), NONE);
  return repo === undefined ? all : all.filter((message) => message.repo === repo);
}

/** While somebody looks at them, find out whether they did arrive or were let go. */
export function useCheck() {
  const outbox = use(LoginContext)?.outbox;
  const every = useData().every?.page ?? null;
  useEffect(() => {
    if (!outbox || every === null) return;
    let asking = false;
    const check = async () => {
      if (asking || document.hidden) return;
      asking = true;
      await outbox.check().finally(() => (asking = false));
    };
    void check();
    const timer = window.setInterval(() => void check(), every);
    return () => window.clearInterval(timer);
  }, [outbox, every]);
}

/** What was just sent from here, for `layOver`. */
export const useOnItsWay = (): readonly OnItsWay[] => useOutbox<readonly OnItsWay[]>((outbox) => outbox.onItsWay(), NONE);

function Stuck({ message }: { message: Addressed }) {
  const outbox = use(LoginContext)?.outbox;
  const note = useSentNote();
  const { id, to, title, repo, text, clips, pictures, files, remarks, state, problem, asks } = message;
  const held = state === "held";
  const status = statusOf(held ? "waiting" : "failed");
  return (
    <li className="px-4 pt-3.5 pb-3">
      <div className="flex items-start gap-3">
        {repo && <ProjectMark name={repo} />}
        <div className="min-w-0 flex-1">
          <h3 className="line-clamp-2 leading-[1.35] font-semibold tracking-[-0.018em] wrap-anywhere">
            {title || "Untitled session"}
          </h3>
          {text !== "" && <p className="mt-0.5 line-clamp-2 text-[0.9375rem] text-muted-foreground wrap-anywhere">{text}</p>}
          {remarks && <RemarksLine remarks={remarks} />}
          {clips.length > 0 && <ClipsLine clips={clips} />}
          {pictures.length > 0 && <PicturesLine pictures={pictures} />}
          {files.length > 0 && <FilesLine files={files} />}
          <p className="mt-1.5 flex items-start gap-1.5 text-sm text-medium">
            <StatusIcon status={status} hidden className="mt-[0.1875rem] size-3.5" />
            <span className="min-w-0 wrap-anywhere">{held ? heldText(message) : (problem ?? UNKNOWN)}</span>
          </p>
          {held && <HeldChoices to={to} message={message} className="mt-3" />}
        </div>
      </div>
      <div className="mt-2 flex flex-wrap justify-end gap-1">
        <Button variant="ghost" onClick={() => outbox?.remove(to, [id])}>
          Remove
        </Button>
        <a href={placeHref(to)} className={buttonVariants({ variant: "ghost" })}>
          Open
        </a>
        <Button onClick={() => outbox && note(to, { title, repo }, outbox.retry(to, id))}>{asks ? "Send it now" : "Try again"}</Button>
      </div>
    </li>
  );
}

/** On top of everything else: you think these arrived. */
export const NotSent = ({ messages }: { messages: readonly Addressed[] }) => messages.length > 0 && <AllStuck messages={messages} />;

function AllStuck({ messages }: { messages: readonly Addressed[] }) {
  useCheck();
  return (
    <Section title="Not sent" count={messages.length} className="text-fail">
      <More name="stuck" items={messages} first={3}>
        {(shown) => (
          <Slide>
            <Panel className="bg-card">
              <ul className="divided">
                {shown.map((message) => (
                  <Stuck key={message.id} message={message} />
                ))}
              </ul>
            </Panel>
          </Slide>
        )}
      </More>
    </Section>
  );
}
