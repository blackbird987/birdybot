import { ChevronRight, LoaderCircle, PanelsTopLeft, X } from "lucide-react";
import { createContext, type ReactNode, use, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import type { PageTicket } from "../../contract";
import { useData } from "../lib/data";
import type { ContentItem } from "../lib/fold";
import { type NotThere, type Shot, whyNotThere } from "../lib/gallery";
import { addStep, dropStep, type PicturePlace } from "../lib/router";
import { useNear, usePicture } from "./gallery";
import { Button } from "./ui/button";

/*
 * A page a session made: a card in the conversation, and the page itself over the whole
 * screen under a bar of the app. What is in the page is a stranger's. So it is in a frame
 * without an origin, nothing it says is ever listened to, and it opens only at a tap:
 * that it is open is in memory and not in the address, so nothing brings it back.
 * The walls are in `bot/app_server/pages.py`, and the rules in docs/design/app-server.md.
 */

export interface MadePage {
  place: PicturePlace;
  title: string;
}

interface Pages {
  open: (page: MadePage) => void;
  shown: MadePage | null;
  /** The place under the one that is open. */
  under: Element | null;
}
/** Null where nothing can show one. */
export const MadePageContext = createContext<Pages | null>(null);

/** Where to put what belongs under the open page, when that came with one of `messages`. */
export function useUnderPage(messages: readonly ContentItem[]): Element | null {
  const pages = use(MadePageContext);
  return messages.some(({ id }) => id === pages?.shown?.place.event) ? (pages?.under ?? null) : null;
}

/** All a page may ever get. `test_page_walls.py` tries to get out of exactly this. */
const SANDBOX: Record<PageTicket["scripts"], string> = { on: "allow-scripts", browser: "", session: "" };

const STILL: Record<PageTicket["scripts"], string | null> = {
  on: null,
  browser: "This browser shows the page without its moving parts.",
  session: "A page of this session is shown without its moving parts.",
};
const PLAIN = "Pages open only over the app's secure address (https).";
const WHY = "This page could not be loaded. Is the bot within reach?";
const SLOW_MS = 12_000;

function CardPicture({ threadId, shot }: { threadId: string; shot: Shot }) {
  const room = useRef<HTMLSpanElement>(null);
  const { got, unreadable } = usePicture(threadId, shot, useNear(room));
  // The card says what it is without it too.
  if (got.state === "not there") return null;
  return (
    <span ref={room} className="block aspect-[16/10] w-full overflow-hidden bg-white/4">
      {got.state === "here" && (
        <img src={got.url} alt="" draggable={false} onError={unreadable} className="size-full object-cover object-top" />
      )}
    </span>
  );
}

/** The way to a page, in the answer it belongs to. */
export function PageCard({ threadId, title, shot, open }: { threadId: string; title: string; shot: Shot | null; open: () => void }) {
  return (
    <button
      type="button"
      aria-haspopup="dialog"
      onClick={open}
      className="block w-full max-w-md overflow-hidden rounded-[1.125rem] bg-white/6 text-start hover:bg-white/10"
    >
      {shot && <CardPicture threadId={threadId} shot={shot} />}
      <span className="flex min-h-[3.75rem] items-center gap-3 px-4 py-2.5 [&_svg]:size-5 [&_svg]:shrink-0">
        <PanelsTopLeft aria-hidden className="text-medium" />
        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 leading-snug font-semibold wrap-anywhere">{title}</span>
          <span className="block text-sm text-muted-foreground">Open the page</span>
        </span>
        <ChevronRight aria-hidden className="text-muted-foreground" />
      </span>
    </button>
  );
}

type Got = { state: "asking" } | { state: "here"; ticket: PageTicket } | ({ state: "not there" } & NotThere);

/** The frame, and what there is to say until the page is in it. */
function Framed({ threadId, page: { place, title }, again }: { threadId: string; page: MadePage; again: () => void }) {
  const data = useData();
  const [got, setGot] = useState<Got>({ state: "asking" });
  const [loaded, setLoaded] = useState(false);
  const [slow, setSlow] = useState(false);
  const { event, at } = place;
  useEffect(() => {
    let here = true;
    const late = setTimeout(() => setSlow(true), SLOW_MS);
    data.page(threadId, { event, at }).then(
      (ticket) => here && setGot({ state: "here", ticket }),
      (error: unknown) => here && setGot({ state: "not there", ...whyNotThere(error, WHY) }),
    );
    return () => {
      here = false;
      clearTimeout(late);
    };
  }, [data, threadId, event, at]);
  if (got.state === "not there") {
    return (
      <div role="alert" className="grid max-w-sm place-self-center justify-items-center gap-4 p-6 text-center">
        <p>{got.why}</p>
        {!got.gone && <Button onClick={again}>Try again</Button>}
      </div>
    );
  }
  const still = got.state === "here" && STILL[got.ticket.scripts];
  return (
    <div className="flex min-h-0 flex-col">
      {still && <p className="px-4 pb-2 text-sm text-medium">{still}</p>}
      <div className="relative min-h-0 flex-1">
        {got.state === "here" && (
          <iframe
            title={title}
            sandbox={SANDBOX[got.ticket.scripts]}
            referrerPolicy="no-referrer"
            src={got.ticket.address}
            onLoad={() => setLoaded(true)}
            className="absolute inset-0 size-full border-0"
          />
        )}
        {!loaded && (
          <div className="absolute inset-0 grid content-center justify-items-center gap-4 bg-[#050506] p-6 text-center">
            <p role="status" className="grid justify-items-center gap-4">
              <LoaderCircle aria-hidden className="size-7 text-muted-foreground motion-safe:animate-spin" />
              {slow ? "This takes longer than it should." : "Loading the page"}
            </p>
            {slow && <Button onClick={again}>Try again</Button>}
          </div>
        )}
      </div>
    </div>
  );
}

function Open({ threadId, page, close, under }: { threadId: string; page: MadePage; close: () => void; under: (place: Element | null) => void }) {
  const [tries, setTries] = useState(0);
  return (
    <div className="grid h-full grid-cols-1 grid-rows-[auto_minmax(0,1fr)_auto] pb-[env(safe-area-inset-bottom)]">
      <div className="flex items-center gap-3 pt-[max(0.25rem,env(safe-area-inset-top))] ps-4 pe-1.5 pb-1">
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[0.9375rem] leading-snug font-semibold">{page.title}</h2>
          <p className="truncate text-[0.8125rem] text-muted-foreground">Made by this session</p>
        </div>
        <Button variant="icon" aria-label="Close" onClick={close}>
          <X aria-hidden />
        </Button>
      </div>
      {window.isSecureContext ? (
        <Framed key={tries} threadId={threadId} page={page} again={() => setTries((n) => n + 1)} />
      ) : (
        // A browser does not say there that this is a frame, and the bot gives a page to nothing else.
        <p role="alert" className="max-w-sm place-self-center p-6 text-center">
          {PLAIN}
        </p>
      )}
      {/* Next to the page and never over it. Filled by the answer it came with. */}
      <div ref={under} className="max-h-[45dvh] overflow-y-auto border-t px-4 py-3 empty:hidden" />
    </div>
  );
}

/** Around a conversation: the pages in it can be opened, one at a time. */
export function MadePages({ threadId, children }: { threadId: string; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [page, setPage] = useState<MadePage | null>(null);
  const shows = page !== null;
  const [under, setUnder] = useState<Element | null>(null);
  const pages = useMemo<Pages>(
    () => ({
      open: (one) => {
        addStep();
        setPage(one);
      },
      shown: page,
      under,
    }),
    [page, under],
  );
  const close = () => {
    if (!shows) return;
    // The page first, whatever it is doing. Only then the history, which it may have filled.
    flushSync(() => setPage(null));
    dropStep();
  };
  useLayoutEffect(() => {
    if (shows) dialog.current?.showModal();
    else if (dialog.current?.open) dialog.current.close();
  }, [shows]);
  useEffect(() => {
    if (!shows) return;
    const gone = () => setPage(null);
    window.addEventListener("popstate", gone);
    window.addEventListener("hashchange", gone);
    return () => {
      window.removeEventListener("popstate", gone);
      window.removeEventListener("hashchange", gone);
    };
  }, [shows]);
  return (
    <MadePageContext value={pages}>
      {children}
      <dialog
        ref={dialog}
        aria-label={page?.title}
        onCancel={(event) => {
          event.preventDefault();
          close();
        }}
        onClose={close}
        className="viewer"
      >
        {page && <Open threadId={threadId} page={page} close={close} under={setUnder} />}
      </dialog>
    </MadePageContext>
  );
}
