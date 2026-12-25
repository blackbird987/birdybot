import { type AnswerItem, type ButtonView, type ContentItem, type ViewItem, isContent, isOpenQuestion } from "./fold";
import { headline } from "./format";

/** Buttons that only change how Discord shows a message. */
const VIEW_ONLY = ["expand:", "collapse:", "mode:", "diff:", "log:"];

/**
 * What becomes of a branch. The bot says whether that can be done now
 * (`ThreadResponse.actions`). An old message only knows what could be done
 * then, and most of those branches are long gone.
 */
const BRANCH = ["merge:", "discard:"];

const startsWith = (prefixes: readonly string[], b: ButtonView): boolean => prefixes.some((prefix) => b.data.startsWith(prefix));

/** What can still be done with a message. Nothing once one of them was used. */
function unused(item: ContentItem): ButtonView[] {
  const actions = item.buttons.filter((b) => !b.choice && !startsWith(VIEW_ONLY, b));
  return !item.delivered || actions.some((b) => b.picked) ? [] : actions;
}

/** What a message still offers to do, by button label. Without its branch, that is up to the bot. */
export const openActions = (item: ContentItem): string[] =>
  unused(item).filter((b) => !startsWith(BRANCH, b)).map((b) => b.label);

/** What Discord offers to do with a branch, by the label on the last message that does. */
export function branchButtons(items: readonly ViewItem[]): string[] {
  const offers = items.map((item) => (isContent(item) ? unused(item).filter((b) => startsWith(BRANCH, b)) : []));
  return offers.findLast((buttons) => buttons.length > 0)?.map((b) => b.label) ?? [];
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
  /** Dollars over the loaded answers. Null when none names a cost. */
  cost: number | null;
  branch: string | null;
}

export function threadFacts(items: readonly ViewItem[]): ThreadFacts {
  const answers = items.filter((item) => item.type === "answer");
  const costs = answers.map(costOf).filter((c) => c !== null);
  return {
    cost: costs.length > 0 ? costs.reduce((sum, c) => sum + c, 0) : null,
    branch: answers.findLast((a) => a.meta.Branch)?.meta.Branch ?? null,
  };
}

/** The bot writes it as `$0.4120`. */
export function costOf(answer: AnswerItem): number | null {
  const cost = Number.parseFloat((answer.meta.Cost ?? "").replace("$", ""));
  return Number.isFinite(cost) ? cost : null;
}

export const dollars = (n: number): string => `$${n.toFixed(2)}`;
