import type { RootContent } from "hast";
import { CircleCheck, CircleHelp, File, type LucideIcon, TriangleAlert } from "lucide-react";
import { Children, createContext, memo, type ReactNode, use, useEffect, useId, useLayoutEffect, useRef } from "react";
import { type Components, defaultRemarkPlugins, type ExtraProps, Streamdown, type StreamdownProps } from "streamdown";
import { type DiffLine, readDiff } from "../lib/diff";
import { useColours } from "../lib/languages";
import { linkedThread, safeUrl } from "../lib/links";
import { FOLD_FROM, PartsContext, useParts } from "../lib/parts";
import { type Mark, remarkFold, remarkHeadings, remarkLead, remarkMarks, remarkSmall, remarkThreads } from "../lib/remark";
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

const components: Components = {
  part: Part,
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
  answer: plugins(remarkSmall, remarkMarks, remarkLead, remarkThreads, [remarkHeadings, { from: 3 }]),
  /** A long one. */
  folded: plugins(remarkSmall, remarkMarks, remarkFold, remarkLead, remarkThreads, [remarkHeadings, { from: 3 }]),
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
  return (
    <PartsContext value={{ open, set }}>
      <Markdown text={text} as={text.length > FOLD_FROM ? "folded" : "answer"} />
    </PartsContext>
  );
}
