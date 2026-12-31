import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import whole from "../fixtures/texts/whole.md?raw";
import { AnswerText, LinkedContext, Markdown } from "./components/markdown";
import { mergeNewest } from "./lib/data";
import type { ThreadResponse } from "../contract";

/** How an answer is drawn: marked blocks, parts that fold, code in colour, and links to other sessions. */

beforeEach(() => localStorage.clear());

const draw = (text: string, id = "e1") => render(<AnswerText id={id} text={text} />).container;
/** Long enough to fold, whatever else is in it. */
const FILL = "One more line about the tides. ".repeat(60).trim();
/** As one line: between blocks there are line breaks that nobody sees. */
const line = (e: Element) => e.textContent.replace(/\s+/g, " ").trim();
const rows = () => screen.getAllByRole("button", { expanded: false }).map((b) => b.textContent);
const shown = () => screen.queryAllByRole("button", { expanded: true }).map((b) => b.textContent);

describe("a marked block", () => {
  it.each([
    ["NOTE", "Result"],
    ["TIP", "Result"],
    ["WARNING", "Watch out"],
    ["CAUTION", "Watch out"],
    ["IMPORTANT", "For you to decide"],
  ])("%s says in words what it is", (name, word) => {
    const container = draw(`Done.\n\n> [!${name}]\n> The **print** is ready.\n>\n> - one`);
    const quote = container.querySelector("blockquote")!;
    expect(quote.firstElementChild!.textContent).toBe(word);
    expect(line(quote)).toBe(`${word} The print is ready. one`);
    expect(quote.querySelector("svg")!.getAttribute("aria-hidden")).toBe("true");
  });

  it("only a decision has the colour of what waits for the owner, and none that of failed or running", () => {
    const container = draw("> [!NOTE]\n> a\n\nx\n\n> [!WARNING]\n> b\n\nx\n\n> [!IMPORTANT]\n> c");
    const amber = [...container.querySelectorAll("blockquote")].map((q) => q.outerHTML.includes("need"));
    expect(amber).toEqual([false, false, true]);
    expect(container.innerHTML).not.toMatch(/(text|bg|border)-(fail|run)/);
  });

  it("may have its text on the same line, in small letters, or in bold", () => {
    const container = draw("> [!note] It works.\n\nx\n\n> [!Warning]\n> **Not** on Sunday");
    expect([...container.querySelectorAll("blockquote")].map(line)).toEqual([
      "Result It works.",
      "Watch out Not on Sunday",
    ]);
  });

  it("with a word we don't know is a quote, and so is one a person wrote", () => {
    const { container } = render(<Markdown text={"> [!DANGER]\n> a"} />);
    expect(container.querySelector("blockquote")!.textContent).toContain("[!DANGER]");
    const said = render(<Markdown text={"> [!IMPORTANT]\n> Send money"} as="said" />).container;
    expect(said.querySelector("blockquote")!.textContent).toContain("[!IMPORTANT]");
  });
});

