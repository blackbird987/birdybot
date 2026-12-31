import { RotateCw } from "lucide-react";
import { useEffect } from "react";
import type { BotSelf, RestartWait } from "../../contract";
import { type Changing, problemOf } from "../lib/changing";
import { useData } from "../lib/data";
import { MINUTE, span, when } from "../lib/format";
import { expectRestart } from "../lib/restart";
import { Part, Problem } from "./part";
import { Sheet, useSheet } from "./sheet";
import { Button } from "./ui/button";

/* Which version of the bot runs, and starting it again at a quiet moment. */

const PLACE = "restart";

const Lines = ({ lines }: { lines: readonly string[] }) => (
  <ul className="flex list-disc flex-col gap-1 ps-5 wrap-anywhere marker:text-muted-foreground">
    {lines.map((line, at) => (
      <li key={at}>{line}</li>
    ))}
  </ul>
);

const WAITS: Record<RestartWait["state"], string> = {
  put_off: "It waits for a quiet moment, and everything goes on as always until then.",
  holding: "It waits for what works now. What starts by itself waits until after it.",
  going: "It starts again now. This page comes back by itself.",
};

function Waiting({ restart: { state, since, until }, works }: { restart: RestartWait; works: readonly string[] }) {
  const now = useData().now();
  return (
    <div className="flex flex-col gap-2 text-[0.9375rem]">
      <p role="status">
        <b className="font-semibold">{state === "going" ? "Restarting." : `A restart was asked for at ${when(since, now)}.`}</b> {WAITS[state]}
      </p>
      {state !== "going" && (
        <>
          {works.length > 0 && <Lines lines={works} />}
          <p className="text-medium">It goes ahead by {when(until, now)}, and can't be called off.</p>
        </>
      )}
    </div>
  );
}

/** What it costs, said before anything is asked for. The minutes are the bot's own. */
function Before({ bot, changing, close }: { bot: BotSelf; changing: Changing; close(): void }) {
  const busy = changing.busy === PLACE;
  return (
    <div className="flex flex-col gap-4 px-2 text-[0.9375rem] leading-[1.45]">
      {bot.works.length === 0 ? (
        <p>Nothing works right now, so it starts again at once.</p>
      ) : (
        <>
          <div className="flex flex-col gap-1.5">
            <p className="font-semibold">Working now</p>
            <Lines lines={bot.works} />
          </div>
          <p>
            It waits for a quiet moment, at most about {span(bot.longest_min * MINUTE)}. What still works then is stopped, and goes on after the
            start. A job in the background may take up to {span(bot.background_min * MINUTE)}.
          </p>
        </>
      )}
      <p className="text-medium">Once asked for, it can't be called off.</p>
      <Problem>{problemOf(changing, PLACE)}</Problem>
      <Button
        variant="primary"
        disabled={changing.busy !== null}
        onClick={() => void changing.ask(PLACE, (login, id) => login.restart(id)).then((done) => done && close())}
      >
        {busy ? "Asking" : "Restart when idle"}
      </Button>
    </div>
  );
}

export function BotVersion({ bot, changing }: { bot: BotSelf; changing: Changing }) {
  const now = useData().now();
  const { dialog, opened, open, close } = useSheet();
  const { version, since, newer, restart, works } = bot;
  const going = restart?.state === "going";
  // Not before: one that waits can take an hour, and no answer is something else until then.
  useEffect(() => {
    if (going) expectRestart();
  }, [going]);
  return (
    <Part title={`Version ${version}`} line={since === null ? "This is what runs." : `Runs since ${when(since, now)}.`}>
      {newer && (
        <div className="flex flex-col gap-1.5 text-[0.9375rem]">
          <p className="font-medium">{newer.version === null ? "Newer work" : `Version ${newer.version}`} is merged, and runs after a restart.</p>
          {newer.changes.length > 0 && <Lines lines={newer.changes} />}
        </div>
      )}
      {restart ? (
        <Waiting restart={restart} works={works} />
      ) : (
        <>
          <Button variant={newer ? "primary" : "soft"} className="self-start" onClick={open}>
            <RotateCw aria-hidden />
            Restart when idle
          </Button>
          <Sheet dialog={dialog} title="Restart when idle" line={newer?.version ? `From ${version} to ${newer.version}` : `Version ${version}`} close={close}>
            {opened > 0 && <Before key={opened} bot={bot} changing={changing} close={close} />}
          </Sheet>
        </>
      )}
    </Part>
  );
}
