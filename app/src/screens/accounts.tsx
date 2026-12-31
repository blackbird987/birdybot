import { ExternalLink } from "lucide-react";
import { type FormEvent, use, useEffect, useRef, useState } from "react";
import type { AccountAction, AccountsResponse, ClaudeAccount, SignIn } from "../../contract";
import { BackLink, useHasBack } from "../components/links";
import { Content, useScroll, useTitle } from "../components/page";
import { Panel, Section } from "../components/panel";
import { Problem, TimeLeft, useLeft } from "../components/part";
import { Button, buttonVariants } from "../components/ui/button";
import { goesOn, useAccounts, useData } from "../lib/data";
import { when } from "../lib/format";
import { type Login, LoginContext } from "../lib/login";
import { whyNot } from "../lib/refused";
import { cn } from "../lib/utils";

/** What the page does with the bot. The bot answers with how it is after that. */
interface Asking {
  /** What is on its way, by its place and what it does. */
  busy: string | null;
  problem: { place: string; text: string } | null;
  /** The last thing that was done about an account, until something else is. */
  done: { place: string; what: AccountAction } | null;
  ask(place: string, what: AccountAction | "code" | "stop", send: (login: Login) => Promise<AccountsResponse>): Promise<boolean>;
}

function useAsking(take: (now: AccountsResponse) => void): Asking | null {
  const login = use(LoginContext);
  const [state, setState] = useState<Omit<Asking, "ask">>({ busy: null, problem: null, done: null });
  if (!login) return null;
  return {
    ...state,
    async ask(place, what, send) {
      if (state.busy !== null) return false;
      setState({ busy: `${place}:${what}`, problem: null, done: null });
      try {
        take(await send(login));
        setState({ busy: null, problem: null, done: what === "code" || what === "stop" ? null : { place, what } });
        return true;
      } catch (error) {
        setState({ busy: null, problem: { place, text: whyNot(error) }, done: null });
        return false;
      }
    },
  };
}

/** The words on each button, and while it is on its way. */
const WORDS: Record<AccountAction, readonly [name: string, busy: string]> = {
  sign_in: ["Sign in again", "Starting"],
  check: ["Check again", "Checking"],
  retry: ["Try it again now", "One moment"],
  wait: ["Wait with this", "One moment"],
};
const ORDER = ["sign_in", "check", "retry", "wait"] as const;

/** What came of it, by how the account is now and not by what was asked. */
function outcome(what: AccountAction, { state }: ClaudeAccount): string | null {
  switch (what) {
    case "check":
      return state === "out" ? "Looked again just now, and it still can't be used." : "Looked again just now, and it can be used.";
    // Only a task can tell. Until one has, the bot still calls it out.
    case "retry":
      return "The next task tries it. If it works, this goes away by itself.";
    case "wait":
    case "sign_in":
      return null;
  }
}

/** The bot gives the reason as a part of a sentence. */
const sentence = (text: string) => `${text.charAt(0).toUpperCase()}${text.slice(1)}.`;

function stateLine({ state, text, since: from, until, ends }: ClaudeAccount, now: number): string {
  switch (state) {
    case "works":
      return ends === null ? "Works." : `Works. Its login ends ${when(ends, now)}.`;
    case "limit":
      return `Works, and has reached its limit${until === null ? "." : ` until ${when(until, now)}.`} It comes back by itself.`;
    case "out":
      return [text === null ? "It can't be used." : sentence(text), from !== null && `Since ${when(from, now)}.`].filter(Boolean).join(" ");
  }
}

/** The page of Claude itself, and then a place for the code it shows. The code stays in this field and nowhere else. */
function GiveCode({ signIn, label, asking }: { signIn: SignIn; label: string; asking: Asking }) {
  const [code, setCode] = useState("");
  const left = useLeft(signIn.until);
  const wanted = code.trim();
  const busy = asking.busy === `${signIn.account}:code`;
  const send = (event: FormEvent) => {
    event.preventDefault();
    if (wanted) void asking.ask(signIn.account, "code", (login) => login.signInCode(signIn.id, wanted));
  };
  return (
    <>
      <ol className="flex list-decimal flex-col gap-1.5 ps-5 text-[0.9375rem] marker:text-muted-foreground">
        <li>
          Open the page of Claude, and sign in there with the account of <b className="font-semibold">{label}</b>.
        </li>
        <li>It shows a code. Copy all of it.</li>
        <li>Come back here and paste it.</li>
      </ol>
      {signIn.link !== null && (
        <a href={signIn.link} target="_blank" rel="noreferrer noopener" className={cn(buttonVariants({ variant: "primary" }), "self-start")}>
          <ExternalLink aria-hidden />
          Open the page
        </a>
      )}
      <form onSubmit={send} className="flex flex-col gap-3">
        <label className="flex flex-col gap-1.5 text-sm font-medium text-medium">
          Code from that page
          <input
            value={code}
            onChange={(event) => setCode(event.target.value)}
            required
            maxLength={1000}
            autoCapitalize="none"
            autoComplete="off"
            autoCorrect="off"
            spellCheck={false}
            enterKeyHint="done"
            className="min-h-12 w-full rounded-[0.8125rem] border bg-background px-4 font-mono text-base text-foreground"
          />
        </label>
        <Button type="submit" variant={wanted ? "primary" : "soft"} className="self-start" disabled={!wanted || asking.busy !== null}>
          {busy ? "Handing it in" : "Sign in with this code"}
        </Button>
      </form>
      <TimeLeft before="Stops by itself in" left={left} />
    </>
  );
}

