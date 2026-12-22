import { useTitle } from "./components/screen";
import { buttonVariants } from "./components/ui/button";
import { homeHref, type Look, LOOKS, threadHref } from "./lib/router";

const ABOUT: Record<Look, { name: string; line: string }> = {
  conversation: { name: "Conversation first", line: "An inbox of threads. A thread reads like a chat." },
  dashboard: { name: "Dashboard first", line: "Figures and panels. A thread opens with where it stands." },
  dense: { name: "Dense list", line: "One line per thing. A thread is a log you skim." },
};

/** Where you choose a look. `main` and `odd` are the ids of two sample threads. */
export function Picker({ main, odd }: { main: string; odd: string }) {
  useTitle("Three looks");
  return (
    <main className="mx-auto max-w-lg space-y-4 px-4 py-8">
      <h1 className="text-2xl font-semibold">Three looks, one app</h1>
      <p className="text-muted-foreground">
        Everything in here is made up. Open the same home screen and the same thread in each, then pick one.
      </p>
      <ul className="space-y-3">
        {LOOKS.map((look) => (
          <li key={look} className="rounded-xl border bg-card p-4">
            <h2 className="text-lg font-semibold">{ABOUT[look].name}</h2>
            <p className="text-muted-foreground">{ABOUT[look].line}</p>
            <div className="mt-3 grid grid-cols-2 gap-2">
              <a href={homeHref(look)} className={buttonVariants({ className: "bg-muted" })}>
                Home
              </a>
              <a href={threadHref(look, main)} className={buttonVariants({ className: "bg-muted" })}>
                Thread
              </a>
            </div>
            <div className="mt-1 grid grid-cols-2 gap-2">
              <a href={homeHref(look, "empty")} className={buttonVariants({ variant: "ghost" })}>
                Empty home
              </a>
              <a href={threadHref(look, odd)} className={buttonVariants({ variant: "ghost" })}>
                Odd cases
              </a>
            </div>
          </li>
        ))}
      </ul>
    </main>
  );
}
