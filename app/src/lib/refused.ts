import type { ErrorCode } from "../../contract";

/** The bot said no. Not for a bot that did not answer. */
export class Refused extends Error {
  constructor(
    readonly status: number,
    readonly code: ErrorCode | null,
    /** From the server, made to be read. */
    readonly said: string | null,
    readonly retryAfter: number | null,
  ) {
    super(`Refused with ${status}`);
  }
}

/** Nothing answered, or not in time. */
export class NoAnswer extends Error {}

/** It never left this device. The message is made to be read. */
export class Unsendable extends Error {}

/** Neither a yes nor a no came. */
export const UNKNOWN = "No answer from the bot, so it may not have arrived. Trying again can't send it twice.";

/**
 * Why something was not sent. Only the bot's own no is sure. After a timeout,
 * a crash in the bot or a proxy in between it can have arrived all the same.
 */
export function whyNotSent(error: unknown): string {
  if (error instanceof Unsendable) return error.message;
  if (error instanceof Refused) {
    if (error.code === "unauthorized") return "This device was not connected any more.";
    if (error.said !== null && error.code !== null && error.code !== "internal") return error.said;
  }
  return UNKNOWN;
}

/** For what is asked from a page and has no place in the outbox. */
export function whyNot(error: unknown): string {
  if (error instanceof Unsendable) return error.message;
  return (error instanceof Refused && error.said) || "The bot could not be reached. Is Tailscale on?";
}
