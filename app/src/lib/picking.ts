import { createContext, type MouseEvent, type PointerEvent, use, useEffect, useRef } from "react";

/*
 * Picking several sessions out of a list, to do one thing with all of them.
 * It starts with a hold on a row, or with the button above the list. While it
 * is on, a tap on a row picks it, and the list does not change.
 */

/** A row that can be picked. `target`: see `ToClose` in the contract, as it was on the screen. */
export interface Picked {
  id: string;
  title: string;
  target: string;
}

export interface Picking {
  /** Which list they are picked in. */
  at: string;
  picked: ReadonlyMap<string, Picked>;
}

interface Picker {
  now: Picking | null;
  start(at: string, first?: Picked): void;
  toggle(row: Picked): void;
  stop(): void;
}

export const PickContext = createContext<Picker>({ now: null, start: () => undefined, toggle: () => undefined, stop: () => undefined });

/** The list a row is in. Null where nothing can be picked. */
export const PickListContext = createContext<string | null>(null);

/** Names of lists. The inbox of all projects is one, wherever it is drawn. */
export const INBOX_LIST = "inbox";
export const listOf = (here: string | undefined): string => (here === undefined ? INBOX_LIST : `repo:${here}`);

/** As it was when picking in this list began, for as long as that goes on: nothing moves under your finger. */
export function useFrozen<T>(list: string, value: T): T {
  const picking = use(PickContext).now?.at === list;
  const seen = useRef(value);
  if (!picking) seen.current = value;
  return seen.current;
}

/** For the title of a row while picking: it is then what picks it. Null when it leads to the session. */
export const RowPickContext = createContext<{ checked: boolean; toggle(): void } | null>(null);

/** How long you hold a row to start picking, and how far a finger may drift meanwhile. */
export const HOLD_MS = 500;
const DRIFT = 10;
/** The click after a hold comes right after the finger is lifted, or not at all. */
const CLICK_MS = 80;

interface Press {
  x: number;
  y: number;
  timer: number;
  /** The menu of the browser and dragging the link are in the way of a finger, and not of a mouse. */
  finger: boolean;
}

/** What a row does with being held. Nothing without a `row`. */
export function useHold(row: Picked | undefined) {
  const picker = use(PickContext);
  const list = use(PickListContext);
  const press = useRef<Press | null>(null);
  const swallow = useRef(false);
  const stop = () => {
    if (press.current) window.clearTimeout(press.current.timer);
  };
  useEffect(() => stop, []);
  if (!row || list === null) return {};
  const held = () => {
    swallow.current = true;
    if (picker.now?.at === list) picker.toggle(row);
    else picker.start(list, row);
  };
  const noMenu = (event: { preventDefault(): void }) => {
    if (press.current?.finger) event.preventDefault();
  };
  return {
    onPointerDown: (event: PointerEvent) => {
      stop();
      swallow.current = false;
      press.current = null;
      const plain = event.isPrimary && event.button === 0 && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey;
      if (!plain || (event.target as Element).closest("button, input, dialog")) return;
      const { clientX: x, clientY: y } = event;
      press.current = { x, y, timer: window.setTimeout(held, HOLD_MS), finger: event.pointerType !== "mouse" };
    },
    onPointerMove: (event: PointerEvent) => {
      const at = press.current;
      if (at && Math.hypot(event.clientX - at.x, event.clientY - at.y) > DRIFT) stop();
    },
    onPointerUp: () => {
      stop();
      if (swallow.current) window.setTimeout(() => (swallow.current = false), CLICK_MS);
    },
    onPointerCancel: stop,
    onPointerLeave: stop,
    onClickCapture: (event: MouseEvent) => {
      if (!swallow.current) return;
      swallow.current = false;
      event.preventDefault();
      event.stopPropagation();
    },
    onContextMenu: noMenu,
    onDragStart: noMenu,
  };
}
