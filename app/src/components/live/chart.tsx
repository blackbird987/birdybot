import { type PointerEvent, useLayoutEffect, useRef, useState } from "react";
import type { LiveChart } from "../../../contract";
import { drawChart, type Label, pointAt, textWidth, valueText } from "../../lib/chart";
import { projectColor } from "../../lib/project";
import { cn } from "../../lib/utils";

/** Of a card on a phone, until the real one is measured. */
const WIDTH = 334;

const Words = ({ label: { text, x, y, anchor }, className }: { label: Label; className: string }) => (
  <text x={x} y={y} textAnchor={anchor} className={cn("text-xs tabular-nums", className)}>
    {text}
  </text>
);

/** What the point under your finger is, over the chart. */
function Readout({ text, x, y, width }: { text: string; x: number; y: number; width: number }) {
  const size = Math.min(textWidth(text) + 20, width);
  const left = Math.max(0, Math.min(width - size, x - size / 2));
  return (
    <>
      <line x1={x} x2={x} y1={22} y2={y} className="stroke-white/25" />
      <rect x={left} y={0} width={size} height={22} rx={7} className="fill-border" />
      <Words label={{ text, x: left + size / 2, y: 15, anchor: "middle" }} className="fill-foreground font-medium" />
    </>
  );
}

/** One series, drawn small. Tap it or move over it for the value of a point. */
export function Chart({ block, project }: { block: LiveChart; project: string }) {
  const root = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(WIDTH);
  const [picked, setPicked] = useState<number | null>(null);
  useLayoutEffect(() => {
    const element = root.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const measure = () => setWidth((was) => element.clientWidth || was);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  // On a touch screen it stays until you tap somewhere else.
  useLayoutEffect(() => {
    if (picked === null) return;
    const leave = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setPicked(null);
    };
    document.addEventListener("pointerdown", leave);
    return () => document.removeEventListener("pointerdown", leave);
  }, [picked]);

  const { points, caption } = block;
  const words = (index: number): string => {
    const value = points[index]?.value ?? null;
    return value === null ? "not measured" : valueText(value, block);
  };
  if (!points.some(({ value }) => value !== null)) {
    return <p className="text-[0.9375rem] text-medium">{points.length === 0 ? "No points yet" : "Nothing was measured yet"}</p>;
  }

  const { height, across, zero, marks, bars, lines, dots, labels, axis } = drawChart(block, width);
  const pick = (event: PointerEvent<SVGSVGElement>) =>
    setPicked(pointAt(block, event.clientX - event.currentTarget.getBoundingClientRect().left, width));
  // It can be gone since, the points come in again every so often.
  const on = picked !== null && picked < points.length ? picked : null;
  const mark = marks.find(({ index }) => index === on);
  return (
    <figure className="space-y-2">
      <div ref={root} data-project={projectColor(project)}>
        <svg
          width={width}
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          aria-hidden
          className="block max-w-full touch-pan-y select-none"
          onPointerDown={pick}
          onPointerMove={(event) => (event.pointerType === "mouse" || event.buttons > 0) && pick(event)}
          onPointerLeave={(event) => event.pointerType === "mouse" && setPicked(null)}
        >
          {/* All of it takes a tap, not only what is drawn. */}
          <rect width={width} height={height} className="fill-transparent" />
          {zero !== null && <line x1={0} x2={width} y1={zero} y2={zero} className="stroke-white/15" />}
          {bars.map(({ path, gain }, n) => (
            <path
              key={marks[n]!.index}
              d={path}
              className={cn(gain ? "fill-project" : "fill-done", on !== null && marks[n] !== mark && "opacity-45")}
            />
          ))}
          {lines.map((path) => (
            <path key={path} d={path} fill="none" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" className="stroke-project" />
          ))}
          {dots.map(({ index, x, y }) => (
            <circle key={index} cx={x} cy={y} r={5.5} strokeWidth={2} className="fill-project stroke-card" />
          ))}
          {on === null && labels.map((label) => <Words key={`${label.x}:${label.y}`} label={label} className="fill-medium" />)}
          {axis.map((label) => (
            <Words key={label.x} label={label} className="fill-muted-foreground" />
          ))}
          {on !== null && (
            <Readout
              text={[points[on]!.label, words(on)].filter(Boolean).join("  ")}
              x={across[on]!}
              y={mark?.y ?? height - 22}
              width={width}
            />
          )}
          {block.form === "line" && mark && (
            <circle cx={mark.x} cy={mark.y} r={5.5} strokeWidth={2} className="fill-foreground stroke-card" />
          )}
        </svg>
      </div>
      {caption && <figcaption className="text-sm text-muted-foreground wrap-anywhere">{caption}</figcaption>}
      {/* Around it: a table is never narrower than its words, so it would make the page wider. */}
      <div className="sr-only">
        <table>
          <caption>{block.title ?? caption ?? "Chart"}</caption>
          <tbody>
            {points.map(({ label }, index) => (
              <tr key={index}>
                <th scope="row">{label || `Point ${index + 1}`}</th>
                <td>{words(index)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </figure>
  );
}
