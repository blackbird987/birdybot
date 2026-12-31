import { ChevronLeft, ChevronRight, ImageOff, X, ZoomIn, ZoomOut } from "lucide-react";
import { type PointerEvent, type RefObject, use, useEffect, useEffectEvent, useRef, useState } from "react";
import { type ContentItem, isContent, unfolded, type ViewItem } from "../lib/fold";
import { captionOf, labelOf, type Shot, shotsOf, sourceOf } from "../lib/gallery";
import { type PicturePlace, pictureHref, PlaceContext, replaceAddress, threadHref } from "../lib/router";
import { CLOSER, type Frame, MAX_SCALE, move, type Point, type View, WHOLE, zoomTo } from "../lib/zoom";
import { Loading, usePicture } from "./gallery";
import { useOnTop } from "./sheet";
import { Button } from "./ui/button";

const MIDDLE: Point = { x: 0, y: 0 };
/** What the buttons and keys do. */
const STEP = 1.6;
const NUDGE = 80;
/** Two taps within this time and distance are one double tap. */
const TAP_MS = 300;
const TAP_PX = 24;
/** A finger that goes this far sideways wants the next one. */
const SWIPE_PX = 56;

const apart = (a: Point, b: Point) => Math.hypot(a.x - b.x, a.y - b.y);
const between = (a: Point, b: Point): Point => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });

interface Zoomed {
  /** The picture this is about. The next one starts whole. */
  of: string;
  view: View;
  /** It goes there by itself, instead of under a finger. */
  glide: boolean;
}

