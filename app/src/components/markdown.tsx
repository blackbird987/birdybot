import type { RootContent } from "hast";
import { CircleCheck, CircleHelp, File, type LucideIcon, TriangleAlert } from "lucide-react";
import {
  Children, type ComponentProps, createContext, memo, type MouseEvent, type PointerEvent, type ReactNode, use, useEffect, useId, useLayoutEffect, useRef,
} from "react";
import { type Components, defaultRemarkPlugins, type ExtraProps, Streamdown, type StreamdownProps } from "streamdown";
import { type DiffLine, readDiff } from "../lib/diff";
import { useColours } from "../lib/languages";
import { linkedThread, safeUrl } from "../lib/links";
import { FOLD_FROM, PartsContext, useParts } from "../lib/parts";
import { cutPiece, nameOf, type Piece, PiecesContext } from "../lib/pieces";
import {
  type Mark, remarkFold, remarkHeadings, remarkLead, remarkMarks, remarkPieces, remarkSmall, remarkThreads,
} from "../lib/remark";
import { threadHref } from "../lib/router";
import { cn } from "../lib/utils";
import { CopyButton } from "./copy-button";
import { FoldArrow } from "./motion";

/** What the threads are called that the texts on this page name, by their id. */
export const LinkedContext = createContext<{ readonly [thread: string]: string }>({});

const LINK = "underline decoration-muted-foreground underline-offset-[0.2em] hover:decoration-current";

const ThreadName = ({ id, children }: { id: string; children: ReactNode }) => (
  <a href={threadHref(id)} className={LINK}>
    {children}
  </a>
);

function Link({ href, children }: { href: unknown; children: ReactNode }) {
  const linked = use(LinkedContext);
  const url = safeUrl(href);
  const thread = url && linkedThread(url);
  const title = thread && linked[thread];
  if (title) {
    // An address that was only pasted says nothing, the title does.
    const bare = Children.toArray(children).join("") === href;
    return <ThreadName id={thread}>{bare ? title : children}</ThreadName>;
  }
  if (!url) return <span>{children}</span>;
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className={LINK}
    >
      {children}
    </a>
  );
}

type Node = NonNullable<ExtraProps["node"]>["children"][number];

const textOf = (node: Node): string => {
  if (node.type === "text") return node.value;
  return "children" in node ? node.children.map(textOf).join("") : "";
};

/** From what stands after the language: `title="a.css"`, `file=a.css` or a bare `a.css`. */
function fileNameIn(meta: string): string | null {
  const named = /(?:title|file|filename)=(?:"([^"]+)"|'([^']+)'|(\S+))/.exec(meta);
  return named?.[1] ?? named?.[2] ?? named?.[3] ?? /^[^\s={}]*[./][^\s={}]*$/.exec(meta.trim())?.[0] ?? null;
}

const LINE: Record<DiffLine["kind"], string> = {
  add: "bg-added-line text-added",
  del: "bg-removed-line text-removed",
  same: "",
  head: "text-muted-foreground",
};

/** Few enough to tell apart, and none that looks like failed, running or waiting for you. */
const CODE: [names: RegExp, colour: string][] = [
  [/comment|quote|doctag|meta/, "text-muted-foreground"],
  [/string|regexp|symbol|char|link|addition/, "text-code-string"],
  [/number|literal|variable|template|attr\b|attribute|property/, "text-code-value"],
  [/keyword|built_in|type|tag|name|selector|operator|section|title/, "text-code-word"],
];

const Coloured = ({ pieces }: { pieces: readonly RootContent[] }): ReactNode =>
  pieces.map((piece, n) => {
    if (piece.type === "text") return piece.value;
    if (piece.type !== "element") return null;
    const { className } = piece.properties;
    const names = Array.isArray(className) ? className.join(" ") : "";
    return (
      <span key={n} className={CODE.find(([known]) => known.test(names))?.[1]}>
        <Coloured pieces={piece.children} />
      </span>
    );
  });

function Code({ language, text }: { language: string | null; text: string }) {
  const pieces = useColours(language, text);
  return <code className="block w-max min-w-full px-4">{pieces ? <Coloured pieces={pieces} /> : text}</code>;
}