const STEPS: Record<Exclude<SignIn["step"], "code" | "done" | "failed">, string> = {
  starting: "Getting the page to sign in on",
  checking: "Checking the code, and whether it is the right account",
  saving: "Putting the new login in its place",
};

function SigningIn({ signIn, label, asking }: { signIn: SignIn; label: string; asking: Asking | null }) {
  const { step, text, account, id } = signIn;
  if (step === "done" || step === "failed") {
    return (
      <p role="status" className="text-[0.9375rem] font-medium wrap-anywhere">
        {text}
      </p>
    );
  }
  return (
    <>
      {step === "code" ? (
        asking && <GiveCode key={id} signIn={signIn} label={label} asking={asking} />
      ) : (
        <p role="status" className="text-[0.9375rem] font-medium">
          {STEPS[step]}
        </p>
      )}
      <p className="text-sm text-muted-foreground">The login that is there now stays until the new one has proven itself.</p>
      {asking && (
        <Button
          variant="ghost"
          className="-ms-3 self-start"
          disabled={asking.busy !== null}
          onClick={() => void asking.ask(account, "stop", (login) => login.stopSignIn(id))}
        >
          {asking.busy === `${account}:stop` ? "Stopping" : "Stop signing in"}
        </Button>
      )}
    </>
  );
}

function Buttons({ account: { id, state, can }, asking, then }: { account: ClaudeAccount; asking: Asking; then: () => void }) {
  return (
    <div className="flex flex-wrap gap-2">
      {ORDER.filter((action) => can.includes(action)).map((action) => {
        const [name, busy] = WORDS[action];
        return (
          <Button
            key={action}
            variant={action === "sign_in" && state === "out" ? "primary" : "soft"}
            disabled={asking.busy !== null}
            onClick={() => void asking.ask(id, action, (login) => login.aboutAccount(id, action)).then(then)}
          >
            {asking.busy === `${id}:${action}` ? busy : name}
          </Button>
        );
      })}
    </div>
  );
}

function Account({ account, signIn, asking }: { account: ClaudeAccount; signIn: SignIn | null; asking: Asking | null }) {
  const now = useData().now();
  const box = useRef<HTMLDivElement>(null);
  const { id, label, waits_until, can } = account;
  const problem = asking?.problem?.place === id ? asking.problem.text : null;
  const said = asking?.done?.place === id ? outcome(asking.done.what, account) : null;
  const step = signIn?.step ?? null;
  const shown = useRef(step);
  const keepFocus = () => {
    if (document.activeElement === document.body) box.current?.focus({ preventScroll: true });
  };
  // What had the focus is gone with the step before.
  useEffect(() => {
    if (shown.current === step) return;
    shown.current = step;
    keepFocus();
  }, [step]);
  return (
    <li className="p-4">
      <h3 className="font-semibold wrap-anywhere">{label}</h3>
      <p className="text-[0.9375rem] text-medium wrap-anywhere">{stateLine(account, now)}</p>
      {waits_until !== null && <p className="text-sm text-muted-foreground">You wait with this until {when(waits_until, now)}.</p>}
      <div ref={box} tabIndex={-1} role="group" aria-label={`About ${label}`} className="mt-3 flex flex-col gap-3 outline-none empty:hidden">
        {signIn && <SigningIn signIn={signIn} label={label} asking={asking} />}
        <Problem>{problem}</Problem>
        {said !== null && (
          <p role="status" className="text-[0.9375rem] font-medium">
            {said}
          </p>
        )}
        {asking && can.length > 0 && !goesOn(signIn) && <Buttons account={account} asking={asking} then={keepFocus} />}
      </div>
    </li>
  );
}

function Accounts({ now: { accounts, sign_in, why_not }, take }: { now: AccountsResponse; take: (now: AccountsResponse) => void }) {
  const asking = useAsking(take);
  const elsewhere = goesOn(sign_in) && accounts.find(({ id }) => id === sign_in!.account);
  return (
    <>
      <Section title="The bot works with" count={accounts.length}>
        <Panel className="bg-card">
          <ul className="divided">
            {accounts.map((account) => (
              <Account key={account.id} account={account} signIn={sign_in?.account === account.id ? sign_in : null} asking={asking} />
            ))}
          </ul>
        </Panel>
      </Section>
      {(why_not !== null || (elsewhere && accounts.length > 1)) && (
        <p className="px-5 pt-3 text-sm text-muted-foreground">{why_not ?? "One can be signed in at a time."}</p>
      )}
    </>
  );
}

/** Whether each Claude account works, and what to do about one that does not. */
export function AccountsScreen() {
  const [loaded, take] = useAccounts();
  const back = useHasBack();
  useTitle("Claude accounts");
  useScroll(loaded.state === "ready");
  return (
    <main className="mx-auto max-w-2xl pb-10">
      <header
        className={cn("z-10 flex min-h-16 items-center gap-2 bg-background py-2.5 pe-4 tall:sticky tall:top-0", back ? "ps-1" : "ps-5")}
      >
        <BackLink />
        <h1 className="text-[1.03125rem] font-semibold tracking-[-0.02em]">Claude accounts</h1>
      </header>
      <Content loaded={loaded}>{(now) => <Accounts now={now} take={take} />}</Content>
    </main>
  );
}
