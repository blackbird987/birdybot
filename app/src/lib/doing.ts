import type { AnswerAction, HoldChoice, ItemAction, SessionAction } from "../../contract";

/*
 * The words of everything a button here can have done. The bot only says what
 * can be done now, by name.
 */

export interface Words {
  /** On the button. */
  label: string;
  /** The one thing to do about it, when it is one of several. */
  first?: true;
  /** While it is being asked. */
  asking: string;
  /** Once the bot has taken it, until it says itself what came of it. */
  going: string;
  /** For once it is not on the page any more. About a session, its title goes in front. */
  done?: string;
  /** The session gets to work with it. */
  works?: true;
  /** For what can't be taken back, or reaches outside: the second question. */
  confirm?: Question;
}

export interface Question {
  title: string;
  /** What it does. Left out where the card itself has to say it. */
  text?: string;
  yes: string;
  /** On the way back, where "Cancel" could be read as the thing itself. */
  no?: string;
}

export const SESSION: { readonly [action in SessionAction]: Words } = {
  merge: { label: "Merge", first: true, asking: "Asking to merge", going: "Merging" },
  discard: {
    label: "Discard",
    asking: "Asking to discard",
    going: "Discarding",
    confirm: { title: "Discard this work?", yes: "Discard the work" },
  },
  stop: {
    label: "Stop",
    asking: "Asking to stop",
    going: "Stopping",
    confirm: { title: "Stop this run? It ends where it is now.", yes: "Stop the run" },
  },
  start_now: { label: "Start now", first: true, asking: "Asking to start", going: "Starting", done: "goes on now", works: true },
  stop_waiting: {
    label: "Stop waiting",
    asking: "Asking to stop waiting",
    going: "Stopping",
    done: "does not wait any more",
    confirm: {
      title: "Stop waiting?",
      text: "This session will not go on by itself any more. A job it waits for is not stopped.",
      yes: "Stop waiting",
    },
  },
  queue: { label: "After the limit", asking: "Asking to wait", going: "Putting it off", done: "starts after the limit" },
  retry: { label: "Try again", first: true, asking: "Asking to try again", going: "Trying again", done: "tries again", works: true },
  continue: { label: "Continue", first: true, asking: "Asking to continue", going: "Going on", done: "goes on", works: true },
  resume: {
    label: "Continue with the results",
    first: true,
    asking: "Asking to continue",
    going: "Going on",
    done: "goes on with the results",
    works: true,
  },
  resolve: {
    label: "Resolve with Claude",
    first: true,
    asking: "Asking to resolve it",
    going: "Resolving it",
    done: "resolves its merge",
    works: true,
  },
  close: { label: "Close this session", asking: "Asking to close", going: "Closing" },
  send_now: { label: "Send now", asking: "Asking to send it now", going: "Making room for it" },
  cancel_waiting: { label: "Cancel", asking: "Asking to cancel", going: "Cancelled" },
  build_and_ship: {
    label: "Build & ship",
    asking: "Asking to build it",
    going: "Getting to work",
    done: "builds and ships it",
    works: true,
  },
  tldr: { label: "Short version", asking: "Asking for a short version", going: "A short version comes below" },
  where: { label: "Where are we?", asking: "Asking where we are", going: "The answer comes below" },
  fresh_start: {
    label: "Start fresh with a summary",
    asking: "Asking for a summary",
    going: "The summary comes below",
  },
  fresh_back: { label: "Go on in the old one", asking: "Asking to go back", going: "Going back" },
  continue_anyway: {
    label: "Continue anyway",
    first: true,
    asking: "Asking to continue",
    going: "Going on",
    done: "goes on",
    works: true,
  },
  missed: { label: "This got past everything", asking: "Noting it", going: "Noted" },
  missed_meaning: { label: "Not what I meant", asking: "Noting it", going: "Noted" },
  missed_narrow: { label: "Too narrow", asking: "Noting it", going: "Noted" },
  missed_bug: { label: "Bug", asking: "Noting it", going: "Noted" },
  branch: { label: "New session from here", asking: "Asking for a new session", going: "Making a new session" },
};

/** The kinds of a miss, as the bot writes them down. */
export const MISS_KINDS: { readonly [kind: string]: Exclude<AnswerAction, "missed"> } = {
  not_what_i_meant: "missed_meaning",
  too_narrow: "missed_narrow",
  bug: "missed_bug",
};

