import { Download, ExternalLink, Monitor, Smartphone } from "lucide-react";
import { type ReactNode, use, useEffect, useRef, useState } from "react";
import type { AndroidApp, CodeResponse, DevicesResponse, KnownDevice, Pings } from "../../contract";
import { CopyButton } from "../components/copy-button";
import { BackLink, useHasBack } from "../components/links";
import { Content, useScroll, useTitle } from "../components/page";
import { Panel, Section } from "../components/panel";
import { Sheet, useSheet } from "../components/sheet";
import { Button, buttonVariants } from "../components/ui/button";
import { askAgain, useData, useDevices } from "../lib/data";
import { bytes, clock, MINUTE, since } from "../lib/format";
import { hasOwnWindow, install, useInstall } from "../lib/install";
import { type Login, LoginContext } from "../lib/login";
import { NoteContext } from "../lib/note";
import { LATE, type Notifications, useNotifications } from "../lib/notifications";
import { Refused, Unsendable } from "../lib/refused";
import { isNewer, openInApp, type Shell, shellOf } from "../lib/shell";
import { cn } from "../lib/utils";

/** Where the bot gives the Android app away. */
const APK = "shells/own-app.apk";
const MAKE_APK = "python scripts/shell_build.py android";
const INSTALL_HERE = "python scripts/shell_build.py desktop --install";

const Mono = ({ children }: { children: string }) => <code className="font-mono text-[0.9em] text-foreground">{children}</code>;

/** What the bot says is also meant for Discord, with `code` between backticks. */
const Said = ({ text }: { text: string }) => text.split("`").map((part, i) => (i % 2 ? <Mono key={i}>{part}</Mono> : part));

function whyNot(error: unknown): string {
  if (error instanceof Unsendable) return error.message;
  return (error instanceof Refused && error.said) || "The bot could not be reached. Is Tailscale on?";
}

const Problem = ({ children }: { children: string | null }) =>
  children && (
    <p role="alert" className="text-[0.9375rem] font-medium wrap-anywhere">
      <Said text={children} />
    </p>
  );

/** The code that is shown, there is only one: the bot drops the last one for it. */
interface Codes {
  /** Which part of the page asked for it. */
  place: string | null;
  busy: boolean;
  problem: string | null;
  offer: CodeResponse | null;
  /** What the device is called that came in with it. */
  joined: string | null;
  make(place: string): void;
}

type CodesState = Omit<Codes, "make"> & {
  /** The devices that were there before the code was. */
  before: readonly string[];
};

function useCodes(devices: readonly KnownDevice[]): Codes {
  const login = use(LoginContext);
  const [state, setState] = useState<CodesState>({
    place: null, busy: false, problem: null, offer: null, joined: null, before: [],
  });
  const { before, ...now } = state;
  // Kept, and the code is gone with it: that device can be forgotten while this is still open.
  const came = now.offer && devices.find(({ id }) => !before.includes(id));
  if (came) setState({ ...state, offer: null, joined: came.name });

  const make = async (place: string) => {
    if (!login || now.busy) return;
    const asked: CodesState = {
      place, busy: true, problem: null, offer: null, joined: null, before: devices.map(({ id }) => id),
    };
    setState(asked);
    try {
      const offer = await login.addDevice();
      setState({ ...asked, busy: false, offer });
    } catch (error) {
      setState({ ...asked, busy: false, problem: whyNot(error) });
    }
  };
  return { ...now, make: (place) => void make(place) };
}

/** The seconds that are left until then, counting down. */
function useLeft(until: number): number {
  const { now } = useData();
  const read = () => Math.max(0, Math.ceil(until - now()));
  const [left, setLeft] = useState(read);
  const over = left === 0;
  useEffect(() => {
    if (over) return;
    const timer = window.setInterval(() => setLeft(Math.max(0, Math.ceil(until - now()))), 1000);
    return () => window.clearInterval(timer);
  }, [until, now, over]);
  return left;
}