/** Moving and zooming the picture in `stage`, with fingers, a mouse or the wheel. */
function useZoom({ of, stage, picture, turn }: {
  of: string;
  stage: RefObject<HTMLElement | null>;
  picture: RefObject<HTMLElement | null>;
  /** To the next one, or the one before. */
  turn: (by: 1 | -1) => void;
}) {
  const [zoomed, setZoomed] = useState<Zoomed>({ of, view: WHOLE, glide: false });
  const viewIn = (state: Zoomed) => (state.of === of ? state.view : WHOLE);
  const view = viewIn(zoomed);
  const fingers = useRef(new Map<number, Point>());
  /** Where the first finger came down. Null once there were two, or it moved the picture. */
  const began = useRef<Point | null>(null);
  const tapped = useRef<{ at: Point; when: number } | null>(null);

  const change = (to: (view: View, frame: Frame) => View, glides: boolean) => {
    const [screen, drawn] = [stage.current, picture.current];
    if (!screen || !drawn) return;
    const frame: Frame = {
      screen: { width: screen.clientWidth, height: screen.clientHeight },
      // Without what the zoom does to it.
      picture: { width: drawn.offsetWidth, height: drawn.offsetHeight },
    };
    setZoomed((before) => ({ of, view: to(viewIn(before), frame), glide: glides }));
  };
  const pointOf = ({ clientX, clientY }: { clientX: number; clientY: number }): Point => {
    const box = stage.current?.getBoundingClientRect() ?? new DOMRect();
    return { x: clientX - box.x - box.width / 2, y: clientY - box.y - box.height / 2 };
  };

  const wheel = useEffectEvent((event: WheelEvent) => {
    // Or the browser zooms the whole page when it comes from a touchpad.
    event.preventDefault();
    const at = pointOf(event);
    // Some count in lines and not in pixels.
    const by = event.deltaY * (event.deltaMode === 0 ? 1 : 30) * (event.ctrlKey ? 4 : 1);
    change((from, frame) => zoomTo(from, from.scale * Math.exp(-by / 400), at, frame), false);
  });
  useEffect(() => {
    const on = stage.current;
    const listen = (event: WheelEvent) => wheel(event);
    on?.addEventListener("wheel", listen, { passive: false });
    return () => on?.removeEventListener("wheel", listen);
  }, [stage]);

  const lift = (event: PointerEvent, ends: boolean) => {
    if (!fingers.current.delete(event.pointerId)) return;
    const start = began.current;
    if (fingers.current.size > 0 || !start) return;
    began.current = null;
    const at = pointOf(event);
    const last = tapped.current;
    tapped.current = null;
    if (!ends) return;
    if (apart(start, at) < TAP_PX) {
      if (last && event.timeStamp - last.when < TAP_MS && apart(last.at, at) < TAP_PX) {
        change((from, frame) => (from.scale > 1 ? WHOLE : zoomTo(from, CLOSER, at, frame)), true);
      } else tapped.current = { at, when: event.timeStamp };
      return;
    }
    const sideways = at.x - start.x;
    if (view.scale > 1 || event.pointerType === "mouse" || Math.abs(sideways) < SWIPE_PX) return;
    if (Math.abs(sideways) > 2 * Math.abs(at.y - start.y)) turn(sideways < 0 ? 1 : -1);
  };
  return {
    view,
    glide: zoomed.glide && zoomed.of === of,
    zoomBy: (times: number) => change((from, frame) => zoomTo(from, from.scale * times, MIDDLE, frame), true),
    moveBy: (by: Point) => change((from, frame) => move(from, by, frame), true),
    whole: () => change(() => WHOLE, true),
    handlers: {
      onPointerDown: (event: PointerEvent<HTMLElement>) => {
        // A button in the stage keeps its own click: captured, that would go to the stage.
        if (event.button !== 0 || (event.target as Element).closest("button")) return;
        // So it still counts when the finger leaves the stage.
        event.currentTarget.setPointerCapture?.(event.pointerId);
        const at = pointOf(event);
        fingers.current.set(event.pointerId, at);
        began.current = fingers.current.size === 1 ? at : null;
      },
      onPointerMove: (event: PointerEvent<HTMLElement>) => {
        const was = fingers.current.get(event.pointerId);
        if (!was) return;
        const at = pointOf(event);
        fingers.current.set(event.pointerId, at);
        const other = [...fingers.current].find(([id]) => id !== event.pointerId)?.[1];
        if (!other) {
          change((from, frame) => (from.scale > 1 ? move(from, { x: at.x - was.x, y: at.y - was.y }, frame) : from), false);
          return;
        }
        const [from, to] = [between(was, other), between(at, other)];
        const grows = apart(at, other) / Math.max(1, apart(was, other));
        change(
          (before, frame) => zoomTo(move(before, { x: to.x - from.x, y: to.y - from.y }, frame), before.scale * grows, to, frame),
          false,
        );
      },
      onPointerUp: (event: PointerEvent) => lift(event, true),
      onPointerCancel: (event: PointerEvent) => lift(event, false),
    },
  };
}

