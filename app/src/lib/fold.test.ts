import { describe, expect, it } from "vitest";
import type { ThreadEvent } from "../../contract";
import { choices, fakeId, recorder } from "../../fixtures/build";
import { mainThread } from "../../fixtures/main-thread";
import { oddThread } from "../../fixtures/odd-thread";
import { foldThread, groupTurns, isOpenQuestion, placeOf, PURGED_TEXT, type QuietItem, unfolded, type ViewItem } from "./fold";
import { asksOwner } from "./turns";

type Add = ReturnType<typeof recorder>["add"];

/** Folds what `write` records. */
function fold(write: (add: Add, r: ReturnType<typeof recorder>) => void): ViewItem[] {
  const r = recorder("900000001", 1);
  write(r.add, r);
  return foldThread(r.events);
}

const only = (items: ViewItem[]): ViewItem => {
  expect(items).toHaveLength(1);
  return items[0]!;
};

describe("order and duplicates", () => {
  const events: ThreadEvent[] = [...mainThread.events, ...oddThread.events];
  const expected = foldThread(events);

  it("gives the same for any order", () => {
    expect(foldThread(events.toReversed())).toEqual(expected);
  });
  it("drops duplicates", () => {
    expect(foldThread([...events, ...events.slice(10, 40)])).toEqual(expected);
  });
  it("leaves the events alone", () => {
    const before = structuredClone(events);
    foldThread(events);
    expect(events).toEqual(before);
  });
  it("copes with nothing", () => {
    expect(foldThread([])).toEqual([]);
  });
});

