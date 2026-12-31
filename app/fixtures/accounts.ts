import type { AccountsResponse, ClaudeAccount } from "../contract";
import { minutesAgo } from "./build";

const DAY = 24 * 60;
const account = (id: string, label: string, more: Partial<ClaudeAccount>): ClaudeAccount => ({
  id: id.repeat(12), label, state: "works", text: null, since: null, until: null, ends: null, waits_until: null, can: ["sign_in"], ...more,
});

/** One that works, one that waits for its plan, and one that has to be signed in again. */
export const accounts: AccountsResponse = {
  accounts: [
    account("a", "main", { ends: minutesAgo(-19 * DAY) }),
    account("b", "harbor", { state: "limit", until: minutesAgo(-95) }),
    account("c", "spare", {
      state: "out", text: "the login expired and Claude turned it away", since: minutesAgo(5 * 60), can: ["sign_in", "check", "retry", "wait"],
    }),
  ],
  sign_in: null,
  why_not: null,
};
