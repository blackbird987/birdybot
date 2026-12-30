import { use, useRef, useState } from "react";
import type { HoldChoice, HoldQuestion } from "../../contract";
import { HOLD } from "../lib/doing";
import { LoginContext } from "../lib/login";
import { useSentNote } from "../lib/note";
import { type About, newId, type Unsent } from "../lib/outbox";
import { UNKNOWN, whyNotSent } from "../lib/refused";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/*
 * A message can hold a secret, like a key that came along with a paste. Then
 * the bot posts nothing of it, and asks. Its question never says any part of
 * what it found.
 */

interface Asked {
  to: string;
  id: string;
  about: About;
  question: HoldQuestion;
  /** There is nothing to say when it was sent: you are looking at it. */
  silent: boolean;
  className?: string | undefined;
}

function Choices({ to, id, about, question, silent, className }: Asked) {
  const outbox = use(LoginContext)?.outbox;
  const note = useSentNote();
  const [going, setGoing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  /** One the bot may have taken: another try has to be the same tap. */
  const unsure = useRef<{ choice: HoldChoice; tap: string } | null>(null);
  const answer = async (choice: HoldChoice) => {
    const tap = unsure.current?.choice === choice ? unsure.current.tap : newId();
    setGoing(true);
    setProblem(null);
    try {
      // Then the message is sent, or there is another question, and this one is gone.
      const done = await outbox?.answer(to, id, tap, choice);
      unsure.current = null;
      // The note may still say that it was not sent.
      if (done?.state === "sent" && !silent) note(to, about, Promise.resolve(done));
    } catch (error) {
      const why = whyNotSent(error);
      unsure.current = why === UNKNOWN ? { choice, tap } : null;
      setProblem(why);
      // Answered in Discord meanwhile, or let go: then there is nothing left to ask here.
      void outbox?.check();
    }
    setGoing(false);
  };
  return (
    <div className={cn("flex flex-col gap-2", className)}>
      <div role="group" aria-label="What is it?" className="flex flex-wrap gap-2">
        {question.choices.map((choice) => (
          <Button key={choice} variant="need" disabled={going} onClick={() => void answer(choice)}>
            {HOLD[choice]}
          </Button>
        ))}
      </div>
      <p role="status" className="text-sm text-medium wrap-anywhere empty:hidden">
        {going ? "Telling the bot" : problem}
      </p>
    </div>
  );
}

/** Why it is not there yet. Without a question the bot has let go of it, or this device has not heard it. */
export const heldText = ({ question }: Unsent): string => question?.text ?? "This may hold a secret, so it was not sent yet.";

/** What it can be, to tap. */
export const HeldChoices = ({ to, message: { id, title, repo, question, rewords }, className }: { to: string; message: Unsent; className?: string }) =>
  question && <Choices key={question.hold} to={to} id={id} about={{ title, repo }} question={question} silent={rewords !== null} className={className} />;