describe("messages", () => {
  it("keeps what is special about an inbound", () => {
    const item = only(fold((add) => add(1, "inbound", "hoi", { voice: true, attachments: ["a.png"] }, { actor: "guest", msg: 1 })));
    expect(item).toMatchObject({ type: "said", actor: "guest", voice: true, automated: false, attachments: ["a.png"], clientId: null });
  });

  it("knows what was sent from here, also when Discord got it in pieces", () => {
    const item = only(fold((add) => {
      add(2, "inbound", "all of it", { client_id: "sent-here", message_ids: [fakeId(1), fakeId(2)] }, { actor: "owner", msg: 1 });
      add(1, "delete", "", {}, { msg: 2 });
    }));
    expect(item).toMatchObject({ type: "said", body: "all of it", clientId: "sent-here" });
  });

  it("has the last words of one that was changed while it waited", () => {
    const write = (message: Record<string, string>, known: { msg?: number }) => fold((add) => {
      add(3, "inbound", "old words", { client_id: "sent-here", voice: true, attachments: ["a.png"] }, { actor: "owner", msg: 1 });
      add(2, "changed", "newer", message, { actor: "owner", ...known });
      add(1, "changed", "the last ones", message, { actor: "owner", ...known });
    });
    const want = { type: "said", body: "the last ones", edited: true, cancelled: false, voice: false, attachments: ["a.png"], clientId: "sent-here" };
    expect(only(write({}, { msg: 1 }))).toMatchObject(want);
    expect(only(write({ client_id: "sent-here" }, {}))).toMatchObject(want);
  });

  it("keeps one that was cancelled, and says that it was", () => {
    const item = only(fold((add) => {
      add(2, "inbound", "never mind", {}, { actor: "owner", msg: 1 });
      add(1, "cancelled", "", {}, { actor: "owner", msg: 1 });
    }));
    expect(item).toMatchObject({ type: "said", body: "never mind", cancelled: true, edited: false });
  });

  it("never shows the old words as what holds when those of a change were taken out", () => {
    const [said, line] = fold((add) => {
      add(2, "inbound", "old words", {}, { actor: "owner", msg: 1 });
      add(1, "changed", "", { purged: true }, { actor: "owner", msg: 1 });
    });
    expect(said).toMatchObject({ type: "said", body: PURGED_TEXT, edited: true });
    expect(line).toMatchObject({ type: "line", text: PURGED_TEXT });
    const [gone] = fold((add) => {
      add(2, "inbound", "never mind", {}, { actor: "owner", msg: 1 });
      add(1, "cancelled", "", { purged: true }, { actor: "owner", msg: 1 });
    });
    expect(gone).toMatchObject({ type: "said", cancelled: true });
  });

  it("draws nothing for a change of a message that is not loaded", () => {
    expect(fold((add) => {
      add(2, "changed", "new words", { client_id: "elsewhere" }, { actor: "owner", msg: 5 });
      add(1, "cancelled", "", {}, { actor: "owner", msg: 6 });
    })).toEqual([]);
  });

  it("marks everything from the other machine, flag or not", () => {
    const [flag, actor] = fold((add) => {
      add(2, "inbound", "a", { prompt: true, untrusted: true }, { actor: "system" });
      add(1, "inbound", "b", {}, { actor: "peer" });
    });
    expect(flag).toMatchObject({ untrusted: true, automated: true });
    expect(actor).toMatchObject({ untrusted: true });
  });

  it("puts new text in place and says so", () => {
    const item = only(fold((add) => {
      add(2, "message", "old", {}, { msg: 1 });
      add(1, "edit", "new", {}, { msg: 1 });
    }));
    expect(item).toMatchObject({ body: "new", edited: true });
  });

  it("only changes the buttons when the text did not change", () => {
    const item = only(fold((add) => {
      add(2, "message", "same", { buttons: [[{ label: "Merge", data: "merge:1" }]] }, { msg: 1 });
      add(1, "edit", "", { text_unchanged: true, buttons: [] }, { msg: 1 });
    }));
    expect(item).toMatchObject({ body: "same", edited: false, buttons: [] });
  });

  it("does not put one piece in the place of an answer of several", () => {
    const item = only(fold((add) => {
      add(2, "result", "all of it", { message_ids: ["m1", "m2"] }, { msg: 1 });
      add(1, "edit", "a piece", {}, { msg: 1 });
    }));
    expect(item).toMatchObject({ body: "all of it", edited: true });
  });

  it("still knows that after the other pieces were deleted", () => {
    const item = only(fold((add) => {
      add(3, "result", "all of it", { message_ids: [fakeId(1), fakeId(2)] });
      add(2, "delete", "", {}, { msg: 1 });
      add(1, "edit", "a piece", {}, { msg: 2 });
    }));
    expect(item).toMatchObject({ type: "answer", body: "all of it" });
  });

  it("finds a message by any of its ids, and deletes it with the last one", () => {
    const events = (kinds: number) => {
      const r = recorder("1", 1);
      r.add(5, "message", "two parts", { message_ids: ["a", "b"] });
      for (const id of ["a", "b"].slice(0, kinds)) {
        r.add(1, "delete", "", {});
        r.events.at(-1)!.message_id = id;
      }
      return foldThread(r.events);
    };
    expect(events(1)).toMatchObject([{ type: "note", body: "two parts" }]);
    expect(events(2)).toMatchObject([{ type: "deleted" }]);
  });

  it("ignores an edit, delete or button change of a message that is not loaded", () => {
    expect(fold((add) => {
      add(4, "edit", "x", {}, { msg: 7 });
      add(3, "delete", "", {}, { msg: 7 });
      add(2, "buttons_removed", "", { prefix: "merge:" }, { msg: 7 });
      add(1, "collapse", "", { in_place: true, buttons: [] }, { msg: 7 });
    })).toEqual([]);
  });

  it("leaves everything as it was when Discord refused the change", () => {
    const buttons = [[{ label: "Merge", data: "merge:1" }]];
    const failed = { delivered: false, error: "Forbidden" } as const;
    const item = only(fold((add) => {
      add(7, "message", "old", { buttons }, { msg: 1 });
      add(6, "edit", "new", { ...failed, buttons: [] }, { msg: 1 });
      add(5, "buttons_removed", "", { ...failed, prefix: "merge:" }, { msg: 1 });
      add(4, "collapse", "", { delivered: false, unchanged: true, in_place: true, buttons: [] }, { msg: 1 });
      add(3, "delete", "", failed, { msg: 1 });
      add(2, "closed", "", failed);
    }));
    expect(item).toMatchObject({ type: "note", body: "old", edited: false, buttons: [{ label: "Merge" }] });
  });

  it("follows an unfolded answer when only one of the extra messages failed", () => {
    const item = only(fold((add) => {
      add(2, "result", "whole", { buttons: [[{ label: "Full", data: "expand:1" }]] }, { msg: 1 });
      add(1, "expand", "", { delivered: false, in_place: true, buttons: [[{ label: "Collapse", data: "collapse:1" }]] }, { msg: 1 });
    }));
    expect(item).toMatchObject({ type: "answer", body: "whole", buttons: [{ label: "Collapse" }] });
  });

  it("a failed update of the run's card is still news about the run", () => {
    expect(only(fold((add) => {
      add(2, "progress", "", { state: "started" }, { msg: 1 });
      add(1, "progress", "Done", { state: "finished", delivered: false }, { msg: 1, run: "t-1" });
    }))).toMatchObject({ type: "run", state: "finished" });
  });

  it("says when a message did not arrive", () => {
    const item = only(fold((add) => add(1, "message", "x", { delivered: false, error: "Forbidden" })));
    expect(item).toMatchObject({ delivered: false, sendError: "Forbidden" });
  });

  it("one that Discord gets later did arrive, and a copy of it is no news", () => {
    const owed = { late: true, delivered: false } as const;
    const wait = only(fold((add) => add(1, "result", "x", owed)));
    expect(wait).toMatchObject({ type: "answer", delivered: true, late: true, sendError: null });
    const there = only(fold((add, r) => {
      add(3, "result", "x", owed);
      add(2, "copied", "", { of: r.events[0]!.id, thread: "900000001", message_ids: [fakeId(71)] });
      add(1, "edit", "y", {}, { msg: 71 });
    }));
    expect(there).toMatchObject({ type: "answer", body: "y", late: false });
  });

  it("keeps an answer whole when Discord folds it", () => {
    const item = only(fold((add) => {
      add(3, "result", "whole", { buttons: [[{ label: "Full", data: "expand:1" }]] }, { msg: 1 });
      add(2, "expand", "", { in_place: true, buttons: [[{ label: "Collapse", data: "collapse:1" }]] }, { msg: 1 });
    }));
    expect(item).toMatchObject({ body: "whole", edited: false, buttons: [{ label: "Collapse" }] });
  });

  it("reads cards, files and lists", () => {
    const items = fold((add) => {
      add(3, "card", "d", { title: "T", fields: [["a", "b"]], color: "red", footer: "f" }, { msg: 1 });
      add(2, "file", "cap", { files: [{ name: "a.png", size: 3 }] }, { msg: 2 });
      add(1, "list", "rows", {}, { msg: 3 });
    });
    expect(items).toMatchObject([
      { type: "card", title: "T", fields: [["a", "b"]], image: null },
      { type: "files", files: [{ name: "a.png" }] },
      { type: "note", body: "rows" },
    ]);
  });
});