/** As long as the code works what to do with it, and after that a way to get another. */
function WhileItWorks({ offer, again, children }: { offer: CodeResponse; again: ReactNode; children: ReactNode }) {
  const left = useLeft(offer.until);
  const box = useRef<HTMLDivElement>(null);
  // The button that asked for it is gone.
  useEffect(() => box.current?.focus({ preventScroll: true }), []);
  return (
    <div ref={box} tabIndex={-1} role="group" aria-label="Code for another device" className="flex flex-col gap-3 outline-none">
      {left > 0 ? (
        <>
          {children}
          <p role="timer" className="text-sm text-muted-foreground tabular-nums">
            Works once, for another {Math.floor(left / MINUTE)}:{String(left % MINUTE).padStart(2, "0")}
          </p>
        </>
      ) : (
        <>
          <p role="status" className="text-[0.9375rem] text-medium">
            This code no longer works.
          </p>
          {again}
        </>
      )}
    </div>
  );
}

/** One part of the page that makes a code: the button, and then what `children` does with it. */
function WithCode({ place, codes, label, variant = "primary", children }: {
  place: string;
  codes: Codes;
  label: string;
  variant?: "primary" | "soft";
  children: (offer: CodeResponse) => ReactNode;
}) {
  const login = use(LoginContext);
  const mine = codes.place === place;
  if (!login) return null;
  const button = (
    <Button variant={variant} className="self-start" disabled={codes.busy} onClick={() => codes.make(place)}>
      {mine && codes.busy ? "Making a code" : label}
    </Button>
  );
  if (!mine) return button;
  if (codes.joined !== null) {
    return (
      <>
        <p role="status" className="text-[0.9375rem] font-medium wrap-anywhere">
          {codes.joined} is connected.
        </p>
        {button}
      </>
    );
  }
  if (codes.offer) {
    return (
      <WhileItWorks key={codes.offer.code} offer={codes.offer} again={button}>
        {children(codes.offer)}
      </WhileItWorks>
    );
  }
  return (
    <>
      <Problem>{codes.problem}</Problem>
      {button}
    </>
  );
}

function AddDevice({ codes }: { codes: Codes }) {
  return (
    <Section title="Add a device" side={null}>
      <Panel className="flex flex-col gap-3 bg-card p-4">
        <p className="text-[0.9375rem] text-medium">
          It can then do everything this one can. You will see it in the list above.
        </p>
        <WithCode place="other" codes={codes} label="Make a code">
          {({ code, link, note }) => (
            <>
              <p className="font-mono text-[2rem] leading-tight font-semibold tracking-[0.1em]">
                <span>{code.slice(0, 4)}</span>
                <span className="ms-2">{code.slice(4)}</span>
              </p>
              <p className="text-[0.9375rem] text-medium">
                Open the link on the other device, or type the code there. In an installed app you can paste the link.
              </p>
              <div className="flex flex-wrap gap-2">
                <CopyButton text={code} label="Copy code" />
                <CopyButton text={link} label="Copy link" />
              </div>
              {note !== null && (
                <p className="text-sm text-muted-foreground wrap-anywhere">
                  <Said text={note} />
                </p>
              )}
            </>
          )}
        </WithCode>
      </Panel>
    </Section>
  );
}

/** What became of the last test. An arrival is sure, whatever the push service said about it. */
function resultOf({ test, arrival }: Notifications): string | null {
  if (arrival) {
    const at = `Arrived at ${clock(arrival.at)}`;
    return arrival.shown ? `${at}. If you saw nothing, your phone hid it.` : `${at}, but this browser could not show it.`;
  }
  switch (test?.outcome) {
    case undefined:
      return null;
    case "taken":
      return `The push service took it at ${clock(test!.at)}. ${
        Date.now() / 1000 - test!.at < LATE ? "It did not arrive here yet." : "Nothing arrived here, so your phone may be holding it back."
      }`;
    case "gone":
      return `Not sent. The push service no longer knows this device (${test!.status}). Turn notifications on again.`;
    case "refused":
      return test!.status === 404 || test!.status === 410
        ? `Not sent. The push service does not know this device yet (${test!.status}). That can happen right after turning notifications on, so try again in a moment.`
        : `Not sent. The push service refused it (${test!.status}).`;
    case "unreachable":
      return "Not sent. The bot could not reach the push service.";
  }
}

