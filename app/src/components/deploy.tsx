import { Rocket } from "lucide-react";
import type { ReactNode } from "react";
import type { ProjectDeploy, WaitingItem } from "../../contract";
import { useData } from "../lib/data";
import { shortAgo } from "../lib/format";
import { settingsHref } from "../lib/router";
import { isGoing, Options } from "./acting";
import { useItemActing } from "./actions";
import { Drawer } from "./drawer";
import { ItemFacts } from "./item-facts";
import { FoldArrow, Unfold, useFold } from "./motion";
import { StatusIcon, statusOf } from "./status";

/** How the last one went, whoever started it, and what the command said. */
function Last({ last: { ok, text, output, at } }: { last: NonNullable<ProjectDeploy["last"]> }) {
  const now = useData().now();
  const [open, toggle] = useFold("deploy-output");
  return (
    <div>
      <p className="flex items-center gap-2">
        <StatusIcon status={statusOf(ok ? "completed" : "failed")} hidden />
        <span className="flex-1">{ok ? "The last deploy worked" : "The last deploy failed"}</span>
        <span className="text-[0.8125rem] text-muted-foreground tabular-nums">{shortAgo(at, now)}</span>
      </p>
      {text && <p className="pt-1 text-medium wrap-anywhere">{text}</p>}
      {output.length > 0 && (
        <>
          <button type="button" aria-expanded={open} onClick={toggle} className="flex min-h-11 w-full items-center gap-2 text-start text-medium">
            <span className="flex-1">What it said</span>
            <FoldArrow open={open} />
          </button>
          {open && (
            <Unfold>
              <code className="block rounded-xl bg-black/20 px-3 py-2 font-mono text-[0.8125rem] leading-[1.6] whitespace-pre-wrap wrap-anywhere">
                {output.join("\n")}
              </code>
            </Unfold>
          )}
        </>
      )}
    </div>
  );
}

function DeployFold({ deploy: { label, last }, side, children }: { deploy: ProjectDeploy; side?: string; children: ReactNode }) {
  const now = useData().now();
  return (
    <Drawer name="deploy" Icon={Rocket} title={label} side={side ?? (last && `${last.ok ? "" : "Failed "}${shortAgo(last.at, now)}`)}>
      <div className="space-y-3.5 px-4 pb-4 text-[0.9375rem] leading-[1.45]">
        {children}
        {last && <Last last={last} />}
      </div>
    </Drawer>
  );
}

/** The command as it stands, and the way to run it. */
function Ready({ deploy, item }: { deploy: ProjectDeploy; item: WaitingItem }) {
  // Not in what opens: a tap goes on when that is closed again.
  const { acting, options } = useItemActing(item, undefined, deploy.label);
  const asked = isGoing(acting.attempt) ? acting.attempt.option.words.going : null;
  const unread = item.actions.includes("approve");
  const going = item.busy ? "Deploying" : asked;
  return (
    <DeployFold deploy={deploy} {...(going ? { side: going } : unread && { side: "Not approved" })}>
      <ItemFacts item={item} />
      {unread && <p className="text-medium">You have not approved this command yet. Nothing runs before you do.</p>}
      {item.busy ? <p role="status">Deploying. How it went shows here.</p> : <Options acting={acting} options={options} />}
    </DeployFold>
  );
}

/** How a project goes out, whenever you want. */
export function DeployDrawer({ deploy }: { deploy: ProjectDeploy }) {
  if (deploy.item) return <Ready deploy={deploy} item={deploy.item} />;
  return (
    <DeployFold deploy={deploy} {...(!deploy.bot && { side: "Waits for you" })}>
      <p className="text-medium">
        {deploy.bot ? (
          <>
            This is the bot itself. What is merged runs after a restart, and that is under{" "}
            <a href={settingsHref()} className="font-semibold text-foreground underline underline-offset-4">
              Settings
            </a>
            .
          </>
        ) : (
          "This deploy waits for you. It is at the top of this page, with everything it takes along."
        )}
      </p>
    </DeployFold>
  );
}