describe("runs", () => {
  it("joins the nameless start by message, and the rest by either id", () => {
    const run = only(fold((add) => {
      add(10, "progress", "Building", { state: "started" }, { msg: 1 });
      add(8, "progress", "No output", { state: "stalled" }, { msg: 1, run: "t-1" });
      add(7, "progress", "", { state: "recovered" }, { run: "t-1" });
      add(6, "progress", "50%", { state: "updated" }, { run: "t-1" });
      add(4, "progress", "Done", { state: "finished" }, { run: "t-1" });
    }));
    expect(run).toMatchObject({ type: "run", state: "finished", stalls: 1, instanceId: "t-1" });
    if (run.type === "run") expect(run.endedAt! - run.startedAt!).toBeCloseTo(360);
  });

  it("an updated text is not a new state", () => {
    const run = only(fold((add) => {
      add(2, "progress", "a", { state: "stalled" }, { msg: 1, run: "t-1" });
      add(1, "progress", "b", { state: "updated" }, { msg: 1, run: "t-1" });
    }));
    expect(run).toMatchObject({ state: "stalled", text: "b" });
  });

  it("two runs stay two", () => {
    expect(fold((add) => {
      add(2, "progress", "", { state: "started" }, { msg: 1 });
      add(1, "progress", "", { state: "started" }, { msg: 2 });
    })).toHaveLength(2);
  });

  it("a deleted card is gone for good", () => {
    expect(fold((add) => {
      add(3, "progress", "", { state: "started" }, { msg: 1 });
      add(2, "delete", "", {}, { msg: 1 });
      add(1, "progress", "", { state: "finished" }, { msg: 1, run: "t-1" });
    })).toEqual([]);
  });
});

