/** What the server answers. Times are unix seconds, ids are strings. */

import type { PictureInfo, ThreadEvent } from "./events";

/**
 * Something that waits on the owner. `kind` is one of `WAITING_KINDS` in
 * `src/lib/waiting.ts`. An unknown one is legal and gets a neutral row.
 */
export interface WaitingItem {
  kind: string;
  /** Stable, for lists and dedup. */
  key: string;
  repo: string | null;
  /** The thread it lives in. Null for things that have none. */
  thread_id: string | null;
  title: string;
  detail: string;
  since: number | null;
  /**
   * When it came back after the owner had put it off. Its age counts from then.
   * Null when it was not put off, or is no longer.
   */
  back_at: number | null;
  /** Its repo is hidden. */
  hidden: boolean;
  /** Goes back when its session is closed from a list, see `ToClose`. Null where there is no session. */
  target: string | null;
  /**
   * What can be done about it from here. Only for what is not a session: what can
   * be done to one is in its `ThreadActions`.
   */
  actions: ItemAction[];
  /** What the owner has to see before they choose one. */
  about: ItemFact[];
  /** Of the command in `about` and its folder. Goes back with the action, so nothing else is approved. */
  stamp: string | null;
  /** It is being done, wherever that was started. */
  busy: boolean;
  /**
   * Where it belongs, for what has no `thread_id` and still has a place. `id` is of
   * the thread, the name of the project or a `ClaudeAccount`, and empty for `devices`.
   * Null when it has none.
   */
  opens: { to: "thread" | "repo" | "devices" | "accounts"; id: string } | null;
  /** How often it happened since `since`. */
  count: number;
}

/** Something that waits for the owner without being a session. */
export type ItemAction = "allow" | "deny" | "approve" | "deploy" | "apply" | "later" | "run" | "decline" | "got_it" | "run_again";

export interface ItemFact {
  what: "key" | "project" | "reason" | "command" | "folder" | "changes" | "last_try" | "commits" | "question" | "working";
  /**
   * At least one, in the words of whoever wrote it. A `command` of only `self`
   * means that the bot restarts itself. `folder` is only there when it is not the
   * project's own, and `working` names the sessions a deploy does not wait for.
   */
  lines: string[];
}

/** How something from this app ended, when nothing else shows it any more. */
export interface Outcome {
  /** The `key` of the `WaitingItem` it was. */
  key: string;
  repo: string | null;
  title: string;
  text: string;
  ok: boolean;
  at: number;
}

/** Put off by the owner. It comes back by itself, sooner when something new happens. */
export interface SnoozedItem extends WaitingItem {
  until: number;
  /** Or sooner: when the inbox is short. `until` is the latest then. */
  when_short: boolean;
}

/**
 * A session that goes on by itself: nothing works on it now, and nothing asks
 * for the owner. The app calls this "Waiting". It is the state `resting`, and
 * not `waiting`, which is the opposite: that one needs the owner.
 */
export interface RestingItem {
  /** What an action on it is about, see `ThreadActions.can`. */
  id: string;
  thread_id: string;
  repo: string;
  title: string;
  /**
   * What it waits for: a time it set itself (`wake`), a job it watches, the
   * usage limit, the weekly brake, a restart of the bot, or helpers it started.
   */
  why: "wake" | "watch" | "usage" | "brake" | "restart" | "others";
  /** One line: why it waits, the name of the job, or what it is going to do. */
  what: string;
  since: number;
  /** When it goes on. Null when nobody can say. */
  until: number | null;
  /**
   * For `others`: how many of them are not done.
   * @asType integer
   */
  count: number;
  /** What the owner can do about it now. */
  can: ("start_now" | "stop_waiting")[];
}

/** One model's own weekly limit. */
export interface ScopedUsage {
  name: string;
  pct: number | null;
  resets_at: number | null;
}

export interface Usage {
  label: string;
  /** Without `ok` there are no fresh figures. */
  state: "ok" | "signed_out" | "expired" | "error";
  session_pct: number | null;
  session_resets_at: number | null;
  week_pct: number | null;
  week_resets_at: number | null;
  scoped: ScopedUsage[];
  fetched_at: number | null;
  /** An older reading, because the last one failed. */
  stale: boolean;
  /** How much of the week was over at that reading, in percent. */
  week_gone: number | null;
  /** Where the week goes at this pace, in words. Null when that is not known. */
  forecast: string | null;
}

export interface RepoSummary {
  name: string;
  description: string;
  hidden: boolean;
  /**
   * Live sessions in this repo, those of another repo's family too.
   * @asType integer
   */
  running: number;
  /**
   * What needs the owner here. A session that only answered is not in this count.
   * @asType integer
   */
  waiting: number;
  last_activity_at: number | null;
}

/** A run that is going right now, or waits for its place in the runner. */
export interface LiveSession {
  instance_id: string;
  thread_id: string;
  repo: string;
  title: string;
  /** What it is working on, one line. */
  headline: string;
  /** What it does at this moment: a file, a command. */
  activity: string;
  /** For a queued one: when it was asked for. */
  started_at: number;
  context_pct: number | null;
  state: "queued" | "running" | "stalled";
}

export type ThreadState =
  | "queued"
  | "running"
  /** It needs an answer or a decision from the owner. */
  | "waiting"
  /** It answered, and nothing in it needs an answer: the next word is the owner's. */
  | "your_turn"
  /** One of the two above, and the owner put it off until later. */
  | "snoozed"
  /** It goes on by itself, see `RestingItem`. Shown as "Waiting". */
  | "resting"
  | "completed"
  | "failed"
  | "killed"
  | "closed"
  /** Nothing is on record about any run in it. Not the same as completed. */
  | "unknown";

/**
 * Which spawn wave of its parent, counted from 1.
 * @asType integer
 */
export type Round = number;

/** The thread another one came from. */
export interface ParentLink {
  thread_id: string;
  title: string;
  repo: string;
  /** `spawn`: the parent started it as a helper. `branch`: split off by the owner. */
  link: "spawn" | "branch";
  /** Null for a branch. */
  round: Round | null;
}

