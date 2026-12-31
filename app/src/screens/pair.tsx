import { type FormEvent, use, useState } from "react";
import { HomeLink, Message, useTitle } from "../components/page";
import { Button } from "../components/ui/button";
import { minutes } from "../lib/format";
import { LoginContext, usePaired } from "../lib/login";
import { Refused } from "../lib/refused";
import { homeHref, parseRoute, replaceAddress } from "../lib/router";

function reason(error: unknown): string {
  if (!(error instanceof Refused)) return "The bot could not be reached. Is Tailscale on?";
  if (error.code === "unauthorized") return "This code is wrong, used or too old. Ask for a new one.";
  if (error.code === "rate_limited") return `Too many tries. Try again in ${minutes(error.retryAfter ?? 60)}.`;
  return error.said ?? "Something went wrong in the bot.";
}

/**
 * Lets this device in, with a code from another device or from the bot. The link
 * that comes with it fills it in, and it is only used after a tap: a preview that
 * opens the link must not use it up.
 */
export function PairScreen({ code: given }: { code: string }) {
  const login = use(LoginContext);
  const paired = usePaired();
  const [code, setCode] = useState(given);
  const [state, setState] = useState<{ busy: boolean; problem: string | null }>({ busy: false, problem: null });
  useTitle("Connect this device");

  const connect = async (event: FormEvent) => {
    event.preventDefault();
    if (state.busy || !login) return;
    setState({ busy: true, problem: null });
    try {
      await login.pair(code.trim());
      // Any other page was only waiting for this, and is there now.
      if (parseRoute(window.location.hash).page === "pair") replaceAddress(homeHref());
    } catch (error) {
      setState({ busy: false, problem: reason(error) });
    }
  };
  return (
    <Message title={paired ? "Connect this device again" : "Connect this device"}>
      <p className="text-medium">
        Get a code on a device that is connected, under Devices and apps, or with{" "}
        <code className="font-mono text-foreground">/app pair</code> in Discord, or on the bot's PC with{" "}
        <code className="font-mono text-foreground wrap-anywhere">python scripts/app_pair.py</code>. It works once, for five minutes.
      </p>
      <form onSubmit={connect} className="flex w-full flex-col gap-3">
        <label className="flex flex-col gap-1.5 text-sm font-medium text-medium">
          Code
          <input
            value={code}
            onChange={(event) => setCode(event.target.value)}
            required
            maxLength={20}
            autoCapitalize="characters"
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            className="min-h-12 w-full rounded-[0.8125rem] border bg-card px-4 font-mono text-lg tracking-[0.12em] text-foreground uppercase"
          />
        </label>
        <Button type="submit" variant="primary" disabled={state.busy} className="min-h-12">
          {state.busy ? "Connecting" : "Connect"}
        </Button>
      </form>
      {state.problem && (
        <p role="alert" className="text-[0.9375rem] font-medium">
          {state.problem}
        </p>
      )}
      <p className="text-sm text-muted-foreground">
        A connected device shows all your sessions, and can do what you can: write to them, merge, deploy, and give out a
        key you stored. If you lose one, take it off the list under Devices and apps.
      </p>
      {paired && <HomeLink />}
    </Message>
  );
}
