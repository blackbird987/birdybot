import { type AnswerItem, type ContentItem, type ViewItem, isContent, isOpenQuestion } from "./fold";
import { headline } from "./format";

/** Buttons that only change how Discord shows a message. */
const VIEW_ONLY = ["expand:", "collapse:", "mode:", "diff:", "log:"];

/** What a message still offers to do, by button label. Empty once one was used. */
export function openActions(item: ContentItem): string[] {
  if (!item.delivered) return [];
  const actions = item.buttons.filter(
    (b) => !b.choice && !VIEW_ONLY.some((prefix) => b.data.startsWith(prefix)),
  );
  return actions.some((b) => b.picked) ? [] : actions.map((b) => b.label);
}

/** What the thread still wants from the owner, one line each. */
export function openPoints(items: readonly ViewItem[]): string[] {
  return items.flatMap((item) => {
    if (!isContent(item)) return [];
    if (isOpenQuestion(item)) {
      const labels = item.buttons.filter((b) => b.choice).map((b) => b.label);
      return [`Pick one: ${labels.join(", ")}`];
    }
    const actions = openActions(item);
    return actions.length > 0 ? [`${actions.join(" or ")}: ${headline(item.body)}`] : [];
  });
}

export interface ThreadFacts {
  /** First line of the last answer. */
  headline: string | null;
  /** Dollars over the loaded answers. Null when none names a cost. */
  cost: number | null;
  branch: string | null;
  open: string[];
}

export function threadFacts(items: readonly ViewItem[]): ThreadFacts {
  const answers = items.filter((item) => item.type === "answer");
  const costs = answers.map(costOf).filter((c) => c !== null);
  return {
    headline: answers.length > 0 ? headline(answers.at(-1)!.body) : null,
    cost: costs.length > 0 ? costs.reduce((sum, c) => sum + c, 0) : null,
    branch: answers.findLast((a) => a.meta.Branch)?.meta.Branch ?? null,
    open: openPoints(items),
  };
}

/** The bot writes it as `$0.4120`. */
export function costOf(answer: AnswerItem): number | null {
  const cost = Number.parseFloat((answer.meta.Cost ?? "").replace("$", ""));
  return Number.isFinite(cost) ? cost : null;
}

export const dollars = (n: number): string => `$${n.toFixed(2)}`;