export interface ThreadSummary {
  id: string;
  title: string;
  repo: string;
  state: ThreadState;
  /** The last thing said, one line of plain text. */
  last_line: string;
  last_activity_at: number;
  /** The owner keeps it at hand: it never moves to the archive. */
  pinned: boolean;
  /** Since when. The one pinned first goes on top. */
  pinned_at: number | null;
  /** Goes back when it is closed from a list, see `ToClose`. */
  target: string;
  parent: ParentLink | null;
}

/** Done members that are only counted. */
export interface FamilyDone {
  /** Null for a branch, and for what another member started. */
  round: Round | null;
  repo: string;
  /** @asType integer */
  count: number;
}

/**
 * A thread and everything that came from it, also what a member split off.
 * The biggest real one has almost 300 members, so `active` holds only those
 * that are not done, and the rest is counted until somebody asks for it.
 */
export interface FamilySummary {
  /** The thread it all came from. The family has its name. */
  parent: ThreadSummary;
  /** Members by state, without the parent. An unknown one counts as done. */
  counts: {
    /**
     * Queued ones too.
     * @asType integer
     */
    running: number;
    /** @asType integer */
    resting: number;
    /** @asType integer */
    needs_you: number;
    /** @asType integer */
    your_turn: number;
    /** @asType integer */
    failed: number;
    /** @asType integer */
    snoozed: number;
    /** @asType integer */
    done: number;
  };
  /** Every member that is not done, failed and resting ones too. */
  active: ThreadSummary[];
  done: FamilyDone[];
}

/** With `round` only the members of that wave, null for those without one. */
export interface FamilyRequest {
  round?: Round | null;
  cursor?: string | null;
}

/** Done members of one family, newest first. */
export interface FamilyPage {
  members: ThreadSummary[];
  /** Send it back for the next page. Null on the last one. */
  cursor: string | null;
}

/** What is going on now, on the home screen and on a project's page. */
export interface ActiveSessions {
  /** The groups are made as of this moment, see `src/lib/sessions.ts`. */
  generated_at: number;
  /** Only what still asks. An older one has its mark in the archive. */
  waiting: WaitingItem[];
  running: LiveSession[];
  /** One for each thread that rests. */
  resting: RestingItem[];
  /** The first to come back first. None of these is in `waiting`. */
  snoozed: SnoozedItem[];
  /** Families with a member, or a parent, that is in one of the four above, and those whose parent is pinned. */
  families: FamilySummary[];
  /** The last ones of a quarter of an hour, newest first. */
  outcomes: Outcome[];
  /** Since when Discord can't be reached, once that takes a minute. An older bot doesn't say. */
  discord_away_since?: number | null;
}

export interface HomeResponse extends ActiveSessions {
  /** How many entries its inbox has, a family once. The bot counts them itself for `when_short`. */
  inbox: number;
  /**
   * All that stands in the inbox, session by session, and the notices. The id of a thread, the key of
   * a notice, or `deploy:` with its project, which has one that waits whatever was merged since. It is
   * the tag of a ping, so what is not in here is dealt with. A bot from before the pings has no list.
   */
  inbox_places: string[];
  /** Every session the owner pinned, whatever goes on in it, the one pinned first on top. */
  pinned: ThreadSummary[];
  usage: Usage[];
  repos: RepoSummary[];
  /** What a new session starts with, in any project. */
  settings: Settings;
  /** Whether the bot can write out voice clips. */
  voice: boolean;
  /** The files that can go with a message. A bot from before files has no list. */
  files: FileKind[];
}

/** One sort of file. What is in it decides in the end: the bot looks at that when it has it. */
export interface FileKind {
  /** In a few words, like "text file". */
  name: string;
  /** What its name ends with, in small letters and with the dot. */
  endings: string[];
  /**
   * How many bytes one can have.
   * @asType integer
   */
  most: number;
}

export interface ArchiveEntry {
  thread: ThreadSummary;
  /** Set when the thread is the parent of a family that is done. */
  family: FamilySummary | null;
}

/** Newest first. */
export interface ArchivePage {
  entries: ArchiveEntry[];
  /** Send it back for the next page. Null on the last one. */
  cursor: string | null;
}

/**
 * A project that is opened on Home: the newest sessions in it, and everything
 * else that is active. Without the pinned ones, those come with Home itself.
 */
export interface LatestResponse {
  /** Newest first, by what happened in them last. */
  threads: ThreadSummary[];
}

/**
 * The way into one page a session made, from
 * `POST threads/{id}/events/{event}/pages/{at}/ticket` (`at` counts from 0 in the
 * `files` of that event).
 */
export interface PageTicket {
  /** From the root of the bot. Good for one load, by a frame of this app and within a minute. */
  address: string;
  /**
   * What the page comes with: its scripts, or none because this `browser` can't keep
   * them in, or because a `session` like the one that made it gets none.
   */
  scripts: "on" | "browser" | "session";
}

/** A branch with work in it, or one that was merged. */
export interface BranchEntry {
  name: string;
  title: string;
  state: "open" | "merged";
  thread_id: string | null;
  /** The last commit, or the merge. */
  at: number;
}

/**
 * One project. `families` holds those whose parent lives here, with their
 * members in other projects. A member of a family from elsewhere is a session
 * like any other, and its `parent` says where it came from.
 */
/** How a project goes out, whenever the owner wants it. */
export interface ProjectDeploy {
  /**
   * What can be done about it now, with the command. Null when a deploy waits, for
   * then it is offered in `waiting` and only there, and for the bot's own project.
   */
  item: WaitingItem | null;
  /** This is the bot itself. It is not restarted from here. */
  bot: boolean;
  /** What the project calls it: "Deploy", "Restart". */
  label: string;
  /** How the last one went, for a day. */
  last: {
    ok: boolean;
    /** What went wrong. Empty when nothing did. */
    text: string;
    /** The end of what the command said. */
    output: string[];
    at: number;
  } | null;
}

