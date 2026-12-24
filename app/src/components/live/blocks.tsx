import { ExternalLink } from "lucide-react";
import type { ComponentType, ReactNode } from "react";
import type { LiveBlock, LiveChart, LiveLink, LiveStats, LiveStatus, LiveText } from "../../../contract";
import { safeUrl } from "../../lib/links";
import { cn } from "../../lib/utils";
import { WHOLE_ROW } from "../links";
import { Panel } from "../panel";
import { Chart } from "./chart";
import { List, Moment } from "./list";
import { ToneIcon } from "./tone";

/** Where a block is. */
export interface Around {
  project: string;
  /** Null inside a detail: nothing there leads further. */
  card: string | null;
  /** Of what it is part of. */
  title: string;
  /** Tells it from every other block on the page. */
  place: string;
  /** It has the page to itself, so a list shows more of it. */
  whole: boolean;
}

function Stats({ block: { stats } }: { block: LiveStats }) {
  const [only] = stats;
  if (only && stats.length === 1) {
    return (
      <p className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
        <span className="text-[2rem] leading-tight font-bold tracking-[-0.04em] tabular-nums wrap-anywhere">{only.value}</span>
        <span className="flex items-center gap-1.5 text-[0.9375rem] text-muted-foreground">
          {only.tone && <ToneIcon tone={only.tone} className="size-4" />}
          <span className="wrap-anywhere">{only.label}</span>
        </span>
      </p>
    );
  }
  const long = stats.some(({ value, label }) => value.length > 9 || label.length > 16);
  return (
    <dl className={cn("grid gap-x-4 gap-y-4", long || stats.length === 2 || stats.length === 4 ? "grid-cols-2" : "grid-cols-3")}>
      {stats.map(({ value, label, tone }, index) => (
        <div key={index} className="flex min-w-0 flex-col-reverse justify-end">
          <dt className="flex items-start gap-1.5 text-sm text-muted-foreground">
            {tone && <ToneIcon tone={tone} className="mt-0.5 size-4" />}
            <span className="min-w-0 wrap-anywhere">{label}</span>
          </dt>
          <dd className="text-2xl leading-tight font-[650] tracking-[-0.03em] tabular-nums wrap-anywhere">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

const ChartBlock = ({ block, around }: { block: LiveChart; around: Around }) => <Chart block={block} project={around.project} />;

function Status({ block: { word, tone, text, at } }: { block: LiveStatus }) {
  return (
    <div className="flex items-center gap-3.5">
      <span className="grid size-11 shrink-0 place-items-center rounded-full bg-white/6">
        <ToneIcon tone={tone} hidden className="size-[1.375rem]" />
      </span>
      <div className="min-w-0">
        <p className="text-xl leading-tight font-[650] tracking-[-0.02em] wrap-anywhere">{word}</p>
        {text && <p className="text-[0.9375rem] text-medium wrap-anywhere">{text}</p>}
        {at !== null && (
          <p className="text-sm text-muted-foreground">
            Since <Moment ts={at} />
          </p>
        )}
      </div>
    </div>
  );
}

const Text = ({ block: { text } }: { block: LiveText }) => <p className="text-[0.9375rem] text-medium wrap-anywhere">{text}</p>;

function Link({ block: { label, url } }: { block: LiveLink }) {
  const href = safeUrl(url);
  return (
    <div className="relative flex min-h-12 items-center gap-3 bg-card px-4 py-3">
      <div className="min-w-0 flex-1">
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer" className={cn(WHOLE_ROW, "font-semibold wrap-anywhere")}>
            {label}
          </a>
        ) : (
          <p className="wrap-anywhere">{label}</p>
        )}
        {/* A label can say anything, this is where it goes. */}
        {href && <p className="truncate text-sm text-muted-foreground">{new URL(href).host}</p>}
      </div>
      {href && <ExternalLink aria-hidden className="size-4 shrink-0 text-muted-foreground" />}
    </div>
  );
}

const Unknown = ({ block }: { block: { kind: string; name?: string } }) => (
  <p className="text-sm text-muted-foreground wrap-anywhere">
    There is a part here that cannot be shown yet: {block.name ?? block.kind}
  </p>
);

type Kind = LiveBlock["kind"];
type Drawn = { [K in Kind]: ComponentType<{ block: Extract<LiveBlock, { kind: K }>; around: Around }> };

/** How each kind is drawn. One without an entry here does not get through the type check. */
export const BLOCKS: Drawn = {
  stats: Stats,
  chart: ChartBlock,
  list: List,
  status: Status,
  text: Text,
  link: Link,
  unknown: Unknown,
};

/** These are rows and go from edge to edge. The others share one padded part of a panel. */
const ROWS: ReadonlySet<string> = new Set<Kind>(["list", "link"]);

function Block({ block, around }: { block: LiveBlock; around: Around }): ReactNode {
  // The server can be newer than the app that is still open on a phone.
  const Component = (Object.hasOwn(BLOCKS, block.kind) ? BLOCKS[block.kind] : Unknown) as ComponentType<{
    block: LiveBlock;
    around: Around;
  }>;
  return <Component block={block} around={around} />;
}

const titleOf = (block: LiveBlock): string | null => ("title" in block ? block.title : null);

/** One part of a panel: rows of its own, or blocks that share its padding. */
interface Part {
  rows: boolean;
  blocks: { index: number; block: LiveBlock }[];
}

/** What belongs together: a block with a title of its own starts a new panel. */
function panelsOf(blocks: readonly LiveBlock[]): { title: string | null; parts: Part[] }[] {
  const panels: { title: string | null; parts: Part[] }[] = [];
  for (const [index, block] of blocks.entries()) {
    const title = titleOf(block);
    if (index === 0 || title !== null) panels.push({ title, parts: [] });
    const { parts } = panels.at(-1)!;
    const rows = ROWS.has(block.kind);
    const part = parts.at(-1);
    if (part && !part.rows && !rows) part.blocks.push({ index, block });
    else parts.push({ rows, blocks: [{ index, block }] });
  }
  return panels;
}

/** Of one card, or of the detail of one row. */
export function Blocks({ blocks, around }: { blocks: readonly LiveBlock[]; around: Omit<Around, "place"> }) {
  const Title = around.whole ? "h2" : "h3";
  return panelsOf(blocks).map(({ title, parts }, n) => (
    <div key={n} className="not-first:pt-2">
      {title && (
        <Title className={cn("px-2 pb-[0.5625rem] text-sm wrap-anywhere", around.whole ? "pt-2 font-semibold" : "text-muted-foreground")}>
          {title}
        </Title>
      )}
      <Panel className="divided">
        {parts.map((part) => (
          <div key={part.blocks[0]!.index} className={part.rows ? undefined : "space-y-4 bg-card px-4 py-4"}>
            {part.blocks.map(({ index, block }) => (
              <Block key={index} block={block} around={{ ...around, place: `${around.card ?? "detail"}:${index}` }} />
            ))}
          </div>
        ))}
      </Panel>
    </div>
  ));
}