describe("runs with more than one card", () => {
  const two = (add: Add) => {
    add(5, "progress", "", { state: "started" }, { msg: 1 });
    add(4, "progress", "", { state: "stalled" }, { msg: 1, run: "t-1" });
    add(3, "progress", "", { state: "recovered" }, { msg: 2, run: "t-1" });
  };
  it("stay while one card is left", () => {
    const run = only(fold((add) => {
      two(add);
      add(2, "delete", "", {}, { msg: 1 });
      add(1, "progress", "", { state: "finished" }, { msg: 2, run: "t-1" });
    }));
    expect(run).toMatchObject({ type: "run", state: "finished" });
  });
  it("go with the last one, also for a late state without a message", () => {
    expect(fold((add) => {
      two(add);
      add(2, "delete", "", {}, { msg: 1 });
      add(2, "progress", "50%", { state: "updated" }, { msg: 1, run: "t-1" });
      add(2, "delete", "", {}, { msg: 2 });
      add(1, "progress", "", { state: "finished" }, { run: "t-1" });
    })).toEqual([]);
  });
});

describe("questions", () => {
  const ask = (add: Add) => add(9, "result", "Which?", { buttons: [choices("q-1", "One", "Two")] }, { msg: 1 });

  it("is open until someone picks, and then shows which", () => {
    expect(isOpenQuestion(only(fold(ask)))).toBe(true);
    const [question, tap] = fold((add) => {
      ask(add);
      add(8, "tap", "", { callback: "choice:q-1:1" }, { actor: "owner", msg: 1 });
      add(8, "buttons_removed", "", { prefix: "choice:" }, { msg: 1 });
    });
    expect(isOpenQuestion(question!)).toBe(false);
    expect(question).toMatchObject({ buttons: [{ label: "One", picked: false }, { label: "Two", picked: true }] });
    expect(tap).toMatchObject({ type: "tap", label: "Two", choice: true });
  });

  it("says what was tapped here, where no button on the page has its name", () => {
    const said = (callback: string) => only(fold((add) => add(1, "tap", "", { callback }, { actor: "owner" })));
    expect(said("stop_waiting")).toMatchObject({ type: "tap", label: "Stop waiting" });
    expect(said("kill:q-1")).toMatchObject({ label: "Stop" });
    expect(said("constructor:1")).toMatchObject({ label: "a button" });
  });

  it("the line Discord gets about a tap is not shown next to it", () => {
    const items = fold((add) => {
      ask(add);
      add(8, "tap", "", { callback: "choice:q-1:1" }, { actor: "owner", msg: 1 });
      add(8, "message", "Someone picked: **Two**", { silent: true, repeats: "tap" }, { msg: 2 });
      add(7, "message", "Another line", { silent: true }, { msg: 3 });
    });
    expect(items.map((i) => i.type)).toEqual(["answer", "tap", "note"]);
  });

  it("a stale tap picks nothing", () => {
    const [question] = fold((add) => {
      ask(add);
      add(8, "tap", "", { callback: "choice:q-1:1", stale: true }, { actor: "owner", msg: 1 });
    });
    expect(isOpenQuestion(question!)).toBe(true);
  });

  it("closes without a pick when the choices are taken away", () => {
    const item = only(fold((add) => {
      ask(add);
      add(8, "edit", "", { text_unchanged: true, buttons: [] }, { msg: 1 });
    }));
    expect(isOpenQuestion(item)).toBe(false);
    expect(item).toMatchObject({ buttons: [{ label: "One" }, { label: "Two" }] });
  });

  it.each(["choice:q-1:", ""])("closes when buttons starting with '%s' are removed", (prefix) => {
    const item = only(fold((add) => {
      ask(add);
      add(8, "buttons_removed", "", { prefix }, { msg: 1 });
    }));
    expect(isOpenQuestion(item)).toBe(false);
    expect(item).toMatchObject({ buttons: [{ label: "One" }, { label: "Two" }] });
  });

  it("is answered too when Discord never had it, and only that one", () => {
    const late = { late: true, delivered: false } as const;
    const items = fold((add) => {
      add(9, "result", "Which?", { ...late, buttons: [choices("q-1", "One", "Two")] });
      add(8, "buttons_removed", "", { prefix: "choice:q-1:" });
      add(8, "tap", "", { callback: "choice:q-1:1", label: "Two" }, { actor: "owner" });
      add(7, "result", "And now?", { ...late, buttons: [choices("q-12", "Three", "Four")] });
    });
    expect(items.map(isOpenQuestion)).toEqual([false, false, true]);
    expect(items[0]).toMatchObject({ buttons: [{ label: "One", picked: false }, { label: "Two", picked: true }] });
  });

  it("asks nothing in a message that never arrived", () => {
    const items = fold((add) => {
      add(2, "result", "Which?", { delivered: false, buttons: [choices("q-1", "One", "Two")] });
      add(1, "message", "Held", { delivered: false, buttons: [[{ label: "Retry", data: "retry:1" }]] });
    });
    expect(items).toHaveLength(2);
    expect(items.some(asksOwner)).toBe(false);
  });

  it("offers a merge again when it failed, but a question is asked once", () => {
    const failed = [[{ label: "Resolve", data: "resolve:1" }, { label: "Try Merge Again", data: "merge:1" }]];
    const [question, held] = fold((add) => {
      ask(add);
      add(8, "tap", "", { callback: "choice:q-1:1" }, { actor: "owner", msg: 1 });
      add(8, "edit", "", { text_unchanged: true, buttons: [choices("q-1", "One", "Two")] }, { msg: 1 });
      add(7, "message", "Held", { buttons: [[{ label: "Merge", data: "merge:1" }]] }, { msg: 2 });
      add(6, "tap", "", { callback: "merge:1" }, { actor: "owner", msg: 2 });
      add(5, "edit", "It did not go through", { buttons: failed }, { msg: 2 });
    }).filter((item) => item.type !== "tap");
    expect(question).toMatchObject({ buttons: [{ picked: false }, { label: "Two", picked: true }] });
    expect(held).toMatchObject({ buttons: [{ label: "Resolve", picked: false }, { label: "Try Merge Again", picked: false }] });
  });

  it("other buttons go when they are removed", () => {
    const item = only(fold((add) => {
      add(2, "message", "Held", { buttons: [[{ label: "Merge", data: "merge:1" }, { label: "Diff", data: "diff:1" }]] }, { msg: 1 });
      add(1, "buttons_removed", "", { prefix: "merge:" }, { msg: 1 });
    }));
    expect(item).toMatchObject({ buttons: [{ label: "Diff" }] });
  });

  it("names a menu pick by its values", () => {
    expect(only(fold((add) => add(1, "tap", "", { callback: "x", values: ["a", "b"] })))).toMatchObject({ label: "a, b" });
  });
});