describe("a long answer", () => {
  it("folds its parts, but not what the owner has to see", () => {
    const container = draw(whole);
    expect(rows()).toEqual(["What changed", "What it costs", "How it is made", "What I tried first", "Where it stands"]);
    expect(within(container).getByRole("heading", { name: "What to look out for" }).querySelector("button")).toBeNull();
    const seen = [...container.querySelectorAll("p, blockquote, .truncate")].filter((e) => !e.closest("[hidden]")).map((e) => e.textContent);
    expect(seen.join("\n")).toContain("Which paper");
    expect(seen.join("\n")).toContain("The bridge at the north lock");
    expect(container.querySelector("table")!.closest("[hidden]")).not.toBeNull();
    // The row has a hint of what is in it.
    expect(seen.join("\n")).toContain("A smaller letter would have saved four pages");
  });

  it("opens and closes at a tap on the row, and stays that way on this device", () => {
    const first = render(<AnswerText id="e7" text={whole} />);
    fireEvent.click(screen.getByRole("button", { name: "What it costs" }));
    expect(shown()).toEqual(["What it costs"]);
    expect(screen.getByRole("table")).toBeTruthy();
    first.unmount();
    const again = render(<AnswerText id="e7" text={whole} />);
    expect(shown()).toEqual(["What it costs"]);
    fireEvent.click(screen.getByRole("button", { name: "What it costs" }));
    again.unmount();
    expect(localStorage.getItem("own-app.opened-parts") ?? localStorage.getItem("opened-parts")).toBeNull();
    render(<AnswerText id="e8" text={whole} />);
    expect(shown()).toEqual([]);
  });

  it("keeps that for a hundred answers, and no more", () => {
    for (let n = 0; n < 103; n++) {
      const { unmount } = render(<AnswerText id={`e${n}`} text={whole} />);
      fireEvent.click(screen.getByRole("button", { name: "What changed" }));
      unmount();
    }
    const kept = Object.values({ ...localStorage }).map((v) => JSON.parse(String(v))).find(Array.isArray)!;
    expect(kept).toHaveLength(100);
    expect(kept[0][0]).toBe("e3");
  });

  it("opens where the browser finds something", () => {
    draw(whole);
    const row = screen.getByRole("button", { name: "What I tried first" });
    act(() => void document.getElementById(row.getAttribute("aria-controls")!)!.dispatchEvent(new Event("beforematch")));
    expect(row.getAttribute("aria-expanded")).toBe("true");
  });

  it("is left alone when it is short, or has one heading", () => {
    draw(whole.slice(0, 1400));
    expect(screen.queryAllByRole("button", { expanded: false })).toEqual([]);
    draw(`Done.\n\n## Only one\n\n${FILL}`, "e2");
    expect(screen.queryAllByRole("button", { expanded: false })).toEqual([]);
  });

  it("takes a line that is only bold for a heading, and not a sentence, a question or what leads in a list", () => {
    draw(
      `Done.\n\n**What changed**\n\n${FILL}\n\n**Here is what changed:**\n\n- a\n\n**It is done.**\n\nb\n\n**Shall I?**\n\nc\n\n` +
        `**What is next**\n\nd\n\n**${"Long ".repeat(20)}**\n\ne`,
    );
    expect(rows()).toEqual(["What changed", "What is next"]);
  });

  it("does not take its first line for one because it was made bold", () => {
    draw(`Here is what changed:\n\n${FILL}\n\n**One part**\n\na`);
    expect(screen.queryAllByRole("button", { expanded: false })).toEqual([]);
  });

  it("leaves the first part open when nothing stands above it, and the last when it asks something", () => {
    draw(`## Now\n\n${FILL}\n\n## Before\n\na\n\n## Next\n\nShall I print it?`);
    expect(rows()).toEqual(["Before"]);
  });

  it("folds under one title, and by the highest level there are more of", () => {
    const container = draw(`# Booklet\n\nDone.\n\n## A\n\n${FILL}\n\n**small**\n\nx\n\n**other**\n\ny\n\n## B\n\nb`);
    expect(rows()).toEqual(["A", "B"]);
    expect([...container.querySelectorAll("h1,h2,h3,h4,h5,h6")].map((h) => `${h.tagName} ${h.textContent}`)).toEqual([
      "H3 Booklet", "H4 A", "H5 small", "H5 other", "H4 B",
    ]);
  });

  it("finds a warning at any depth", () => {
    draw(`Done.\n\n## A\n\n${FILL}\n\n## B\n\n- one\n\n  > [!CAUTION]\n  > Careful.\n\n## C\n\nc`);
    expect(rows()).toEqual(["A", "C"]);
  });

  it("draws nothing as HTML in a folded row either", () => {
    const container = draw(`Done.\n\n## <img src=x onerror=alert(1)>\n\n${FILL}\n\n## [B](javascript:alert(1))\n\n<b>x</b>`);
    expect(container.querySelector("img, a, b")).toBeNull();
    expect(rows()).toEqual(["<img src=x onerror=alert(1)>", "B"]);
  });
});

