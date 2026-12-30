import { type AnswerItem, unfolded, type ViewItem } from "./fold";

export interface ThreadFacts {
  /** Dollars over the loaded answers. Null when none names a cost. */
  cost: number | null;
  branch: string | null;
}

export function threadFacts(items: readonly ViewItem[]): ThreadFacts {
  const answers = unfolded(items).filter((item) => item.type === "answer");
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
