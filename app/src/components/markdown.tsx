import { File } from "lucide-react";
import { memo, type ReactNode } from "react";
import { type Components, defaultRemarkPlugins, type ExtraProps, Streamdown, type StreamdownProps } from "streamdown";
import { type DiffLine, readDiff } from "../lib/diff";
import { safeUrl } from "../lib/links";
import { remarkHeadings, remarkLead, remarkSmall } from "../lib/remark";
import { cn } from "../lib/utils";
import { CopyButton } from "./copy-button";

function Link({ href, children }: { href: unknown; children: ReactNode }) {
  const url = safeUrl(href);
  if (!url) return <span>{children}</span>;
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className="underline decoration-muted-foreground underline-offset-[0.2em] hover:decoration-current"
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
          <code className="block w-max min-w-full px-4">{text}</code>
        )}
      </pre>
    </div>
  );
}

const components: Components = {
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
  blockquote: ({ children }) => (
    <blockquote className="flex gap-3 rounded-[0.875rem] bg-muted px-3.5 py-3 text-[0.9375rem]">
      <span
        aria-hidden
        className="mt-px grid size-5 shrink-0 place-items-center rounded-full bg-medium text-[0.8125rem] leading-none font-bold text-muted"
      >
        i
      </span>
      <div className="min-w-0 flex-1 space-y-2">{children}</div>
    </blockquote>
  ),
};

type Plugins = NonNullable<StreamdownProps["remarkPlugins"]>;
const plugins = (...ours: Plugins): Plugins => [...Object.values(defaultRemarkPlugins), ...ours];

/** Outside the component: with a new list every time it would parse every time. */
const PLUGINS = {
  plain: plugins(remarkSmall, [remarkHeadings, { from: 3 }]),
  /** Under a title of its own. */
  inside: plugins(remarkSmall, [remarkHeadings, { from: 4 }]),
  /** The first line bold: what it comes down to. */
  answer: plugins(remarkSmall, remarkLead, [remarkHeadings, { from: 3 }]),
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
