import { describe, expect, it } from "vitest";
import { type Frame, MAX_SCALE, move, type Point, type View, WHOLE, zoomTo } from "./zoom";

/** A photo on its side, on a phone held upright. */
const frame: Frame = { screen: { width: 400, height: 800 }, picture: { width: 400, height: 300 } };
/** Which spot of the picture, in its own pixels from its middle, is at `at`. */
const under = ({ scale, x, y }: View, at: Point): Point => ({ x: (at.x - x) / scale, y: (at.y - y) / scale });

describe("a picture that is open", () => {
  it("can't be moved while all of it is on the screen", () => {
    expect(move(WHOLE, { x: 90, y: -40 }, frame)).toEqual(WHOLE);
  });
  it("keeps what is between the fingers where it is", () => {
    const at = { x: 60, y: 20 };
    const closer = zoomTo(WHOLE, 4, at, frame);
    expect(closer.scale).toBe(4);
    expect(under(closer, at)).toEqual(under(WHOLE, at));
    const back = zoomTo(closer, 3.5, at, frame);
    expect(under(back, at).x).toBeCloseTo(at.x);
  });
  it("stops at its edges, and stays in the middle where it is smaller than the screen", () => {
    const closer = zoomTo(WHOLE, 2, { x: 0, y: 0 }, frame);
    // Twice as wide as the screen, and still not as tall.
    expect(move(closer, { x: 5000, y: 5000 }, frame)).toEqual({ scale: 2, x: 200, y: 0 });
    expect(move(closer, { x: -5000, y: 0 }, frame)).toEqual({ scale: 2, x: -200, y: 0 });
  });
  it("is whole again when it gets small enough, wherever it was", () => {
    const corner = move(zoomTo(WHOLE, 6, { x: 0, y: 0 }, frame), { x: -5000, y: 5000 }, frame);
    expect(zoomTo(corner, 0.2, { x: 150, y: -90 }, frame)).toEqual(WHOLE);
  });
  it("never gets closer than it may", () => {
    expect(zoomTo(WHOLE, 500, { x: 0, y: 0 }, frame).scale).toBe(MAX_SCALE);
  });
});