const isApple = () => /iPhone|iPad/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);

const ABOUT: Record<Pings, string> = {
  all: "You get one for everything new in your Inbox.",
  asks: "You get one when something in your Inbox needs an answer or a decision from you. Not when a session has only finished its turn.",
};

function notificationsLine({ standing, pings }: Notifications): string {
  switch (standing) {
    case "plain":
      return "They only work at an address with https, and this page was opened without. Open it there and come back here.";
    case "unable":
      return isApple()
        ? "Here they only work in the installed app. Tap Share, then \"Add to Home Screen\", and open the app from there."
        : "This browser can't show them.";
    case "blocked":
      return hasOwnWindow()
        ? "They are not allowed on this device. Allow them in its settings, under Apps, Own app, Notifications. Then come back here."
        : "They are not allowed for this page. Allow them in this browser's settings for the page. Then come back here.";
    case "on":
      return ABOUT[pings];
    case "looking":
    case "off":
      return "Get one when something new comes into your Inbox, with its title and first line. Those can be read on a locked screen too, unless your phone hides them.";
  }
}

const CHOICES: readonly [value: Pings | "off", name: string][] = [
  ["all", "Everything in the Inbox"],
  ["asks", "Only what asks something"],
  ["off", "Off"],
];

/** A ping comes in without Tailscale, the page behind it does not. */
const KEEP_ON =
  "Without it a notification still comes in, but nothing behind it opens. If your phone has \"Always-on VPN\", that keeps it connected: in the settings of the phone under VPN, the gear next to Tailscale. Leave \"Block connections without VPN\" off, or the phone has no internet whenever Tailscale is off.";

/** For this device only. Each other one does it for itself. */
function NotificationsHere({ login, here }: { login: Login; here: KnownDevice }) {
  const state = useNotifications(login, here);
  const box = useRef<HTMLDivElement>(null);
  const { standing, busy, problem, test } = state;
  const result = standing === "on" || (standing === "off" && test?.outcome === "gone") ? resultOf(state) : null;
  /** For a change after which the button is gone, or is another one. */
  const change = async (work: () => Promise<void>) => {
    await work();
    box.current?.focus({ preventScroll: true });
  };
  return (
    <Section title="Notifications" side={null}>
      <Panel className="bg-card">
        <ul className="divided">
          <Part title="On this device" line={notificationsLine(state)}>
            {standing !== "plain" && standing !== "unable" && (
              <div ref={box} tabIndex={-1} role="group" aria-label="Notifications on this device" className="flex flex-col gap-3 outline-none empty:hidden">
                {problem !== null && <Problem>{whyNot(problem)}</Problem>}
                {result !== null && (
                  <p role="status" className="text-[0.9375rem] font-medium wrap-anywhere">
                    {result}
                  </p>
                )}
                {standing === "off" && (
                  <Button variant="primary" className="self-start" disabled={!state.ready || busy !== null} onClick={() => void change(state.turnOn)}>
                    {busy === "on" ? "Turning on" : "Turn on notifications"}
                  </Button>
                )}
                {busy === "on" && (
                  <p role="status" className="late text-sm text-muted-foreground">
                    The first time this can take half a minute.
                  </p>
                )}
                {standing === "on" && (
                  <div role="group" aria-label="What they are about" className="flex flex-wrap gap-2">
                    {CHOICES.map(([value, name]) => {
                      const chosen = value === state.pings;
                      return (
                        <Button
                          key={value}
                          aria-pressed={chosen}
                          // Not while a choice is on its way: that would take the focus from it.
                          disabled={busy !== null && busy !== "pings"}
                          onClick={() => {
                            if (value === "off") void change(state.turnOff);
                            else if (!chosen) void state.choose(value);
                          }}
                          className={cn(chosen && "bg-foreground text-background hover:bg-foreground disabled:opacity-100")}
                        >
                          {name}
                        </Button>
                      );
                    })}
                  </div>
                )}
                {standing === "on" && (
                  <Button className="self-start" disabled={busy !== null} onClick={() => void state.sendTest()}>
                    {busy === "test" ? "Sending" : "Send a test"}
                  </Button>
                )}
              </div>
            )}
          </Part>
          {/Android/.test(navigator.userAgent) && <Part title="Keep Tailscale on" line={KEEP_ON} />}
        </ul>
      </Panel>
    </Section>
  );
}