function CodeBlock({ node }: ExtraProps) {
  const code = node?.children[0];
  if (code?.type !== "element") return null;
  const text = textOf(code).replace(/\n$/, "");
  const { className, metastring } = code.properties;
  const language =
    (Array.isArray(className) ? className : [])
      .map(String)
      .find((c) => c.startsWith("language-"))
      ?.slice("language-".length) ?? null;
  const diff = readDiff(language, text);
  const file = (typeof metastring === "string" && fileNameIn(metastring)) || diff?.file;
  return (
    <div className="overflow-hidden rounded-[0.875rem] border border-white/6 bg-sunken">
      <div className="flex min-h-11 items-center gap-3 bg-card ps-4 text-[0.8125rem] text-muted-foreground">
        {file && <File aria-hidden className="-me-1 size-4 shrink-0" />}
        <span className={cn("min-w-0 flex-1 truncate", !file && "font-mono")}>{file || language || "text"}</span>
        {diff && diff.added + diff.removed > 0 && (
          <span className="flex gap-2 font-mono">
            <span className="text-added">
              +{diff.added}
              <span className="sr-only"> added</span>
            </span>
            <span className="text-removed">
              -{diff.removed}
              <span className="sr-only"> removed</span>
            </span>
          </span>
        )}
        <CopyButton text={text} />
      </div>
      {/* Focusable, so a keyboard can scroll it sideways too. */}
      <pre
        tabIndex={0}
        className="overflow-x-auto py-3 font-mono text-[0.8rem] leading-[1.7] text-code focus-visible:-outline-offset-2"
      >
        {diff ? (
          // As wide as the longest line, so a coloured line runs on when it scrolls.
          <code className="block w-max min-w-full">
            {diff.lines.map(({ kind, text: line }, n) => (
              <span key={n} className={cn("block px-4", LINE[kind])}>
                {/* The line break is for who selects and copies by hand. */}
                {n < diff.lines.length - 1 ? `${line}\n` : line}
              </span>
            ))}
          </code>
        ) : (
          <Code language={language} text={text} />
        )}
      </pre>
    </div>
  );
}

/** The word is what says it. Only a decision has the colour of what waits for you. */
const MARKS: Record<Mark, { word: string; Icon: LucideIcon; box: string; icon: string }> = {
  result: { word: "Result", Icon: CircleCheck, box: "bg-muted", icon: "text-medium" },
  warning: { word: "Watch out", Icon: TriangleAlert, box: "border-2 border-medium/70 bg-muted", icon: "text-foreground" },
  decision: { word: "For you to decide", Icon: CircleHelp, box: "bg-linear-to-b from-need-from to-need-to text-need-text", icon: "text-need" },
};

function Marked({ mark, children }: { mark: Mark; children: ReactNode }) {
  const { word, Icon, box, icon } = MARKS[mark];
  return (
    <blockquote className={cn("space-y-2 rounded-[0.875rem] px-3.5 py-3 text-[0.9375rem]", box)}>
      <p className="flex items-center gap-2 font-semibold">
        <Icon aria-hidden className={cn("size-5 shrink-0", icon)} />
        {word}
      </p>
      {children}
    </blockquote>
  );
}

const FINDS = typeof document !== "undefined" && "onbeforematch" in document;

/**
 * One part of a long answer, see `remarkFold`. Folded it is still on the page:
 * the browser finds what is in it when you search, and opens it.
 */
function Part({ node, children }: ExtraProps & { children?: ReactNode }) {
  const { open, set } = use(PartsContext);
  const body = useRef<HTMLDivElement>(null);
  const id = useId();
  const part = Number(node?.properties["data-part"]);
  const hint = node?.properties["data-hint"];
  const folds = typeof hint === "string";
  const shows = !folds || open.includes(part);
  // React only knows hidden or not.
  useLayoutEffect(() => {
    if (FINDS && !shows) body.current?.setAttribute("hidden", "until-found");
  }, [shows]);
  useEffect(() => {
    const found = () => set(part, true);
    const element = body.current;
    element?.addEventListener("beforematch", found);
    return () => element?.removeEventListener("beforematch", found);
  }, [set, part]);

  const [, ...rest] = Children.toArray(children);
  const title = node?.children[0];
  if (!folds || title?.type !== "element") return <section className="part">{children}</section>;
  const Heading = title.tagName as "h3";
  return (
    <section className="part part-folds">
      <div className="relative py-2.5">
        <Heading data-streamdown={`heading-${title.tagName.slice(1)}`}>
          <button
            type="button"
            aria-expanded={shows}
            aria-controls={id}
            onClick={() => set(part, !shows)}
            className="flex min-h-6 w-full items-center gap-3 text-start after:absolute after:inset-0 after:rounded-lg hover:after:bg-white/3"
          >
            <span className="min-w-0 flex-1 wrap-anywhere">{textOf(title)}</span>
            <FoldArrow open={shows} />
          </button>
        </Heading>
        {/* Not a paragraph: those wrap here. */}
        {!shows && hint && <div className="truncate pe-7 text-sm text-muted-foreground">{hint}</div>}
      </div>
      <div ref={body} id={id} hidden={!shows} className="part pb-3">
        {rest}
      </div>
    </section>
  );
}

