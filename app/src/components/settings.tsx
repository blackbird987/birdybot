import { ChevronDown, ExternalLink, SlidersHorizontal } from "lucide-react";
import { use, useEffect, useId, useRef, useState } from "react";
import type { ChosenSettings, Setting, Settings } from "../../contract";
import type { ThreadView } from "../lib/data";
import { LoginContext, useOutbox } from "../lib/login";
import { newId } from "../lib/outbox";
import { whyNotSent } from "../lib/refused";
import { nameOf, type Option, optionFor, optionsOf, type SettingName, SETTINGS } from "../lib/settings";
import { cn } from "../lib/utils";
import { Sheet, useSheet } from "./sheet";
import { Button, buttonVariants } from "./ui/button";

/** What there is to choose, and which one counts. `own` is what was chosen, null for the default. */
function Options({ label, setting, own, choose }: {
  label: string;
  setting: Setting;
  own: string | null;
  /** Null where nothing can be sent. */
  choose: ((value: string | null) => void) | null;
}) {
  const now = optionFor(setting, own);
  const all = optionsOf(setting);
  // One you chose before, that is not on the list any more.
  if (!all.some(({ value }) => value === now.value)) all.push(now);
  return (
    <div role="group" aria-label={label} className="flex flex-wrap gap-2">
      {all.map((option) => {
        const chosen = option.value === now.value;
        return (
          <Button
            key={option.value}
            aria-pressed={chosen}
            disabled={!choose}
            onClick={() => !chosen && choose?.(option.value)}
            className={cn(chosen && "bg-foreground text-background hover:bg-foreground disabled:opacity-100")}
          >
            {nameOf(option)}
          </Button>
        );
      })}
    </div>
  );
}

/** The same words as `nameOf`, with less weight on what is the same everywhere. A third of a phone is narrow. */
const Named = ({ option }: { option: Option }) =>
  option.name !== null && option.isDefault ? (
    <>
      {option.name}
      <span className="text-xs font-normal">, default</span>
    </>
  ) : (
    nameOf(option)
  );

const NOTHING_CHOSEN: ChosenSettings = {};

function StartSetting({ to, name, label, setting, own }: {
  to: string;
  name: SettingName;
  label: string;
  setting: Setting;
  own: string | null;
}) {
  const outbox = use(LoginContext)?.outbox;
  const sheet = useSheet();
  const now = optionFor(setting, own);
  return (
    <li className="min-w-0">
      <button
        type="button"
        aria-haspopup="dialog"
        onClick={sheet.open}
        className="block min-h-12 w-full rounded-[0.8125rem] px-2.5 py-1.5 text-start leading-tight hover:bg-white/5"
      >
        <span className="flex items-center gap-1 text-xs text-muted-foreground">
          {label}
          <ChevronDown aria-hidden className="size-3.5 shrink-0" />
        </span>
        <span className={cn("line-clamp-2 text-sm font-semibold wrap-anywhere", now.isDefault && "text-medium")}>
          <Named option={now} />
        </span>
      </button>
      <Sheet dialog={sheet.dialog} title={label} line="For the session you are about to start" close={sheet.close}>
        {sheet.opened > 0 && (
          <Options
            label={label}
            setting={setting}
            own={own}
            choose={
              outbox
                ? (value) => {
                    outbox.choose(to, name, value);
                    sheet.close();
                  }
                : null
            }
          />
        )}
      </Sheet>
    </li>
  );
}

/** What the session you are about to start will work with. `to`: see `Outbox`. */
export function StartSettings({ to, settings }: { to: string; settings: Settings }) {
  const chosen = useOutbox((outbox) => outbox.draftSettings(to), NOTHING_CHOSEN);
  return (
    <ul aria-label="Settings" className="grid grid-cols-3 rounded-2xl bg-card p-1">
      {SETTINGS.map(({ name, label }) => (
        <StartSetting key={name} to={to} name={name} label={label} setting={settings[name]} own={chosen[name] ?? null} />
      ))}
    </ul>
  );
}

/** A choice the page does not say yet. */
interface Asked {
  value: string | null;
  /** What the page said when the bot took it. The next thing it says counts again. */
  took: Settings | null;
}

/** What a session is set to, with what you just chose already in it. It goes back when the bot does not take it. */
function useSettings({ thread: { id }, settings, refresh }: ThreadView) {
  const login = use(LoginContext);
  const [asked, setAsked] = useState<Partial<Record<SettingName, Asked>>>({});
  const [problem, setProblem] = useState<string | null>(null);
  const shown = useRef(settings);
  useEffect(() => {
    shown.current = settings;
  }, [settings]);
  /** One after the other, so the last one you tapped is the one that stays. */
  const before = useRef<Promise<unknown>>(Promise.resolve());

  const choose = (name: SettingName, value: string | null) => {
    if (!login) return;
    const mine: Asked = { value, took: null };
    const become = (next: Asked | undefined) => setAsked((all) => (all[name] === mine ? { ...all, [name]: next } : all));
    setAsked((all) => ({ ...all, [name]: mine }));
    setProblem(null);
    before.current = before.current.then(async () => {
      try {
        await login.set(id, newId(), { [name]: value });
        become({ value, took: shown.current });
      } catch (error) {
        become(undefined);
        setProblem(whyNotSent(error));
      }
      refresh();
    });
  };
  const own = (name: SettingName): string | null => {
    const mine = asked[name];
    return mine && (mine.took === null || mine.took === settings) ? mine.value : settings[name].own;
  };
  return { own, choose: login && choose, problem };
}

/** The ways to change how a session works, and the way to it in Discord. */
export function SessionSettings({ view }: { view: ThreadView }) {
  const sheet = useSheet();
  const id = useId();
  const { own, choose, problem } = useSettings(view);
  const { settings, live, thread } = view;
  return (
    <>
      <Button
        variant="icon"
        aria-haspopup="dialog"
        aria-label="Settings of this session"
        className="rounded-full [&>svg]:size-5"
        onClick={sheet.open}
      >
        <SlidersHorizontal aria-hidden />
      </Button>
      <Sheet
        dialog={sheet.dialog}
        title="Settings"
        line={live ? "From the next message. What runs now goes on as it is." : "From the next message in this session"}
        close={sheet.close}
      >
        {sheet.opened > 0 && (
          <div className="space-y-5">
            {SETTINGS.map(({ name, label }) => (
              <section key={name} aria-labelledby={id + name} className="space-y-2">
                <h3 id={id + name} className="px-2 text-sm font-semibold text-medium">
                  {label}
                </h3>
                <Options label={label} setting={settings[name]} own={own(name)} choose={choose && ((value) => choose(name, value))} />
              </section>
            ))}
            <p role="status" className="px-2 text-[0.9375rem] text-medium empty:hidden">
              {problem && `Not changed. ${problem}`}
            </p>
            <a
              href={thread.discord_url}
              target="_blank"
              rel="noopener noreferrer"
              className={cn(buttonVariants({ variant: "ghost" }), "w-full border")}
            >
              <ExternalLink aria-hidden />
              Open in Discord
            </a>
          </div>
        )}
      </Sheet>
    </>
  );
}