/** A command for the computer the bot runs on. */
const Command = ({ children }: { children: string }) => (
  <div className="flex items-center overflow-hidden rounded-[0.8125rem] bg-sunken">
    <code className="min-w-0 flex-1 px-3.5 py-2.5 font-mono text-[0.8125rem] text-code wrap-anywhere">{children}</code>
    <CopyButton text={children} />
  </div>
);

const Part = ({ title, line, children }: { title: string; line: ReactNode; children?: ReactNode }) => (
  <li className="flex flex-col gap-3 p-4">
    <div>
      <h3 className="font-semibold">{title}</h3>
      <p className="text-[0.9375rem] text-medium">{line}</p>
    </div>
    {children}
  </li>
);

const DownloadLink = ({ variant, children }: { variant: "primary" | "soft"; children: string }) => (
  <a href={APK} className={cn(buttonVariants({ variant }), "self-start")}>
    <Download aria-hidden />
    {children}
  </a>
);

/** In the Android app: whether the bot has a newer one. */
const OwnVersion = ({ shell, android }: { shell: Shell; android: AndroidApp | null }) => {
  const newer = shell.on === "android" && android && isNewer(android.version, shell.version) ? android : null;
  if (!newer) return <Part title="This app" line={`Version ${shell.version}.`} />;
  return (
    <Part title="This app" line={`Version ${shell.version}. The bot has ${newer.version}, and this device stays connected.`}>
      <DownloadLink variant="primary">Update the app</DownloadLink>
    </Part>
  );
};

/** Neither way to install works without it: not Chrome's, and the Android app takes no other address. */
const secure = () => window.location.protocol === "https:";

/** Among the apps, or only on the home screen when Google could not make an app of it. */
const WHERE = "Look for Own app among your apps or on your home screen";

/**
 * In a browser on an Android phone: Chrome installs this page as an app. That
 * goes through Google Play, so a phone that refuses the download may allow it.
 */
function InstallPage() {
  const state = useInstall();
  const box = useRef<HTMLDivElement>(null);
  // An offer from Chrome says that it works.
  if (state === "none" && !secure()) {
    return (
      <Part
        title="Install the app"
        line="That only works at an address with https, and this page was opened without. Open it there and come back here."
      />
    );
  }
  const ask = async () => {
    await install();
    // The button is gone.
    box.current?.focus({ preventScroll: true });
  };
  return (
    <Part
      title="Install the app"
      line="It gets a window of its own and a place among your apps. What is connected in Chrome stays connected in the app, no code needed."
    >
      <div ref={box} tabIndex={-1} role="group" aria-label="Install the app" className="flex flex-col gap-3 outline-none">
        {state === "offered" || state === "asking" ? (
          <Button variant="primary" className="self-start" disabled={state === "asking"} onClick={() => void ask()}>
            <Smartphone aria-hidden />
            Install the app
          </Button>
        ) : state === "none" ? (
          <>
            <ol className="flex list-decimal flex-col gap-1.5 ps-5 text-[0.9375rem] marker:text-muted-foreground">
              <li>Open this page in Chrome itself, if it was opened from another app.</li>
              <li>Tap the menu with the three dots.</li>
              <li>Tap "Install and create shortcut". An older Chrome calls it "Add to Home screen".</li>
              <li>Tap "Install".</li>
            </ol>
            <p className="text-sm text-muted-foreground">Is it on this phone already? {WHERE}.</p>
          </>
        ) : (
          <p role="status" className="text-[0.9375rem] font-medium">
            {state === "installed"
              ? `It is installed. ${WHERE}.`
              : `Your phone is installing it. ${WHERE} in a moment. If it isn't there, reload this page and try again.`}
          </p>
        )}
      </div>
    </Part>
  );
}