describe("plain lines", () => {
  it("draws a kind it does not know", () => {
    const items = fold((_, r) => {
      r.addUnknown(2, "poll", "3 votes", { any: 1 });
      r.addUnknown(1, "constructor", "", {});
    });
    expect(items).toMatchObject([
      { type: "line", text: "poll: 3 votes" },
      { type: "line", text: "constructor" },
    ]);
  });

  it("draws one line for a text that was removed, whatever is left of it", () => {
    const items = fold((add, r) => {
      add(9, "message", "old", {}, { msg: 1 });
      r.addUnknown(8, "edit", "", { purged: true });
      r.events.at(-1)!.message_id = fakeId(1);
      // No title, fields or callback, as the purge leaves them.
      r.addUnknown(7, "card", "", { purged: true });
      r.addUnknown(6, "tap", "", { purged: true });
      add(5, "removed", "", { count: 3, secret: "SHOP_TOKEN" });
      add(4, "removed", "", { count: 1 });
    });
    expect(items).toMatchObject([
      { type: "note", body: "old", edited: false },
      { type: "line", text: PURGED_TEXT },
      { type: "line", text: PURGED_TEXT },
      { type: "line", text: PURGED_TEXT },
      { type: "line", text: "The text of 3 events was removed from the log" },
      { type: "line", text: "The text of one event was removed from the log" },
    ]);
  });

  it("a purged run still ends, and a purged delete still deletes", () => {
    expect(fold((add) => {
      add(4, "progress", "", { state: "started", purged: true }, { msg: 1 });
      add(3, "progress", "", { state: "finished", purged: true }, { msg: 1, run: "t-1" });
      add(2, "message", "x", {}, { msg: 2 });
      add(1, "delete", "", { purged: true }, { msg: 2 });
    })).toMatchObject([{ type: "run", state: "finished" }, { type: "deleted" }]);
  });

  it("draws gaps, closing and loaded history", () => {
    expect(fold((add) => {
      add(4, "gap", "", { dropped: 3 });
      add(3, "history_loaded", "", { count: 6 });
      add(2, "history_loaded", "", {});
      add(1, "closed", "", {});
    })).toMatchObject([
      { type: "gap", dropped: 3 },
      { type: "line", text: "6 older messages copied in from the session file" },
      { type: "line", text: "Older turns copied in from the session file" },
      { type: "line", text: "Thread closed" },
    ]);
  });
});

