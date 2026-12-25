import type { ChosenSettings, Setting } from "../../contract";

/*
 * Mode, effort and model: what a session works with. What there is to choose
 * and what it is called comes from the bot, none of it is written down here.
 */

export type SettingName = keyof ChosenSettings;

export const SETTINGS: readonly { name: SettingName; label: string }[] = [
  { name: "mode", label: "Mode" },
  { name: "effort", label: "Effort" },
  { name: "model", label: "Model" },
];

export interface Option {
  /** What to send for it. Null is the default, whatever that is by then. */
  value: string | null;
  /** Null for a default that the bot has no name for: it picks one itself. */
  name: string | null;
  isDefault: boolean;
}

/** Every value once, so the one that is the default is only there as the default. */
export function optionsOf({ default: standard, choices }: Setting): Option[] {
  const all = choices.map(({ value, name }): Option => {
    const isDefault = value === standard;
    return { value: isDefault ? null : value, name, isDefault };
  });
  return all.some(({ isDefault }) => isDefault) ? all : [{ value: null, name: standard, isDefault: true }, ...all];
}

/** The one that counts when `own` is what was chosen. */
export function optionFor(setting: Setting, own: string | null): Option {
  const value = own === setting.default ? null : own;
  return optionsOf(setting).find((option) => option.value === value) ?? { value, name: own, isDefault: false };
}

export const nameOf = ({ name, isDefault }: Option): string =>
  name === null ? "Default" : isDefault ? `${name}, default` : name;