function Open({ threadId, item, shots, shot, close }: {
  threadId: string;
  item: ContentItem | undefined;
  shots: readonly Shot[];
  shot: Shot;
  close: () => void;
}) {
  const at = use(PlaceContext);
  const stage = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const { got, again, unreadable } = usePicture(threadId, shot);
  const nr = shots.indexOf(shot);
  const turn = (by: 1 | -1) => {
    const next = shots[nr + by];
    if (next) replaceAddress(pictureHref(threadId, next, at));
  };
  const { view, glide, zoomBy, moveBy, whole, handlers } = useZoom({
    of: `${shot.event}.${shot.at}`, stage, picture: image, turn,
  });
  const caption = item ? captionOf(item) : "";
  const several = shots.length > 1;
  // Nothing else is in reach while this is open, and a button that just went off has no focus to hear them.
  const key = useEffectEvent((event: KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    const [x, y] = { ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[event.key] ?? [];
    if (x !== undefined && y !== undefined) {
      if (view.scale > 1) moveBy({ x: x * NUDGE, y: y * NUDGE });
      else if (x !== 0) turn(x < 0 ? 1 : -1);
    } else if (event.key === "+" || event.key === "=") zoomBy(STEP);
    else if (event.key === "-") zoomBy(1 / STEP);
    else if (event.key === "0") whole();
    else return;
    event.preventDefault();
  });
  useEffect(() => {
    const listen = (event: KeyboardEvent) => key(event);
    window.addEventListener("keydown", listen);
    return () => window.removeEventListener("keydown", listen);
  }, []);
  return (
    <div className="grid h-full grid-cols-1 grid-rows-[auto_minmax(0,1fr)_auto]">
      <div className="flex items-center gap-3 pt-[max(0.25rem,env(safe-area-inset-top))] ps-4 pe-1.5">
        <p className="min-w-0 flex-1 truncate text-sm text-medium">
          {several && <span className="tabular-nums">{`${nr + 1} of ${shots.length}`}</span>}
          {several && shot.name && ", "}
          {shot.name}
        </p>
        <Button variant="icon" aria-label="Close" onClick={close}>
          <X aria-hidden />
        </Button>
      </div>
      <div
        ref={stage}
        {...handlers}
        className="relative grid touch-none grid-rows-[minmax(0,1fr)] place-items-center overflow-hidden select-none"
      >
        {got.state === "loading" && <Loading />}
        {got.state === "here" && (
          <img
            ref={image}
            src={got.url}
            alt={labelOf(shots, shot)}
            draggable={false}
            onError={unreadable}
            style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}
            className={glide ? "max-h-full max-w-full transition-transform duration-200" : "max-h-full max-w-full"}
          />
        )}
        {got.state === "not there" && (
          <div role="alert" className="grid max-w-sm justify-items-center gap-4 p-6 text-center">
            <ImageOff aria-hidden className="size-8 text-muted-foreground" />
            <p>{got.why}</p>
            {!got.gone && <Button onClick={again}>Try again</Button>}
          </div>
        )}
      </div>
      <div className="px-4 pt-2 pb-[max(0.5rem,env(safe-area-inset-bottom))]">
        {caption && <p className="mx-auto line-clamp-3 max-w-2xl pb-1 text-center text-[0.9375rem] wrap-anywhere">{caption}</p>}
        <div className="flex justify-center gap-2">
          {several && (
            <Button variant="icon" aria-label="Previous picture" disabled={nr <= 0} onClick={() => turn(-1)}>
              <ChevronLeft aria-hidden />
            </Button>
          )}
          <Button variant="icon" aria-label="Zoom out" disabled={view.scale <= 1} onClick={() => zoomBy(1 / STEP)}>
            <ZoomOut aria-hidden />
          </Button>
          <Button
            variant="icon"
            aria-label="Zoom in"
            disabled={got.state !== "here" || view.scale >= MAX_SCALE}
            onClick={() => zoomBy(STEP)}
          >
            <ZoomIn aria-hidden />
          </Button>
          {several && (
            <Button variant="icon" aria-label="Next picture" disabled={nr >= shots.length - 1} onClick={() => turn(1)}>
              <ChevronRight aria-hidden />
            </Button>
          )}
        </div>
      </div>
    </div>
  );
}

/** One picture of a thread over the whole screen. Which one is in the address, like with the family sheet. */
export function Viewer({ threadId, items, place }: { threadId: string; items: readonly ViewItem[]; place: PicturePlace | null }) {
  const { dialog, close, ...asks } = useOnTop(place !== null, threadHref(threadId, use(PlaceContext)));
  // It can be of a message on an earlier page, and then there is only the picture.
  const item = unfolded(items).filter(isContent).find((e) => sourceOf(e) === place?.event);
  const shots = item ? shotsOf(item) : [];
  const shot = place && (shots.find(({ at }) => at === place.at) ?? { ...place, name: "", says: "Picture", size: null });
  return (
    <dialog ref={dialog} aria-label="Picture" {...asks} className="viewer">
      {shot && <Open threadId={threadId} item={item} shots={shots} shot={shot} close={close} />}
    </dialog>
  );
}