function NamedThread({ node, children }: ExtraProps & { children?: ReactNode }) {
  const id = String(node?.properties["data-thread"]);
  const title = use(LinkedContext)[id];
  return title ? <ThreadName id={id}>{title}</ThreadName> : children;
}

/** What a tap on this does already. A table scrolls, and its cells are there to be read off. */
const TAKEN = "a, button, input, textarea, audio, pre, [role=group]";
/** Pixels a finger moves without meaning to, and how long it stays for a tap. After that it is the browser's. */
const STILL = 10;
const SHORT = 500;

/** The piece `element` is in, out of the text it was drawn from. */
function pieceAt(element: Element | null, text: string): Piece | null {
  const place = element?.closest<HTMLElement>("[data-from]")?.dataset;
  const from = Number(place?.from);
  return place ? { from, text: cutPiece(text.slice(from, Number(place.to))) } : null;
}

/** A tap on a piece marks it. Selecting, copying, scrolling and a long press stay what they are. */
function useTaps(text: string) {
  const pieces = use(PiecesContext);
  const down = useRef<{ x: number; y: number; at: number; free: boolean } | null>(null);
  if (!pieces) return {};
  return {
    onPointerDown({ clientX: x, clientY: y, timeStamp: at, pointerType }: PointerEvent) {
      // With the keyboard up a tap beside it only closes that.
      const typing = pointerType === "touch" && document.activeElement?.tagName === "TEXTAREA";
      down.current = { x, y, at, free: !typing && (getSelection()?.isCollapsed ?? true) };
    },
    onClick({ target, clientX, clientY, timeStamp }: MouseEvent) {
      const from = down.current;
      down.current = null;
      if (!from?.free || !(target instanceof Element) || target.closest(TAKEN)) return;
      if (timeStamp - from.at > SHORT || Math.hypot(clientX - from.x, clientY - from.y) > STILL) return;
      const piece = pieceAt(target, text);
      if (!piece || (piece.from !== pieces.marked && getSelection()?.isCollapsed === false)) return;
      pieces.tap(piece, false);
    },
  };
}

const TextContext = createContext("");

/** What is on a piece and under it, once you say something about it. The same for a block and an item. */
function useOnPiece(node: ExtraProps["node"]) {
  const pieces = use(PiecesContext);
  const text = use(TextContext);
  const [start, end] = [node?.properties["data-from"], node?.properties["data-to"]];
  if (!pieces || typeof start !== "string") return null;
  const from = Number(start);
  const on = pieces.marked === from;
  const piece = { from, text: cutPiece(text.slice(from, Number(end))) };
  return {
    className: cn(
      "relative rounded-sm",
      pieces.picking && "min-h-11 py-2.5",
      on && "outline-2 outline-offset-[0.375rem] outline-foreground",
    ),
    children: (
      <>
        {pieces.picking && (
          <button
            type="button"
            data-remark
            aria-pressed={on}
            aria-label={`Remark on: ${nameOf(piece.text)}`}
            onClick={() => pieces.tap(piece, true)}
            className="absolute -inset-x-1.5 inset-y-0.5 rounded-[0.625rem] border border-dashed border-muted-foreground/60 hover:bg-white/5"
          />
        )}
        {pieces.under(from)}
      </>
    ),
  };
}