export interface RepoResponse extends ActiveSessions {
  repo: RepoSummary;
  /**
   * The threads behind the four lists above, and those that are pinned.
   * Members of a family in `families` are inside that family and not in here.
   */
  threads: ThreadSummary[];
  /**
   * Everything that is not active. Nothing is ever deleted from it. Members of
   * a family from this project are inside that family and not listed here.
   */
  archive: ArchivePage & {
    /** @asType integer */
    count: number;
  };
  /** Newest first. */
  branches: BranchEntry[];
  /** Null when the bot has no command for it. */
  deploy: ProjectDeploy | null;
  /** What the Live page of this project holds. Null when it puts out nothing. */
  live_page: {
    /** @asType integer */
    cards: number;
    /**
     * What is wrong with its files as a whole. A card that is old or could not
     * be read is not counted: that takes reading them.
     * @asType integer
     */
    problems: number;
  } | null;
  /** What a new session here starts with. Null when none can be started. */
  settings: Settings | null;
  /** What can be set about the project itself. Null when the bot does not have it any more. */
  about: ProjectAbout | null;
  /** Whether the bot can write out voice clips. */
  voice: boolean;
  /** The files that can go with a message. A bot from before files has no list. */
  files: FileKind[];
}

/**
 * Newer than `after`, older than `before`, what is on both sides of `around`, or with
 * none of these the newest page.
 */
export type ThreadRequest = (
  | { after: number }
  | { before: number }
  | { around: number }
  | { after?: never; before?: never; around?: never }
) & {
  /**
   * The page is not on the screen, or it is a piece of the conversation away from its end.
   * So nothing in it was seen, and `later` comes with it.
   */
  apart?: boolean;
  /**
   * @asType integer
   * @minimum 1
   */
  limit?: number;
};

/** What a setting can be put on. The name is the bot's own, and nothing to look up. */
export interface SettingChoice {
  value: string;
  name: string;
}

export interface Setting {
  /** What this session has of its own. Null: it follows the default. */
  own: string | null;
  /** Null when there is no one answer: the bot picks a model for what it does. */
  default: string | null;
  /** In the order to show them. Of models only those the bot has seen. */
  choices: SettingChoice[];
}

/** How a session works. What counts is its own, or else the default. */
export interface Settings {
  mode: Setting;
  effort: Setting;
  model: Setting;
}

/** Null goes back to the default, and what is left out stays as it is. */
export interface ChosenSettings {
  mode?: string | null;
  effort?: string | null;
  model?: string | null;
}

/** A branch with finished work in it, that can be merged or thrown away now. */
export interface BranchAction {
  /** Goes back with the tap. It is not always the run that ended last. */
  instance_id: string;
  name: string;
  /** The branch it goes into. */
  into: string | null;
  /** A merge or discard of it is going on, wherever that was started. */
  busy: boolean;
}

/**
 * What can be done in a thread now. The server works it out from the state of
 * the bot. The buttons on older messages say nothing about it.
 */
export interface ThreadActions {
  /** The run to stop. */
  stop: string | null;
  branch: BranchAction | null;
  /** Null when nothing here waits for the owner, so there is nothing to put off. */
  later: LaterAction | null;
  /** The rest, each with what it is about. Send that back with it. */
  can: { [action in MoreAction]?: string };
  /** What closing it would leave undone. */
  open: string[];
  /** The finished sessions it started, the newest first. They can be closed in the same request. */
  started: StartedSession[];
  /** The answers a new session can go on from: `message_id` of the event to the target. */
  answers: { [message_id: string]: string };
  /**
   * The runs that can be marked as "this got past everything", by the
   * `instance_id` of the answer. Null: not marked, and `missed` marks it, with
   * the run as its target. A mark that has no `kind` can be given one, with the
   * `id` of the mark as the target. A bot from before this leaves it out.
   */
  missed?: { [instance_id: string]: Miss | null };
}

/** The mark on work that got past everything. */
export interface Miss {
  id: string;
  /** What kind of miss it was. Null when nobody said. */
  kind: string | null;
}

/** One to close along with the session that started it. */
export interface StartedSession {
  thread: string;
  /** Send this back with it. */
  target: string;
  title: string;
  repo: string;
}

/**
 * `start_now`, `stop_waiting`: a wake, a job it watches, or a start that is held.
 * `queue`: such a start, after the limit. `continue`: a chain that paused.
 * `resume`: a parent whose helpers are done. `resolve`: a merge that failed.
 * `branch`: a new session that knows all of this one, and leaves it alone.
 * `where`: the session says what is done, what still comes and what waits for the owner.
 * `fresh_start`: the session writes a summary, and the next message starts a new
 * conversation with it. `fresh_back`: that message goes on in the old one after all.
 * The next three are about the run they name, the last answer: `build_and_ship`
 * has its plan built and merged, `tldr` writes a short version of a long one,
 * and `continue_anyway` has a chain go past the check that stopped it. That one
 * comes in place of `continue`.
 */
export type MoreAction =
  | "start_now" | "stop_waiting" | "queue" | "retry" | "continue" | "resume" | "resolve" | "close" | "branch"
  | "build_and_ship" | "tldr" | "where" | "fresh_start" | "fresh_back" | "continue_anyway";

/** What `ThreadActions.missed` offers about one answer. */
export type AnswerAction = "missed" | "missed_meaning" | "missed_narrow" | "missed_bug";

/** To put a session off, or to have it back. */
export interface LaterAction {
  /** Until when it is put off. Null when it is not. */
  until: number | null;
  /** Or sooner: when the inbox is short. */
  when_short: boolean;
}

/**
 * A message that waits until the session is done with what it does now. Never one
 * that waits for a usage limit, the brake or a restart: those are in `resting`.
 */
