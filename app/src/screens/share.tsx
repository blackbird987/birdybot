import { type ReactNode, use, useEffect, useRef, useState } from "react";
import { BackLink, useHasBack } from "../components/links";
import { Loading, useScroll, useTitle } from "../components/page";
import { Empty, Panel, Section } from "../components/panel";
import { Button } from "../components/ui/button";
import { useData } from "../lib/data";
import { when } from "../lib/format";
import { LoginContext } from "../lib/login";
import { cn } from "../lib/utils";
import { dropShared, lastShared, type Shared, sharedPicture } from "../lib/worker";

type Looked = { state: "looking" } | { state: "none" } | { state: "here"; shared: Shared; pictures: readonly (string | null)[] };

/** The last thing that was shared, and again whenever the page comes to the front: something else can be there by then. */
function useShared(mayLook: boolean): { looked: Looked; drop: () => Promise<void> } {
  const [looked, setLooked] = useState<Looked>({ state: "looking" });
  const urls = useRef<string[]>([]);
  const shows = useRef<string | null>(null);
  useEffect(() => {
    if (!mayLook) return setLooked({ state: "none" });
    let over = false;
    const look = async () => {
      if (document.hidden) return;
      const shared = await lastShared().catch(() => null);
      if (over || (shared && shared.id === shows.current)) return;
      const blobs = await Promise.all(Array.from({ length: shared?.pictures ?? 0 }, (_, at) => sharedPicture(shared!.id, at)));
      if (over) return;
      for (const url of urls.current) URL.revokeObjectURL(url);
      const pictures = blobs.map((blob) => blob && URL.createObjectURL(blob));
      urls.current = pictures.filter((url) => url !== null);
      shows.current = shared?.id ?? null;
      setLooked(shared ? { state: "here", shared, pictures } : { state: "none" });
    };
    const lookAgain = () => void look();
    lookAgain();
    document.addEventListener("visibilitychange", lookAgain);
    window.addEventListener("focus", lookAgain);
    return () => {
      over = true;
      document.removeEventListener("visibilitychange", lookAgain);
      window.removeEventListener("focus", lookAgain);
      for (const url of urls.current) URL.revokeObjectURL(url);
      urls.current = [];
      shows.current = null;
    };
  }, [mayLook]);
  const drop = async () => {
    await dropShared();
    shows.current = null;
    setLooked({ state: "none" });
  };
  return { looked, drop };
}

/** Android mostly puts a link in the text, and leaves its own place empty. */
function linkIn({ url, text }: Shared): string | null {
  return url || (/https?:\/\/\S+/i.exec(text)?.[0] ?? null);
}

const Row = ({ name, children }: { name: string; children: ReactNode }) => (
  <div className="p-4">
    <dt className="text-sm text-muted-foreground">{name}</dt>
    <dd className="whitespace-pre-wrap wrap-anywhere">{children}</dd>
  </div>
);

function Picture({ url, nr }: { url: string | null; nr: number }) {
  const [broken, setBroken] = useState(url === null);
  return (
    <span className="grid aspect-square place-items-center overflow-hidden rounded-xl bg-white/6 text-center text-sm text-medium">
      {broken ? "Can't be shown" : <img src={url!} alt={`Picture ${nr}`} onError={() => setBroken(true)} className="size-full object-contain" />}
    </span>
  );
}

/** Any website can have sent this, so all of it is plain text, and a link in it is nothing to tap. */
function What({ shared, pictures }: { shared: Shared; pictures: readonly (string | null)[] }) {
  const link = linkIn(shared);
  const missing = [
    shared.cut && "The text was too long, so the end of it is not here.",
    shared.left_out > 0 &&
      `${shared.left_out === 1 ? "One file is" : `${shared.left_out} files are`} not here: too many, too large or not a picture.`,
  ].filter((line) => line !== false);
  const nothing = !shared.title && !shared.text && link === null && pictures.length === 0;
  return (
    <Panel className="bg-card">
      <dl className="divided">
        {shared.title && <Row name="Title">{shared.title}</Row>}
        {shared.text && <Row name="Text">{shared.text}</Row>}
        {link !== null && <Row name="Link">{link}</Row>}
        {pictures.length > 0 && (
          <Row name={pictures.length === 1 ? "Picture" : "Pictures"}>
            <span className="mt-1.5 grid grid-cols-2 gap-1.5">
              {pictures.map((url, at) => (
                <Picture key={at} url={url} nr={at + 1} />
              ))}
            </span>
          </Row>
        )}
      </dl>
      {nothing && <p className="p-4 text-medium">It came without a text, a link or a picture.</p>}
      {missing.map((line) => (
        <p key={line} className="px-4 pb-4 text-sm text-medium">
          {line}
        </p>
      ))}
    </Panel>
  );
}

/** What another app shared with this one. Only a test for now: it is shown back and goes nowhere. */
export function ShareScreen({ again }: { again: boolean }) {
  const now = useData().now();
  // With sample data nothing of this device is shown.
  const { looked, drop } = useShared(use(LoginContext) !== null && !again);
  const back = useHasBack();
  const box = useRef<HTMLDivElement>(null);
  useTitle("Shared");
  useScroll(again || looked.state !== "looking");
  const remove = async () => {
    await drop().catch(() => {});
    // The button is gone.
    box.current?.focus({ preventScroll: true });
  };
  return (
    <main className="mx-auto max-w-2xl pb-10">
      <header
        className={cn("z-10 flex min-h-16 items-center gap-2 bg-background py-2.5 pe-4 tall:sticky tall:top-0", back ? "ps-1" : "ps-5")}
      >
        <BackLink />
        <h1 className="text-[1.03125rem] font-semibold tracking-[-0.02em]">Shared</h1>
      </header>
      <div ref={box} tabIndex={-1} role="group" aria-label="What was shared" className="outline-none">
        {again ? (
          <p role="status" className="px-5 py-6 font-semibold">
            The app was not ready for it, so nothing was kept. Share it once more.
          </p>
        ) : looked.state === "looking" ? (
          <Loading />
        ) : looked.state === "none" ? (
          <div className="px-3 pt-4">
            <Empty>Nothing is here. Share a link or a picture from another app, and pick this one.</Empty>
          </div>
        ) : (
          <Section title="From another app" side={<span className="text-muted-foreground">{when(looked.shared.at, now)}</span>}>
            <What key={looked.shared.id} shared={looked.shared} pictures={looked.pictures} />
            <p role="status" className="px-2 py-1 text-[0.9375rem] text-medium">
              This is only a test. Nothing was sent, it is only on this device.
            </p>
            <Button className="mx-2" onClick={() => void remove()}>
              Remove
            </Button>
          </Section>
        )}
      </div>
    </main>
  );
}