/** The other way on an Android phone: get the app as a file, and then let it in. */
function GetAndroid({ android, codes }: { android: AndroidApp; codes: Codes }) {
  return (
    <>
      <Part
        title="Or download it"
        line={`Version ${android.version}, ${bytes(android.bytes)}. Your phone asks once if this browser may install apps. A phone with rules from work or school can refuse apps from outside the Play Store.`}
      >
        <DownloadLink variant="soft">Download the app</DownloadLink>
      </Part>
      <Part
        title="Connect the downloaded app"
        line={
          secure()
            ? "Once it is installed. It gets this address and a code of its own."
            : "The app only takes an address with https, and this page was opened without. Open it there and come back here."
        }
      >
        {secure() && (
          <WithCode place="app" codes={codes} label="Connect the app" variant="soft">
            {({ code }) => (
              <a
                href={openInApp(window.location.origin, code, window.location.href)}
                className={cn(buttonVariants({ variant: "primary" }), "self-start")}
              >
                <ExternalLink aria-hidden />
                Open the app
              </a>
            )}
          </WithCode>
        )}
      </Part>
    </>
  );
}

function Apps({ android, codes }: { android: AndroidApp | null; codes: Codes }) {
  const agent = navigator.userAgent;
  const shell = shellOf(agent);
  const onAndroid = /Android/.test(agent);
  const installed = !shell && hasOwnWindow();
  return (
    <Section title="Apps" side={null}>
      <Panel className="bg-card">
        <ul className="divided">
          {shell && <OwnVersion shell={shell} android={android} />}
          {installed && (
            <Part title="This app" line="Installed from the browser. New screens come from the bot, so there is nothing to download." />
          )}
          {onAndroid && !shell && !installed && (
            <>
              <InstallPage />
              {android && <GetAndroid android={android} codes={codes} />}
            </>
          )}
          {!onAndroid && <Part title="Android" line="Open this page in Chrome on your phone, and install the app from there." />}
          {!android && (shell || !onAndroid) && (
            <Part
              title="Android, as a download"
              line="For a phone where Chrome can't install it. It was not built yet, do that in the bot's folder on its computer:"
            >
              <Command>{MAKE_APK}</Command>
            </Part>
          )}
          {!onAndroid && !shell && (
            <Part title="Linux" line="On the computer the bot runs on, in its folder:">
              <Command>{INSTALL_HERE}</Command>
            </Part>
          )}
        </ul>
      </Panel>
    </Section>
  );
}

function Device({ device, onForget }: { device: KnownDevice; onForget: (() => void) | null }) {
  const now = useData().now();
  const { name, created_at, last_seen_at, added_by } = device;
  const Icon = /iPhone|iPad|Android/.test(name) ? Smartphone : Monitor;
  return (
    <li className="flex items-center gap-3 py-3 ps-4 pe-2">
      <Icon aria-hidden className="size-5 shrink-0 self-start text-muted-foreground" />
      <div className="min-w-0 flex-1">
        <p className="font-semibold wrap-anywhere">{name}</p>
        <p className="text-sm text-medium">{device.this ? "This device" : `Seen ${since(last_seen_at, now)}`}</p>
        <p className="text-sm text-muted-foreground wrap-anywhere">
          Added {since(created_at, now)} {added_by === null ? "with a code from the bot" : `from ${added_by}`}
        </p>
      </div>
      {onForget && (
        <Button variant="ghost" aria-label={`Forget ${name}`} aria-haspopup="dialog" onClick={onForget}>
          Forget
        </Button>
      )}
    </li>
  );
}