/** Opens a field for it, so nothing is said while it is done. */
export const RENAME: Words = { label: "Rename", asking: "", going: "" };

/** Opens a field too, for a message that waits. */
export const CHANGE: Words = { label: "Change", asking: "", going: "" };

/** Only for the owner's own lists. The bot does not offer them one by one, they can always be done. */
export const MARK = {
  pin: { label: "Pin", asking: "Pinning", going: "Pinned" },
  unpin: { label: "Unpin", asking: "Unpinning", going: "Not pinned any more" },
} satisfies { [action: string]: Words };

/** The same two for a start that is held: it has not begun, so there is nothing that would run on. */
export const HELD_START = {
  start_now: { ...SESSION.start_now, label: "Run now" },
  stop_waiting: {
    label: "Cancel it",
    asking: "Asking to cancel",
    going: "Cancelling",
    done: "does not start",
    confirm: { title: "Cancel this?", text: "It will not start. What was asked stays in the session.", yes: "Cancel it", no: "Keep it" },
  },
} satisfies { [action in "start_now" | "stop_waiting"]: Words };

/** What some of them are called on a button in Discord. */
const OTHER_NAMES: { readonly [name: string]: SessionAction } = {
  kill: "stop",
  continue_autopilot: "continue",
  resolve_merge: "resolve",
  recap_close: "close",
  steer: "send_now",
  cancel_pending: "cancel_waiting",
};

/** What was tapped, for a tap in the log that has no button on the page: "Stop waiting". */
export function tappedName(callback: string): string | null {
  const [name = ""] = callback.split(":");
  const kind = callback.split("|")[1] ?? "";
  if (name === "missed_kind") return Object.hasOwn(MISS_KINDS, kind) ? SESSION[MISS_KINDS[kind]!].label : null;
  const action = Object.hasOwn(OTHER_NAMES, name) ? OTHER_NAMES[name] : name;
  return Object.entries(SESSION).find(([known]) => known === action)?.[1].label ?? null;
}

/** What closing leaves undone, as a question. */
export const CLOSE_ANYWAY: Question = { title: "Close it all the same?", yes: "Close it" };

/** Closing one that started others. */
export const CLOSE_FAMILY: Question = { title: "Close this session?", yes: "Close it" };

export const ITEM: { readonly [action in ItemAction]: Words } = {
  allow: {
    label: "Allow",
    first: true,
    asking: "Asking to allow it",
    going: "Handing it over",
    done: "The project can use the key now",
    confirm: {
      title: "Let this project use the key?",
      text: "Its sessions can use the key from now on.",
      yes: "Allow the key",
    },
  },
  deny: { label: "Deny", asking: "Asking to deny it", going: "Denying it", done: "The project does not get the key" },
  approve: {
    label: "Approve the command",
    first: true,
    asking: "Asking to approve it",
    going: "Approving it",
    confirm: {
      title: "Approve this command?",
      text: "It runs on the bot's own machine at every deploy of this project, until it changes. Nothing runs yet.",
      yes: "Approve it",
    },
  },
  deploy: {
    label: "Deploy",
    first: true,
    asking: "Asking to deploy",
    going: "Deploying",
    confirm: { title: "Deploy now?", text: "This runs the command above.", yes: "Deploy" },
  },
  apply: {
    label: "Update the bot",
    first: true,
    asking: "Asking to update",
    going: "Updating",
    confirm: {
      title: "Update the bot now?",
      text: "It takes in the changes above and restarts. What works now finishes first.",
      yes: "Update the bot",
    },
  },
  later: { label: "Later", asking: "Asking to wait", going: "Putting it off", done: "The update comes back tomorrow" },
  run: {
    label: "Run once",
    first: true,
    asking: "Asking to run it",
    going: "Checking and running it",
    confirm: {
      title: "Answer the other machine?",
      text: "A session that can only read looks this up in the project, and its answer goes to that machine.",
      yes: "Run it once",
    },
  },
  decline: { label: "Decline", asking: "Asking to decline it", going: "Declining it", done: "The other machine gets no answer" },
  run_again: { label: "Run again", first: true, asking: "Asking to run it", going: "It runs again" },
  got_it: { label: "Got it", asking: "Asking to clear it", going: "Clearing it" },
};

/** What a held message can be. */
export const HOLD: { readonly [choice in HoldChoice]: string } = {
  secret: "It is a secret",
  not_secret: "Not a secret",
  private_key: "It is a private key",
};
