import { ImageOff, LoaderCircle } from "lucide-react";
import { createContext, type CSSProperties, type RefObject, use, useEffect, useRef, useState } from "react";
import { useData } from "../lib/data";
import type { ContentItem } from "../lib/fold";
import { labelOf, type NotThere, type Shot, shotsOf, UNREADABLE, whyNotThere } from "../lib/gallery";
import { PlaceContext, type PicturePlace, pictureHref } from "../lib/router";
import { cn } from "../lib/utils";

/*
 * The pictures of a conversation. An <img> can't say who asks, so the app gets
 * them itself and shows what it got. The room for one is there from the start:
 * nothing may move under somebody who reads.
 */

/** The thread whose pictures these are. */
export const GalleryContext = createContext<string | null>(null);

type Got = { state: "loading" } | { state: "here"; url: string } | ({ state: "not there" } & NotThere);
const LOADING: Got = { state: "loading" };

/** Gets a picture once it is `wanted`, and lets go of it with what shows it. */
export function usePicture(threadId: string, { event, at }: PicturePlace, wanted = true) {
  const data = useData();
  const which = pictureHref(threadId, { event, at });
  /** `of`: so that what came for one picture is never shown for the next. */
  const [known, setKnown] = useState<{ of: string; got: Got }>({ of: which, got: LOADING });
  const [tries, setTries] = useState(0);
  useEffect(() => {
    if (!wanted) return;
    let here = true;
    let url: string | null = null;
    const setGot = (got: Got) => setKnown({ of: which, got });
    data.picture(threadId, { event, at }).then(
      (picture) => {
        if (!here) return;
        url = URL.createObjectURL(picture);
        setGot({ state: "here", url });
      },
      (error: unknown) => here && setGot({ state: "not there", ...whyNotThere(error) }),
    );
    return () => {
      here = false;
      if (url !== null) URL.revokeObjectURL(url);
    };
  }, [data, threadId, event, at, which, wanted, tries]);
  return {
    got: known.of === which ? known.got : LOADING,
    again: () => {
      setKnown({ of: which, got: LOADING });
      setTries((n) => n + 1);
    },
    unreadable: () => setKnown({ of: which, got: { state: "not there", ...UNREADABLE } }),
  };
}

/** Whether it came close to the screen, by now. */
export function useNear(of: RefObject<Element | null>): boolean {
  const [near, setNear] = useState(typeof IntersectionObserver === "undefined");
  useEffect(() => {
    if (near || !of.current) return;
    const watch = new IntersectionObserver((seen) => seen.some((e) => e.isIntersecting) && setNear(true), {
      rootMargin: "800px 0px",
    });
    watch.observe(of.current);
    return () => watch.disconnect();
  }, [near, of]);
  return near;
}

/** In rem. The rest of a longer one is for when it is open. */
const TALLEST = 24;
/** Width over height. What is narrower or wider than this shows a part. */
const NARROWEST = 0.5;
const WIDEST = 3;

/** The room for one picture that stands alone. */
function roomFor({ size }: Shot): CSSProperties {
  if (!size) return { aspectRatio: "4 / 3", width: "20rem" };
  const shape = Math.min(WIDEST, Math.max(NARROWEST, size.width / size.height));
  // Not larger than it is, but never too small to tap.
  return { aspectRatio: shape, width: `max(6rem, min(${size.width}px, ${TALLEST * shape}rem))` };
}

function Tile({ threadId, shot, label, alone }: { threadId: string; shot: Shot; label: string; alone: boolean }) {
  const link = useRef<HTMLAnchorElement>(null);
  const { got, again, unreadable } = usePicture(threadId, shot, useNear(link));
  const lost = got.state === "not there" ? got : null;
  return (
    <a
      ref={link}
      href={pictureHref(threadId, shot, use(PlaceContext))}
      aria-label={lost ? `${label}. ${lost.why}` : label}
      onClick={() => lost && !lost.gone && again()}
      style={alone ? roomFor(shot) : undefined}
      className={cn(
        "grid max-w-full grid-rows-[minmax(0,1fr)] place-items-center overflow-hidden rounded-xl bg-white/6 text-center text-sm text-medium",
        !alone && "aspect-square",
      )}
    >
      {got.state === "here" && (
        <img
          src={got.url}
          alt=""
          draggable={false}
          onError={unreadable}
          className={cn("size-full", shot.size || !alone ? "object-cover object-top" : "object-contain")}
        />
      )}
      {lost && (
        <span className="grid max-w-full justify-items-center gap-1.5 p-2">
          <ImageOff aria-hidden className="size-5" />
          <span className="max-w-full wrap-anywhere">{alone ? lost.why : lost.gone ? "No picture" : "Not loaded"}</span>
        </span>
      )}
    </a>
  );
}

/** The pictures of a message, each a way to open it. Nothing where there are none. */
export function Gallery({ item }: { item: ContentItem }) {
  const threadId = use(GalleryContext);
  const shots = shotsOf(item);
  if (threadId === null || shots.length === 0) return null;
  const tiles = shots.map((shot) => (
    <Tile key={shot.at} threadId={threadId} shot={shot} label={labelOf(shots, shot)} alone={shots.length === 1} />
  ));
  if (shots.length === 1) return tiles;
  return (
    <div
      className={cn("grid w-[26rem] max-w-full gap-1.5", shots.length === 2 || shots.length === 4 ? "grid-cols-2" : "grid-cols-3")}
    >
      {tiles}
    </div>
  );
}

export const Loading = () => (
  <p role="status">
    <LoaderCircle aria-hidden className="size-7 text-muted-foreground motion-safe:animate-spin" />
    <span className="sr-only">Loading the picture</span>
  </p>
);