describe("turns", () => {
  it("loses no item and starts at words and picks", () => {
    const items = foldThread(mainThread.events);
    const turns = groupTurns(items);
    expect(turns.flatMap((t) => [...(t.opener ? [t.opener] : []), ...t.items])).toEqual(items);
    expect(turns[0]!.opener).toBeNull();
    expect(turns.slice(1).every((t) => t.opener !== null)).toBe(true);
    expect(turns.find((t) => t.opener?.type === "tap")?.answer?.status).toBe("completed");
  });
});

describe("a check that found nothing new", () => {
  const check = (add: Add, ago: number, run: string, runs = [run]) => {
    add(ago, "inbound", "Look again", { prompt: true }, { actor: "system", source: "wake" });
    add(ago, "progress", "", { state: "started" }, { run });
    add(ago, "progress", "", { state: "finished" }, { run });
    add(ago, "nothing_new", "", { runs }, { run });
    add(ago, "result", `${run} saw nothing`, { status: "completed" }, { run });
  };
  const asked = (add: Add) => {
    add(60, "inbound", "Is it done?", {}, { actor: "owner" });
    add(59, "result", "Not yet", { status: "completed" }, { run: "q-1" });
  };

  it("is one line in the turn before it, and so are several", () => {
    const items = fold((add) => {
      asked(add);
      check(add, 50, "q-2");
      check(add, 40, "q-3");
    });
    expect(items.map((item) => item.type)).toEqual(["said", "answer", "quiet"]);
    const [turn, ...more] = groupTurns(items);
    expect(more).toEqual([]);
    expect(turn!.answer).toMatchObject({ body: "Not yet" });
    expect(turn!.items.at(-1)).toMatchObject({ checks: [{ items: [{ body: "Look again" }, {}, { body: "q-2 saw nothing" }] }, {}] });
  });

  it("begins again after news", () => {
    const items = fold((add) => {
      asked(add);
      check(add, 50, "q-2");
      add(45, "message", "Something else", {}, { run: "q-9" });
      check(add, 40, "q-3");
    });
    expect(items.map((item) => item.type)).toEqual(["said", "answer", "quiet", "note", "quiet"]);
  });

  it("is found again when older messages make it begin further up", () => {
    const all = (add: Add) => {
      asked(add);
      check(add, 50, "q-2");
      check(add, 40, "q-3");
      add(30, "inbound", "And now?", {}, { actor: "owner" });
    };
    const whole = fold(all);
    // The page before the older ones came in began with the second check.
    const quiet = whole[2] as QuietItem;
    const page: QuietItem = { ...quiet, key: "another", checks: quiet.checks.slice(1) };
    expect(placeOf(page, whole)).toBe(2);
    expect(placeOf(whole[3]!, whole)).toBe(3);
    expect(placeOf(whole[3]!, whole.slice(0, 3))).toBe(-1);
  });

  it("takes along the try that a limit ended, and closing the thread again", () => {
    const items = fold((add) => {
      asked(add);
      add(50, "inbound", "Look again", { prompt: true }, { actor: "system", source: "wake" });
      add(50, "result", "Out of room", { status: "failed" }, { run: "q-2" });
      check(add, 40, "q-3", ["q-3", "q-2"]);
      add(40, "closed", "", {}, { run: "q-3" });
    });
    expect(items.map((item) => item.type)).toEqual(["said", "answer", "quiet"]);
    expect(items.at(-1)).toMatchObject({ checks: [{}] });
  });

  it("leaves what a person says meanwhile where it is", () => {
    const items = fold((add) => {
      asked(add);
      add(50, "inbound", "Look again", { prompt: true }, { actor: "system", source: "wake" });
      add(50, "progress", "", { state: "started" }, { run: "q-2" });
      add(49, "inbound", "Wait", {}, { actor: "owner" });
      add(48, "nothing_new", "", { runs: ["q-2"] }, { run: "q-2" });
      add(48, "result", "Nothing", { status: "completed" }, { run: "q-2" });
    });
    expect(items.map((item) => item.type)).toEqual(["said", "answer", "quiet", "said"]);
    expect(groupTurns(items).at(-1)).toMatchObject({ opener: { body: "Wait" }, items: [] });
    expect(unfolded(items)).toHaveLength(6);
  });
});