export interface WaitingMessage {
  /** Goes back with everything that is done to it. */
  id: string;
  /**
   * Goes back with a change, so that nobody changes words they have not seen.
   * @asType integer
   */
  revision: number;
  since: number;
  /** What the person said, and nothing the bot added to it. Empty for files alone, a button or something of the bot's own. */
  text: string;
  /** It is a press on this button in Discord, by the name in the tap events. */
  button: string | null;
  attachments: AttachmentInfo[];
  /** Who sent it, when that was not the owner. */
  by: string | null;
  /** The id this app sent it under. */
  client_id: string | null;
  /** Its event in the log is about this message. Left out by a bot from before this field. */
  message_id?: string | null;
  /** `next`: it was sent now and goes when what runs has stopped. `changing`: it stays until its new words are in. */
  state: "waiting" | "next" | "changing";
  can: ("send_now" | "cancel_waiting" | "change")[];
}

export interface AttachmentInfo {
  name: string;
  /** @asType integer */
  size: number | null;
  /** `picture`, `voice` or `file`. Another one is legal and shown as a file. */
  kind: string;
}

/** Whether a new message may stop what the session does now. */
export interface InterruptOffer {
  allowed: boolean;
  /** When it may not: why, in words for the owner. */
  why: string | null;
  /** When it may: what ends with it, a sentence each. */
  lost: string[];
}

export interface ThreadResponse {
  thread: ThreadSummary;
  /** Oldest first, with the gaps that fall inside the page's id range. */
  events: ThreadEvent[];
  /** Send this as `after` next time. It moves on even when no event was new. */
  next_after: number;
  has_more: boolean;
  has_earlier: boolean;
  /** The newest id in the whole log. */
  latest_id: number;
  /**
   * When recording started, if this thread began before that. Null when the log
   * has the whole thread.
   */
  log_started_at: number | null;
  /** As in `ActiveSessions`. */
  discord_away_since?: number | null;
  live: LiveSession | null;
  /**
   * What it waits for by itself. Also there when that is late, or when only the
   * owner can end it, so that it can still be started or stopped here.
   */
  resting: RestingItem | null;
  /** What it waits for the owner with. Also when that is put off or old, and never while it runs. */
  item: WaitingItem | null;
  actions: ThreadActions;
  /** The family it is in, as the parent or as a member. */
  family: FamilySummary | null;
  /** What it is set to from its next turn on. */
  settings: Settings;
  /** The next one to go first. */
  waiting: WaitingMessage[];
  /** Null when nothing has the session, so a message goes right away. */
  interrupt: InterruptOffer | null;
  /** Whether its project has a Live page. */
  live_page: boolean;
  /** Whether the bot can write out voice clips. */
  voice: boolean;
  /** The files that can go with a message. A bot from before files has no list. */
  files: FileKind[];
  /**
   * What the other threads are called that the texts in `events` name, by id: as
   * a number, or the way Discord links to one. A bot from before this leaves it out.
   */
  linked?: { [thread: string]: string };
  /** Null when there is none, or while something runs. A bot from before this leaves it out. */
  suggested?: SuggestedReply | null;
  /** Null when there is room, or while something runs. A bot from before this leaves it out. */
  full?: FullConversation | null;
  /** The event the page is around. Not there: the bot does not know how, and this is the newest page. */
  around?: number;
  /**
   * What came after this page and changes something on it, oldest first. Only with `apart`
   * or `around`. An event that is only in here is not at this place in the conversation.
   */
  later?: ThreadEvent[];
  /** The first page from before the log is on this machine. Not there: unknown, or there is none. */
  older_here?: boolean;
}

/** A conversation that is nearly full, so that it is summarized by itself soon. */
export interface FullConversation {
  /** Where the next message goes: on in this one, or to a new one with the summary. */
  next: "old" | "fresh";
  /** Why it can't start fresh now. */
  why_not: string | null;
}

/** A reply the last answer suggests. It is only shown: nothing sends it but the owner. */
export interface SuggestedReply {
  id: string;
  /** One line. */
  text: string;
}

/**
 * One message from before the bot kept a log, read from Discord on demand. The
 * log never holds one of these, so nothing is there twice.
 */
export interface OlderMessage {
  id: string;
  /** Unix seconds. */
  at: number;
  /** `session`: an answer. `bot`: the rest of what the bot wrote. */
  from: "owner" | "guest" | "session" | "bot";
  /** Unformatted markdown. Can be empty when there are pictures. */
  text: string;
  /** A picture itself is at `threads/{id}/older/{message}/{at}`. */
  pictures: PictureInfo[];
}

/** The ids of messages. With none of these the last page from before the log. */
export type OlderRequest =
  | { before: string }
  | { after: string }
  | { around: string }
  | { before?: never; after?: never; around?: never };

/** `threads/{id}/older`: what was said before the log, a page at a time from the end. */
export interface OlderResponse {
  /** Oldest first. */
  messages: OlderMessage[];
  /** Send this as `before` for the page before this one. Null when that was all. */
  cursor: string | null;
  /** The message the page is around. Not there: the bot does not know how, and this is the newest page. */
  around?: string;
  /**
   * With `around` and `after`: send this as `after` for the page after this one. Null when
   * the log begins here. A page can be empty and still have one.
   */
  after?: string | null;
  /** Something can be missing after these: nobody could be asked. */
  hole?: boolean;
}

/** @asType integer */
export type WholeNumber = number;

/** Always drawn as an icon with words, never as colour alone. */
export type LiveTone = "ok" | "problem" | "off";

export interface LiveStats {
  kind: "stats";
  title: string | null;
  /** 1 to 12. One on its own is the headline of its card. */
  stats: { value: string; label: string; tone: LiveTone | null }[];
}

export interface LiveChart {
  kind: "chart";
  title: string | null;
  form: "bars" | "line";
  /** In order. Null is a gap: nothing was measured, which is not zero. */
  points: { label: string; value: number | null }[];
  /** Goes around every number, like "$" or "%". Empty for none. */
  prefix: string;
  suffix: string;
  /** Digits behind the decimal point. Null leaves it to the app. */
  decimals: WholeNumber | null;
  caption: string | null;
}

