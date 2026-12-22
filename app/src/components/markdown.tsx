import { memo, type ReactNode } from "react";
import { Streamdown, type Components, type ExtraProps } from "streamdown";
import { safeUrl } from "../lib/links";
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
      className="text-primary underline underline-offset-2"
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

function CodeBlock({ node }: ExtraProps) {
  const code = node?.children[0];
  if (code?.type !== "element") return null;
  const text = textOf(code).replace(/\n$/, "");
  const classes = code.properties.className;
  const language = (Array.isArray(classes) ? classes : [])
    .map(String)
    .find((c) => c.startsWith("language-"))
    ?.slice("language-".length);
  return (
    <div className="my-3 overflow-hidden rounded-lg border bg-card">
      <div className="flex items-center justify-between border-b ps-3 text-xs text-muted-foreground">
        <span className="truncate font-mono">{language ?? "text"}</span>
        <CopyButton text={text} />
      </div>
      {/* Focusable, so a keyboard can scroll it sideways too. */}
      <pre tabIndex={0} className="overflow-x-auto p-3 font-mono text-[0.8125rem] leading-normal">
        <code>{text}</code>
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
    <div tabIndex={0} role="group" aria-label="Table" className="my-3 overflow-x-auto rounded-lg border">
      <table className="w-full border-collapse">{children}</table>
    </div>
  ),
};

/**
 * All text in a thread is untrusted, the bot's own too: it quotes pages and
 * files. Without rehype plugins raw HTML shows as the text it is, and the
 * components above decide about every link, picture and code block.
 */
export const Markdown = memo(function Markdown({ text, className }: { text: string; className?: string }) {
  return (
    <Streamdown
      mode="static"
      className={cn("md", className)}
      components={components}
      rehypePlugins={[]}
      controls={false}
      linkSafety={{ enabled: false }}
      parseIncompleteMarkdown={false}
    >
      {text}
    </Streamdown>
  );
});
