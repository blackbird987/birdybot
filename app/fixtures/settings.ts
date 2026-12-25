import type { ChosenSettings, Settings } from "../contract";

/** What a session is set to, and by `own` a bit of it for that one alone. */
export const settings = ({ mode = null, effort = null, model = null }: ChosenSettings = {}): Settings => ({
  mode: {
    own: mode, default: "plan",
    choices: [{ value: "explore", name: "Explore" }, { value: "plan", name: "Plan" }, { value: "build", name: "Build" }],
  },
  effort: {
    own: effort, default: "high",
    choices: [
      { value: "low", name: "Low" }, { value: "medium", name: "Medium" }, { value: "high", name: "High" },
      { value: "xhigh", name: "Extra High" }, { value: "max", name: "Max" },
    ],
  },
  model: {
    own: model, default: null,
    choices: [{ value: "opus", name: "Opus" }, { value: "sonnet", name: "Sonnet" }, { value: "claude-haiku-4-5", name: "Haiku 4.5" }],
  },
});