export interface LiveRow {
  /** Chosen by the project, and free text: encode it in an address. */
  id: string;
  title: string;
  tag: string | null;
  text: string | null;
  value: string | null;
  at: number | null;
  tone: LiveTone | null;
  /** Whether `GET repos/{name}/live/{card}/{row}` has more about it. */
  has_detail: boolean;
}

export interface LiveList {
  kind: "list";
  title: string | null;
  rows: LiveRow[];
  /** How many there are, when that is more than the rows given here. */
  total: WholeNumber | null;
  /** What to say when there are no rows. */
  empty: string | null;
}

export interface LiveStatus {
  kind: "status";
  title: string | null;
  word: string;
  tone: LiveTone;
  text: string | null;
  /** Since when. */
  at: number | null;
}

export interface LiveText {
  kind: "text";
  title: string | null;
  text: string;
}

export interface LiveLink {
  kind: "link";
  title: string | null;
  label: string;
  /** http or https. */
  url: string;
}

/** A kind the server does not know. The rest of the card is still good. */
export interface LiveUnknown {
  kind: "unknown";
  name: string;
}

/**
 * What a project's results are made of. A new kind needs an entry in `KINDS` of
 * bot/live_page.py, a type here, a component in `BLOCKS` and a part of
 * docs/live-page-guide.md.
 */
export type LiveBlock = LiveStats | LiveChart | LiveList | LiveStatus | LiveText | LiveLink | LiveUnknown;

export interface LiveCardHead {
  /** The name of its file, without the ending. */
  name: string;
  title: string;
  /** The moment the data is from. Null when the card could not be read. */
  updated_at: number | null;
  /** Seconds between two updates. Null for something that was made once. */
  every: number | null;
  /** What the figures cover, like "7 days". */
  scope: string | null;
  /** What could not be read. The blocks are what is left, and often there are none. */
  problem: string | null;
  /** It should have been updated since. The server's clock decides. */
  stale: boolean;
}

export interface LiveCard extends LiveCardHead {
  blocks: LiveBlock[];
}

/** What a project puts out: its results, not how its jobs are doing. */
export interface LivePageResponse {
  generated_at: number;
  /** About the page as a whole, like more cards than fit. */
  problems: string[];
  cards: LiveCard[];
}

/** One row of a list, with what the project has to say about it. */
export interface LiveRowResponse {
  generated_at: number;
  card: LiveCardHead;
  row: LiveRow;
  detail: LiveBlock[];
}

/** What a device sends to get in: a code from one that is in already or from `/app pair`, good for one use. */
export interface PairRequest {
  code: string;
  /** What to call this device in the list, like "iPhone". */
  name?: string;
}

/** The answer comes once. The server keeps only a hash of the token. */
export interface PairResponse {
  token: string;
  name: string;
}

/** What a device wants notifications about: everything that comes into the Inbox, or only what asks something. */
export type Pings = "all" | "asks";

/** A device that is let in. Nothing in here can let another one in. */
export interface KnownDevice {
  /** @pattern ^[0-9a-f]{16}$ */
  id: string;
  name: string;
  created_at: number;
  last_seen_at: number;
  /** The one that asks. */
  this: boolean;
  /** What the device that made its code was called. Null for a code from Discord or from the bot's PC. */
  added_by: string | null;
  /** The ids of those that came in through it, and through those. */
  added: string[];
  /** Whether the bot knows where to send its notifications. Not where: that is a secret. */
  push: boolean;
  /** What about, now or the next time they are on. */
  pings: Pings;
}

/** The Android app the bot has to give away, at `shells/own-app.apk`. */
export interface AndroidApp {
  version: string;
  bytes: number;
}

export interface DevicesResponse {
  devices: KnownDevice[];
  android: AndroidApp | null;
}

/** A code that lets one more device in. `POST devices` makes it, and the one before it stops working. */
export interface CodeResponse {
  code: string;
  /** The pairing page with the code in it, at the address other devices can best use. */
  link: string;
  /** When it stops working. */
  until: number;
  /** About the address, like that it has no https. Can have `code` in it. */
  note: string | null;
}

export interface ForgetRequest {
  /** Also every device in `KnownDevice.added`. */
  with_added: boolean;
}

export interface ForgetResponse {
  /** How many are no longer let in. */
  gone: number;
  /** The names of the schedules they made, which go on without them. */
  schedules: string[];
}

/**
 * What can be done about a Claude account: `check` looks again whether it works,
 * `retry` lets the next task try it, `wait` is quiet about it for a week, and
 * `sign_in` starts a `SignIn`.
 */
export type AccountAction = "check" | "retry" | "wait" | "sign_in";

/** What `GET settings` and everything set there answer: what is set for the whole bot. */
export interface BotSettings {
  usage: Usage[];
  /** What the weekly brake is about to do. */
  usage_note: string | null;
  quiet: QuietHours;
  /** Null when the bot is set up without one. */
  brake: Brake | null;
  /** Yours: the ones made here or in Discord. */
  schedules: OwnSchedule[];
  nudges: Nudge[];
  bot: BotSelf;
}

/** `HH:MM`, from 00:00 to 23:59. */
export interface QuietTimes {
  /** @pattern ^([01][0-9]|2[0-3]):[0-5][0-9]$ */
  start: string;
  /** Before `start` when it is on the next day. @pattern ^([01][0-9]|2[0-3]):[0-5][0-9]$ */
  end: string;
}

/** No pings then, and sessions decide for themselves what can be undone. */
export interface QuietHours {
  on: boolean;
  /** When they are off: the ones they come back with. */
  times: QuietTimes;
  /** Where those times are of, like `Europe/Amsterdam`. */
  zone: string;
  /** What the bot is set up with, when that is something else. */
  usual: QuietTimes | null;
  /** They hold now, until then. */
  until: number | null;
  /** They would hold now, but you did something in the last `away_min` minutes. */
  awake: boolean;
  away_min: number;
}

/** `POST settings/quiet`: `on` is with the last times, `usual` is what the bot is set up with. */
export type QuietRequest = { to: "on" | "off" | "usual" } | QuietTimes;