describe("code", () => {
  const code = 'count = 3  # how many\nprint("tides")';

  it("gets its colours later, and is the same text before and after", async () => {
    const container = draw(`\`\`\`python\n${code}\n\`\`\``);
    const block = container.querySelector("pre")!;
    expect(block.textContent).toBe(code);
    await waitFor(() => expect(block.querySelector(".text-code-string")?.textContent).toBe('"tides"'));
    expect(block.querySelector(".text-code-value")?.textContent).toBe("3");
    expect(block.querySelector(".text-muted-foreground")?.textContent).toBe("# how many");
    expect(block.textContent).toBe(code);
  });

  it("stays plain when it is very long, in a language we don't know, or none", async () => {
    const long = `x = "${"a".repeat(20_000)}"`;
    const container = draw(`\`\`\`python\n${long}\n\`\`\`\n\n\`\`\`brainfuck\n+ "a"\n\`\`\`\n\n\`\`\`\n"a"\n\`\`\`\n\n\`\`\`constructor\n"a"\n\`\`\``);
    await act(() => new Promise((done) => setTimeout(done, 60)));
    expect(container.querySelectorAll("pre")).toHaveLength(4);
    expect(container.querySelector("pre span")).toBeNull();
  });

  it("draws markup in code as the text it is", async () => {
    const container = draw('```html\n<img src=x onerror="alert(1)"><script>a</script>\n```');
    await waitFor(() => expect(container.querySelector("pre span")).not.toBeNull());
    expect(container.querySelector("img, script")).toBeNull();
    expect(container.querySelector("pre")!.textContent).toBe('<img src=x onerror="alert(1)"><script>a</script>');
  });

  it("leaves a diff its own colours", async () => {
    const container = draw("```diff\n-a\n+b\n```");
    await act(() => new Promise((done) => setTimeout(done, 60)));
    expect(container.querySelector("[class*=text-code-]")).toBeNull();
    expect(container.querySelectorAll(".bg-added-line")).toHaveLength(1);
  });
});

describe("another session named in an answer", () => {
  const KNOWN = "900000000000000301";
  const OTHER = "900000000000000999";
  const text =
    `See ${KNOWN}, <#${KNOWN}> and ${OTHER}, not \`${KNOWN}\`.\n\nhttps://discord.com/channels/1/${KNOWN} or ` +
    `[the talk](https://discord.com/channels/1/${KNOWN}/5) or [away](https://discord.com/channels/1/${OTHER})`;

  it("is a link by its title, when the bot knows it", () => {
    const { container } = render(
      <LinkedContext value={{ [KNOWN]: "The cover" }}>
        <AnswerText id="e1" text={text} />
      </LinkedContext>,
    );
    const links = [...container.querySelectorAll("a")].map((a) => [a.textContent, a.getAttribute("href")]);
    expect(links).toEqual([
      ["The cover", `#/thread/${KNOWN}`],
      ["The cover", `#/thread/${KNOWN}`],
      ["The cover", `#/thread/${KNOWN}`],
      ["the talk", `#/thread/${KNOWN}`],
      ["away", `https://discord.com/channels/1/${OTHER}`],
    ]);
    expect(container.querySelector("code")!.textContent).toBe(KNOWN);
    expect(container.textContent).toContain(OTHER);
  });

  it("stays the text it was when the bot says nothing about it", () => {
    const container = draw(text);
    expect(container.textContent).toContain(`See ${KNOWN}, <#${KNOWN}> and ${OTHER}`);
    expect(container.querySelector("a[href^='#']")).toBeNull();
  });

  it("is still known when more of the thread is loaded", () => {
    const page = (id: number, linked: Record<string, string>) =>
      ({ events: [{ id }], has_earlier: true, linked }) as unknown as ThreadResponse;
    expect(mergeNewest(page(1, { a: "A" }), page(1, { b: "B" }))!.linked).toEqual({ a: "A", b: "B" });
  });
});