function Block({ node, children }: ExtraProps & { children?: ReactNode }) {
  const on = useOnPiece(node);
  const place = { "data-from": node?.properties["data-from"] as string, "data-to": node?.properties["data-to"] as string };
  return (
    <div {...place} className={cn("piece", on?.className)}>
      {children}
      {on?.children}
    </div>
  );
}

function Item({ node, className, children, ...props }: ComponentProps<"li"> & ExtraProps) {
  const on = useOnPiece(node);
  return (
    <li {...props} data-streamdown="list-item" className={cn(className, on?.className)}>
      {children}
      {on?.children}
    </li>
  );
}

const components: Components = {
  part: Part,
  piece: Block,
  li: Item,
  thread: NamedThread,
  a: ({ href, children }) => <Link href={href}>{children}</Link>,
  // Loading a picture tells its server who reads this, so it stays a link.
  img: ({ src, alt }) => <Link href={src}>Picture: {alt || "no title"}</Link>,
  pre: CodeBlock,
  table: ({ children }) => (
    <div
      tabIndex={0}
      role="group"
      aria-label="Table"
      className="w-full overflow-x-auto rounded-[0.875rem] bg-card"
    >
      <table className="w-full border-collapse">{children}</table>
    </div>
  ),
  blockquote: ({ node, children }) => {
    const mark = node?.properties["data-mark"];
    if (typeof mark === "string") return <Marked mark={mark as Mark}>{children}</Marked>;
    return (
      <blockquote className="flex gap-3 rounded-[0.875rem] bg-muted px-3.5 py-3 text-[0.9375rem]">
        <span
          aria-hidden
          className="mt-px grid size-5 shrink-0 place-items-center rounded-full bg-medium text-[0.8125rem] leading-none font-bold text-muted"
        >
          i
        </span>
        <div className="min-w-0 flex-1 space-y-2">{children}</div>
      </blockquote>
    );
  },
};

type Plugins = NonNullable<StreamdownProps["remarkPlugins"]>;
const plugins = (...ours: Plugins): Plugins => [...Object.values(defaultRemarkPlugins), ...ours];

/** Outside the component: with a new list every time it would parse every time. */
const PLUGINS = {
  /** What a person wrote. Only the bot and a session mark a block. */
  said: plugins(remarkSmall, remarkThreads, [remarkHeadings, { from: 3 }]),
  plain: plugins(remarkSmall, remarkMarks, remarkThreads, [remarkHeadings, { from: 3 }]),
  /** Under a title of its own. */
  inside: plugins(remarkSmall, remarkMarks, remarkThreads, [remarkHeadings, { from: 4 }]),
  /** The first line bold: what it comes down to. */
  answer: plugins(remarkSmall, remarkMarks, remarkLead, remarkThreads, [remarkHeadings, { from: 3 }], remarkPieces),
  /** A long one. */
  folded: plugins(remarkSmall, remarkMarks, remarkFold, remarkLead, remarkThreads, [remarkHeadings, { from: 3 }], remarkPieces),
};

/**
 * All text in a thread is untrusted, the bot's own too: it quotes pages and
 * files. Without rehype plugins raw HTML shows as the text it is, and the
 * components above decide about every link, picture and code block.
 */
export const Markdown = memo(function Markdown({
  text,
  as = "plain",
  className,
}: {
  text: string;
  as?: keyof typeof PLUGINS;
  className?: string;
}) {
  return (
    <Streamdown
      mode="static"
      className={cn("md", className)}
      components={components}
      remarkPlugins={PLUGINS[as]}
      rehypePlugins={[]}
      controls={false}
      linkSafety={{ enabled: false }}
      parseIncompleteMarkdown={false}
    >
      {text}
    </Streamdown>
  );
});

/** The answer of a session. `id` tells it from every other one, to know what was opened in it. */
export function AnswerText({ id, text }: { id: string; text: string }) {
  const { open, set } = useParts(id);
  const taps = useTaps(text);
  return (
    <PartsContext value={{ open, set }}>
      <TextContext value={text}>
        {/* For who taps with a finger or a mouse. "Reply to a part" gives everybody else buttons. */}
        <div {...taps}>
          <Markdown text={text} as={text.length > FOLD_FROM ? "folded" : "answer"} />
        </div>
      </TextContext>
    </PartsContext>
  );
}