/** The last part of the week is kept for you: what starts by itself waits then. */
export interface Brake {
  /** In percent. 0 keeps nothing. */
  kept: number;
  amounts: number[];
  /** `open`: the week is not that far. `last_hours`: it starts again soon, so what is left may be used. */
  standing: "holding" | "off" | "open" | "no_reading" | "last_hours";
  /** Of one that holds. */
  lifts_at: number | null;
  /** What it holds now, like `2 sessions`. */
  waits: string[];
  off_until: number | null;
  /** When the week starts again was not known, so `off_until` is a week after the tap. */
  off_guess: boolean;
}

/** `POST settings/brake`: how much is kept, or off until the week starts again. Setting how much ends an off. */
export type BrakeRequest = { to: "on" | "off" } | { kept: number };

export type Weekday = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";

/** By the clock in `QuietHours.zone`. No `days` is every day. */
export interface AtTime {
  /** @pattern ^([01][0-9]|2[0-3]):[0-5][0-9]$ */
  at: string;
  days: Weekday[];
}

export interface EverySecs {
  /** Whole hours for one that is made here, a week at most. */
  every_secs: number;
}

export interface OnceAt {
  /** `YYYY-MM-DDTHH:MM`, by the clock in `QuietHours.zone`. */
  once: string;
}

export type ScheduleWhen = AtTime | EverySecs | OnceAt;

export interface ScheduleRun {
  at: number;
  /** `cut`: the bot stopped halfway. Null when it ran and nothing was written down about it. */
  how: "ok" | "failed" | "cut" | null;
  /** The start of what it answered, or why it failed. Can be empty. */
  said: string;
  /** You asked for that run. */
  by_hand: boolean;
}

/** What you let the bot do by itself. */
export interface OwnSchedule {
  id: string;
  /** The first line of its text. */
  name: string;
  text: string;
  repo: string;
  /** Else it may only read. */
  change_files: boolean;
  when: ScheduleWhen;
  paused: boolean;
  running: boolean;
  /** It should have run, and waits for the weekly brake. */
  held: boolean;
  /** It is paused and its only moment has gone by, so going on takes a new one. */
  over: boolean;
  /** Null while it is paused. */
  next: number | null;
  last: ScheduleRun | null;
}

/** One out of a file on the bot's computer. It can only be seen here: every start puts it back. */
export interface Nudge {
  id: string;
  text: string;
  repo: string;
  every_secs: number;
  next: number | null;
}

/** `POST settings/schedules`. What looks like a key in the text is refused. */
export interface NewScheduleRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  repo: string;
  text: string;
  when: ScheduleWhen;
  change_files: boolean;
}

export type ScheduleAction = "pause" | "resume" | "run_now" | "delete";

/**
 * `POST settings/schedules/{id}`. `run_now` changes nothing about when it runs
 * next, and does nothing while it runs already.
 */
export interface ScheduleRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  action: ScheduleAction;
  /** With `resume`, for one that is `over`. */
  once?: string;
}

/** The bot itself: what runs, and starting it again. */
export interface BotSelf {
  version: string;
  since: number | null;
  /** What is merged and only runs after a restart. */
  newer: NewerVersion | null;
  /** One that was asked for, here or by a session, and has not happened yet. */
  restart: RestartWait | null;
  /** What goes on now, a line each. A restart waits for all of it. */
  works: string[];
  /** How many minutes a restart waits for that, at most. What works still is stopped then, and goes on after it. */
  longest_min: number;
  /** The same for a job in the background, which can't go on after it. */
  background_min: number;
}

export interface NewerVersion {
  /** Null when it has the number of the one that runs. */
  version: string | null;
  changes: string[];
}

/**
 * `put_off` waits for a quiet moment while everything goes on. `holding`: what
 * starts by itself waits too. `going`: it happens now. Nothing calls it off.
 */
export interface RestartWait {
  state: "put_off" | "holding" | "going";
  since: number;
  /** It goes ahead by then, unless a job in the background still needs longer. */
  until: number;
}

/** `POST settings/restart`: at a quiet moment. One that waits already is joined. */
export interface RestartRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
}

export interface ProjectAbout {
  /** The owner wrote the description. Else it is what the project says of itself. */
  by_hand: boolean;
  /** False for the project the bot itself runs from. */
  can_hide: boolean;
}

/** `GET projects/folders`: what a project can be made of. A folder goes by its id, never by where it is. */
export interface ProjectFolders {
  /** Where a new one can be made. Empty when the bot has no such place. */
  roots: PickRoot[];
  folders: PickFolder[];
  /** Whether a new one can go to GitHub too. */
  github: boolean;
}

export interface PickRoot {
  id: string;
  name: string;
}

export interface PickFolder {
  id: string;
  name: string;
  /** The id of the root it is in. */
  root: string;
  /** The project it is already. */
  project: string | null;
  changed_at: number;
}

/**
 * `POST projects`: a project of a folder that is there, by its `folder`, or of
 * a new one with its own name, by the `root` to make it in. Answered with
 * `similar` when the name looks like that of another project.
 */
export interface AddProjectRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  name: string;
  folder?: string;
  root?: string;
  /** A private repo there as well. Only with `root`. */
  github?: boolean;
  /** The owner saw that it looks like another one. */
  similar_ok?: boolean;
}

export interface AddProjectResponse {
  repo: string;
}

/** `POST repos/{name}/settings`, one of the two. An empty description is back to what the project says of itself. */
export type ProjectRequest = { hidden: boolean } | { description: string };

export interface ProjectResponse {
  done: true;
}

/** One of the Claude accounts the bot works with. */
export interface ClaudeAccount {
  /** @pattern ^[0-9a-f]{12}$ */
  id: string;
  /** What the bot calls it. Not its address. */
  label: string;
  /** `limit` waits for its plan and comes back by itself, `out` is not used until something is done. */
  state: "works" | "limit" | "out";
  /** Why it is out, as a part of a sentence. */
  text: string | null;
  /** Since when it is out. */
  since: number | null;
  /** When its limit is over. */
  until: number | null;
  /** When its login ends, as far as the bot knows. */
  ends: number | null;
  /** The owner said to wait with it, until then. */
  waits_until: number | null;
  can: AccountAction[];
}

