/*
 * How a picture that is open sits on the screen. All points and moves are in
 * pixels, counted from the middle of the screen, where the picture is centred
 * as long as it is not moved.
 */

export interface Point {
  x: number;
  y: number;
}
export interface Size {
  width: number;
  height: number;
}
/** `scale` 1 is the whole picture. `x` and `y`: how far its middle was moved. */
export interface View extends Point {
  scale: number;
}
/** The screen, and the picture on it at scale 1. */
export interface Frame {
  screen: Size;
  picture: Size;
}

export const WHOLE: View = { scale: 1, x: 0, y: 0 };
/** Enough to read a screenshot of a long page. */
export const MAX_SCALE = 10;
/** What a double tap goes to. */
export const CLOSER = 2.5;

/** Never past its edges, and in the middle where it is smaller than the screen. */
function hold({ scale, x, y }: View, { screen, picture }: Frame): View {
  const within = (value: number, room: number) => Math.min(room, Math.max(-room, value)) + 0;
  return {
    scale,
    x: within(x, Math.max(0, (picture.width * scale - screen.width) / 2)),
    y: within(y, Math.max(0, (picture.height * scale - screen.height) / 2)),
  };
}

export const move = (view: View, by: Point, frame: Frame): View =>
  hold({ ...view, x: view.x + by.x, y: view.y + by.y }, frame);

/** What is at `at` stays there, as far as the edges allow. */
export function zoomTo(view: View, scale: number, at: Point, frame: Frame): View {
  const next = Math.min(MAX_SCALE, Math.max(1, scale));
  const grows = next / view.scale;
  return hold({ scale: next, x: at.x - (at.x - view.x) * grows, y: at.y - (at.y - view.y) * grows }, frame);
}
