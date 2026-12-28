import { Refused } from "../src/lib/refused";

/*
 * Pictures that show nothing real: a line through made-up numbers, drawn in
 * code. So there is no image file in this repo that somebody has to look into.
 */

interface Drawing {
  width: number;
  height: number;
  /** What is written on it. */
  title: string;
  /** Hours the line is late. */
  late: number;
  ink: string;
}

const drawing = ({ width, height, title, late, ink }: Drawing): string => {
  const text = Math.round(Math.min(width, height) / 18);
  const line = Array.from({ length: 97 }, (_, n) => {
    const y = height * (0.55 - 0.22 * Math.sin(((n / 4 - late) / 12.4) * 2 * Math.PI));
    return `${Math.round((n / 96) * width)},${Math.round(y)}`;
  });
  const hours = [6, 12, 18].map((hour) => {
    const x = (hour / 24) * width;
    return `<path d="M${x} ${height * 0.2}V${height * 0.88}" stroke="#ffffff22"/><text x="${x}" y="${height * 0.95}" text-anchor="middle">${hour}:00</text>`;
  });
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">
<rect width="100%" height="100%" fill="#10151d"/>
<g fill="#dfe7f3" font-family="sans-serif" font-size="${text}">
<text x="${text}" y="${text * 2}">${title}</text>${hours.join("")}</g>
<polyline points="${line.join(" ")}" fill="none" stroke="${ink}" stroke-width="${text / 3}"/>
</svg>`;
};

const drawings = {
  phone: { width: 1080, height: 2100, title: "Westkade, one hour late", late: 1, ink: "#f3a43f" },
  wide: { width: 1600, height: 900, title: "Before and after", late: 0, ink: "#54b8f0" },
  north: { width: 1200, height: 900, title: "Noordhaven", late: 2, ink: "#67cf8b" },
  east: { width: 900, height: 1200, title: "Oosterwad", late: 4, ink: "#c792ea" },
  small: { width: 320, height: 240, title: "Zandplaat", late: 6, ink: "#f07178" },
} satisfies Record<string, Drawing>;
export type Sketch = keyof typeof drawings;

/** What an event says about its pictures. A null is a file that is none. */
export const sketches = (...names: (Sketch | null)[]) =>
  names.flatMap((name, at) => (name === null ? [] : [{ at, width: drawings[name].width, height: drawings[name].height }]));

/** The picture of that size. Any other is one the bot does not have any more. */
export function sketch(size: { width?: number; height?: number } | undefined): Blob {
  const found = Object.values(drawings).find(({ width, height }) => width === size?.width && height === size.height);
  if (!found) {
    throw new Refused(410, "not_found", "The bot has no copy of this picture, and the message does not have it any more.", null);
  }
  return new Blob([drawing(found)], { type: "image/svg+xml" });
}