/**
 * A login that goes on, or how the last one ended. `code` waits for the code that
 * the page at `link` shows. The app may keep neither: both open the account.
 */
export interface SignIn {
  /** @pattern ^[0-9a-f]{16}$ */
  id: string;
  /** Of the `ClaudeAccount`. */
  account: string;
  step: "starting" | "code" | "checking" | "saving" | "done" | "failed";
  /** Only in step `code`. */
  link: string | null;
  /** How it ended. Empty before that. */
  text: string;
  /** When it stops by itself. */
  until: number;
}

/** What `GET accounts` and everything done there answer. */
export interface AccountsResponse {
  accounts: ClaudeAccount[];
  sign_in: SignIn | null;
  /** Why nobody can sign in from the app with this bot. */
  why_not: string | null;
}

export interface AccountActionRequest {
  action: AccountAction;
}

/** `stale` when that login does not wait for a code. */
export interface SignInCodeRequest {
  code: string;
}

/** What a browser needs before it makes an address for notifications of this bot. */
export interface PushKeyResponse {
  /** A public key, as `PushManager.subscribe` takes it. */
  key: string;
}

/** Where the device that asks wants its notifications, as its browser made it. Nobody else may see this. */
export interface PushRequest {
  endpoint: string;
  p256dh: string;
  auth: string;
  /** Without it the device goes on getting what it got. */
  pings?: Pings;
}

export interface PushResponse {
  push: true;
}

/** `POST push/off`: no more notifications to the device that asks. */
export interface PushOffResponse {
  push: false;
}

/** One notification to the device that asks. */
export interface PushTestRequest {
  /** The address its browser has now. `stale` when the bot has another one, or none. */
  endpoint: string;
}

export interface PushTestResponse {
  /** The worker of the app notes under this id that it arrived. */
  id: string;
  /**
   * What the push service did with it. `taken` is not yet shown, `gone` is an
   * address that no longer works and that the bot has dropped. A new address
   * can get a 404 or 410 too early, so that is `refused` and the address stays.
   */
  outcome: "taken" | "gone" | "refused" | "unreachable";
  /** The number it answered with. Null when it did not answer. */
  status: number | null;
}

/** Something the owner says to a session, the same as typing it in Discord. */
export interface SayRequest {
  /**
   * Made by the app, once per message. The same id again is the same message,
   * so asking twice never starts two turns.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  text: string;
  /**
   * Stop what the session does now and go next. Not when `InterruptOffer` says it
   * may not: then the message waits, and the thread says why. In a form this is
   * the first part, `how`, as `{"interrupt": true}`.
   */
  interrupt?: boolean;
  /**
   * The `SuggestedReply` this was made from, by id. When that one does not stand any
   * more the message is refused as `stale`, because the owner has not seen what came
   * after it. Without this it goes. In a form it is part of `how`.
   */
  suggested?: string;
  /**
   * Remarks on pieces of one answer. `text` can be empty with these. In a form they are
   * part of `how`. When a piece does not stand in that answer any more, for example
   * because a key in it is known now, the message is refused as `stale`.
   */
  remarks?: {
    /**
     * The event of the answer.
     * @asType integer
     */
    answer: number;
    /**
     * In the order the session gets them.
     * @minItems 1
     * @maxItems 20
     */
    items: SentRemark[];
  };
}

/** What the owner says about one piece of an answer: typed, or in a clip of the form. */
export interface SentRemark {
  /** As it stands in the event's body. The bot keeps the first 600 characters, so one more is enough. */
  piece: string;
  text?: string;
  /**
   * The place among the clips of the form, from 0. Instead of `text`, and each clip once.
   * @asType integer
   */
  clip?: number;
}

/** New words for a `WaitingMessage`. They go through everything a new message goes through. */
export interface ChangeRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  text: string;
  /**
   * `WaitingMessage.revision`.
   * @asType integer
   */
  revision: number;
}

/** A tap on one of the answers of an open question. */
export interface PickRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  /** `Button.data`, starting with `choice:`. */
  button: string;
}

/** Everything that can be done to a session from here, besides talking to it. */
export type SessionAction = "merge" | "discard" | "stop" | MoreAction | AnswerAction | WaitingAction;

/** What `WaitingMessage.can` offers besides a change, with its `id` as the target. */
export type WaitingAction = "send_now" | "cancel_waiting";

/** What `ThreadActions` offers. Answered with a `StartResponse`: `branch` gives the new session. */
export interface ActionRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  action: SessionAction;
  /** What `ThreadActions` offered it for: a run, a wake, or what else it named. */
  target: string;
  /** For `branch` from an answer that is not the last: its `message_id`. */
  message_id?: string | null;
}

/** Closes sessions, one or several, as one tap that can be undone as one. */
export interface CloseRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  threads: ToClose[];
}

export interface ToClose {
  thread: string;
  /** What its `close` was offered for, or the `target` of its row. */
  target: string;
  /** The owner was told that its branch is still open. Without it such a session stays. */
  confirmed?: boolean;
}

export interface CloseResponse {
  closed: string[];
  /** Those that stay open, and why, in words for the owner. */
  stayed: { thread: string; title: string; why: string }[];
  /** Until when `UndoCloseRequest` takes it back. Null when nothing was closed, or that is over. */
  undo_until: number | null;
}

/** Takes back the close with this id: every session in it is as it was. */
export interface UndoCloseRequest {
  /**
   * Of the `CloseRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
}

export interface UndoCloseResponse {
  back: string[];
}

/** What a `WaitingItem` offers. */
export interface ItemActionRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  /** `WaitingItem.key`. */
  key: string;
  action: ItemAction;
  /** `WaitingItem.stamp`. */
  stamp?: string | null;
}

export type HoldChoice = "secret" | "not_secret" | "private_key";