/** Asks first, and says what goes with it. */
function Forget({ device, devices, close }: { device: KnownDevice; devices: readonly KnownDevice[]; close: () => void }) {
  const login = use(LoginContext);
  const note = use(NoteContext);
  const cancel = useRef<HTMLButtonElement>(null);
  const [state, setState] = useState<{ busy: boolean; problem: string | null }>({ busy: false, problem: null });
  // Not on another one: Enter must not go through on its own.
  useEffect(() => cancel.current?.focus(), []);
  const added = devices.filter(({ id }) => device.added.includes(id));
  const forget = async (withAdded: boolean) => {
    if (!login || state.busy) return;
    setState({ busy: true, problem: null });
    try {
      const gone = await login.forget(device, withAdded);
      close();
      note({ text: gone > 1 ? `${gone} devices are forgotten` : `${device.name} is forgotten` });
      askAgain();
    } catch (error) {
      setState({ busy: false, problem: whyNot(error) });
      // It may be gone all the same, or somebody else did it.
      askAgain();
    }
  };
  return (
    <div className="flex flex-col gap-4 px-2 pt-1">
      {added.length > 0 && (
        <p className="text-[0.9375rem] text-medium wrap-anywhere">
          It added {added.map((one) => (one.this ? `${one.name} (this device)` : one.name)).join(" and ")}. If you don't
          have it any more, forget {added.length === 1 ? "that one" : "those"} too.
        </p>
      )}
      <Problem>{state.problem}</Problem>
      <div className="flex flex-col gap-2">
        {added.length > 0 && (
          <Button variant="primary" disabled={state.busy} onClick={() => void forget(true)}>
            Forget it and the {added.length === 1 ? "one" : added.length} it added
          </Button>
        )}
        <Button variant={added.length > 0 ? "soft" : "primary"} disabled={state.busy} onClick={() => void forget(false)}>
          {added.length > 0 ? "Only this one" : "Forget it"}
        </Button>
        <Button ref={cancel} variant="ghost" onClick={close}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function Devices({ devices, android }: DevicesResponse) {
  // With sample data there is nothing to change.
  const login = use(LoginContext);
  const mayChange = login !== null;
  const codes = useCodes(devices);
  const sheet = useSheet();
  const [asked, setAsked] = useState<KnownDevice | null>(null);
  const here = devices.find((device) => device.this);
  const sorted = [...devices].sort((a, b) => Number(b.this) - Number(a.this) || b.last_seen_at - a.last_seen_at);
  return (
    <>
      <Section title="Connected" count={devices.length}>
        <Panel className="bg-card">
          <ul className="divided">
            {sorted.map((device) => (
              <Device
                key={device.id}
                device={device}
                onForget={
                  mayChange
                    ? () => {
                        setAsked(device);
                        sheet.open();
                      }
                    : null
                }
              />
            ))}
          </ul>
        </Panel>
      </Section>
      {login && here && !shellOf(navigator.userAgent) && <NotificationsHere login={login} here={here} />}
      {mayChange && <AddDevice codes={codes} />}
      <Apps android={android} codes={codes} />
      <Sheet
        dialog={sheet.dialog}
        title={`Forget ${asked?.name ?? "it"}?`}
        line={asked?.this ? "You are logged out here right away." : "It can no longer read or send anything."}
        close={sheet.close}
      >
        {asked && <Forget key={sheet.opened} device={asked} devices={devices} close={sheet.close} />}
      </Sheet>
    </>
  );
}

/** Who is let in, a way to let one more in, and the apps to do that with. */
export function DevicesScreen() {
  const loaded = useDevices();
  const back = useHasBack();
  useTitle("Devices and apps");
  useScroll(loaded.state === "ready");
  return (
    <main className="mx-auto max-w-2xl pb-10">
      <header
        className={cn("z-10 flex min-h-16 items-center gap-2 bg-background py-2.5 pe-4 tall:sticky tall:top-0", back ? "ps-1" : "ps-5")}
      >
        <BackLink />
        <h1 className="text-[1.03125rem] font-semibold tracking-[-0.02em]">Devices and apps</h1>
      </header>
      <Content loaded={loaded}>{(answer) => <Devices {...answer} />}</Content>
    </main>
  );
}