/** What the bot asks about a message it holds. Never with any part of what it found. */
export interface HoldQuestion {
  hold: string;
  text: string;
  choices: HoldChoice[];
}

/** Answers it, at `sends/{id}/answer` with the id of the message. */
export interface HoldAnswerRequest {
  /**
   * Of this answer. Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  hold: string;
  choice: HoldChoice;
}

/** Puts a session off until later. It is not a message, and nothing is posted. */
export interface SnoozeRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  /** At most 14 days from now. Null: back in the inbox. */
  until: number | null;
}

/** Puts sessions off until later, one or several, as one tap. With null in `until` they are back in the inbox. */
export interface PutOffRequest extends SnoozeRequest {
  threads: string[];
  /** Until the inbox is short, one at a time. They wait 14 days at most, whatever `until` says. */
  when_short?: boolean;
}

export interface PutOffResponse {
  put: string[];
  /** The latest moment they come back. Null for those that are back. */
  until: number | null;
  /** Those that are not put off, and why, in words for the owner. */
  stayed: { thread: string; title: string; why: string }[];
}

/** Changes how a session works from its next turn on. Nothing is posted. */
export interface SettingsRequest extends ChosenSettings {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
}

/** Gives a session a name of the owner's. The bot never changes it again, and Discord follows within minutes. */
export interface NameRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  /**
   * One line of at most 80 characters. What looks like a key is refused.
   * @minLength 1
   */
  name: string;
}

/** Keeps a session at hand, or not any more. Only the app shows it. */
export interface PinRequest {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  pinned: boolean;
}

export interface SentResponse {
  /**
   * `held`: it may hold a secret. The bot asks about it, and it goes on when the
   * owner has answered.
   */
  state: "sent" | "held";
  /**
   * When it went to the session, on the server's clock and the same for every
   * repeat. Null while it is held.
   */
  at: number | null;
  /** While it is held. Null when that was answered this very moment. */
  question: HoldQuestion | null;
}

/**
 * What a new session is about: nothing but the owner's words, or a project's
 * Live page, or one row of it. Which row, not what it says: the server reads
 * that itself.
 */
export type StartAbout = { kind: "new" } | { kind: "page" } | { kind: "row"; card: string; row: string };

/** The first part of the form that starts a session with voice, pictures or files, as JSON. */
export interface Opening extends ChosenSettings {
  about: StartAbout;
}

/** Starts a session in a project. */
export interface StartRequest extends Opening {
  /**
   * Like the one of `SayRequest`.
   * @pattern ^[A-Za-z0-9_-]{16,64}$
   */
  id: string;
  text: string;
}

/** Also what `GET sends/{id}` says about anything that was sent before. */
export interface StartResponse extends SentResponse {
  /** The session it went to, also when it is held. Empty as long as that is still being opened. */
  thread_id: string;
}

/** One message on the event stream. A reconnect sends the last event id. */
export type StreamMessage =
  | { type: "hello"; latest_id: number }
  | { type: "event"; event: ThreadEvent }
  | { type: "live"; thread_id: string; live: LiveSession | null }
  /** Fetch the home screen again. */
  | { type: "home_changed" }
  /** Too far behind to catch up: drop what you have and fetch the page again. */
  | { type: "resync"; latest_id: number }
  | { type: "heartbeat"; ts: number }
  | { type: "error"; error: ErrorBody };

/**
 * `POST search`. In a body, because an address is kept in more places. All words
 * have to be in the same message, in any order; half a word will do, and accents
 * and capitals do not count. Nothing in it is an operator. With no words it finds
 * nothing and says how the search is doing.
 */
export interface SearchRequest {
  words: string;
  /** Only in this project. */
  project?: string;
  /** Only what the owner said. */
  mine?: boolean;
  /** Only in this session, and then as many lines of it as fit. */
  thread?: string;
  /** Of the answer before this one. */
  cursor?: string;
}

/** A few words around what was found, as pieces, so that nothing in it is markup. */
export interface FoundText {
  text: string;
  /** These are the words that were asked for. */
  marked?: boolean;
}

/** One message with the words in it, as it stands now. */
export interface SearchHit {
  /** Unix seconds. */
  at: number;
  /** Like `OlderMessage`. */
  from: "owner" | "guest" | "session" | "bot";
  /** The id of its event, or `old-` and the id of a message from before the log. */
  place: string;
  line: FoundText[];
}

/** What was found in one session. */
export interface FoundSession {
  thread: string;
  title: string;
  repo: string;
  state: ThreadState;
  /** Newest first. Three at most, unless only this session was asked for. */
  hits: SearchHit[];
  /** There is at least one more in this session. */
  more: boolean;
}

export interface SearchState {
  /** All words were shorter than three characters, so only names were looked at. */
  names_only: boolean;
  /** How much is in there, in hundredths, while it is still reading everything for
   * the first time. Null when all of it is. */
  reading: number | null;
  /** Whether what was said before the log can be found. */
  older: "whole" | "partly" | "missing";
  /** False when what the bot has recorded can't be read. */
  log: boolean;
  /** It took too long. `cursor` goes on from there. */
  stopped: boolean;
  /** Something is wrong with the index, so something can be missing. */
  trouble: boolean;
}

export interface SearchResponse {
  /** Sessions with all words in their name, the last one first. Only in the first
   * answer, and not for the owner's words or for one session. */
  sessions: ThreadSummary[];
  more_sessions: boolean;
  /** Names of projects. */
  projects: string[];
  /** By their newest line. A session can be in the next answer again. */
  found: FoundSession[];
  /** Null when there is no more. */
  cursor: string | null;
  state: SearchState;
}

export type ErrorCode =
  | "unauthorized"
  | "not_found"
  | "bad_request"
  | "rate_limited"
  /** What was tapped is no longer open. */
  | "stale"
  /** A new project looks like one that is there. It can be made all the same. */
  | "similar"
  | "unavailable"
  | "internal";

export interface ErrorBody {
  code: ErrorCode;
  message: string;
  /** Seconds. */
  retry_after?: number;
}

export interface ErrorResponse {
  error: ErrorBody;
}
