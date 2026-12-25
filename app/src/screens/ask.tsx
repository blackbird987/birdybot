import type { ReactNode } from "react";
import { OnTheWay, TextBar } from "../components/composer";
import { Content, HomeLink, Message, useScroll, useTitle } from "../components/page";
import { TopBar } from "../components/top-bar";
import { type Loaded, useLiveRow, useRepo } from "../lib/data";
import { askHref, liveHref, rowHref, type RowPlace } from "../lib/router";
import { RowFacts, RowGone } from "./live";

/** What there is to say on this screen, once it is known what it is about. */
interface About {
  title: string;
  /** One line: what it is about, and what happens when you send it. */
  line: ReactNode;
  placeholder: string;
  start?: string;
  children?: ReactNode;
}

/**
 * Where you start a session from: it is about something, so you do not have to
 * say what. The session itself comes up in the inbox, and in a note.
 */
function Ask<T>({ name, place, loaded, about }: {
  name: string;
  place: RowPlace | null;
  loaded: Loaded<T>;
  about: (value: T) => About;
}) {
  const to = askHref(name, place);
  const session = { title: "New session", repo: name };
  const now = loaded.state === "ready" ? about(loaded.value) : null;
  useTitle(now?.title ?? name);
  useScroll(loaded.state === "ready");
  return (
    <div className="mx-auto flex min-h-dvh max-w-2xl flex-col">
      <TopBar repo={name} fallback={place ? rowHref(name, place) : liveHref(name)} title={now?.title ?? "Ask"} />
      <main className="flex-1 px-4 pt-3">
        <Content loaded={loaded} footer>
          {(value) => {
            const { line, children } = about(value);
            return (
              <div className="space-y-3">
                <p className="text-[0.9375rem] text-medium">{line}</p>
                {children}
              </div>
            );
          }}
        </Content>
        <OnTheWay to={to} about={session} />
      </main>
      {now && (
        <TextBar
          key={to}
          to={to}
          about={session}
          placeholder={now.placeholder}
          start={now.start}
          outdated={loaded.state === "ready" && loaded.outdated}
        />
      )}
    </div>
  );
}

function AskAboutRow({ name, place }: { name: string; place: RowPlace }) {
  const loaded = useLiveRow(name, place);
  if (loaded.state === "ready" && !loaded.value) return <RowGone name={name} />;
  return (
    <Ask
      name={name}
      place={place}
      loaded={loaded}
      about={(page) => ({
        title: "Ask about this",
        line: (
          <>
            This starts a session about <span className="font-semibold text-foreground wrap-anywhere">{page?.row.title}</span>, from{" "}
            {page?.card.title}.
          </>
        ),
        placeholder: "What do you want to know?",
        children: page && <RowFacts row={page.row} />,
      })}
    />
  );
}

const SET_UP = "Set up Live for this project. Show me what it puts out: its results, not how its jobs are doing.";

function AskAboutPage({ name }: { name: string }) {
  const loaded = useRepo(name);
  if (loaded.state === "ready" && !loaded.value) {
    return (
      <Message title="This project does not exist">
        <HomeLink />
      </Message>
    );
  }
  return (
    <Ask
      name={name}
      place={null}
      loaded={loaded}
      about={(page) =>
        page?.live_page
          ? {
              title: "Ask for something else",
              line: "This starts a session about what the Live page of this project shows.",
              placeholder: "What do you want to see?",
            }
          : {
              title: "Set up Live",
              line: "This starts a session that looks at what this project puts out, and shows that here on a page of its own.",
              placeholder: "What do you want to see?",
              start: SET_UP,
            }
      }
    />
  );
}

export const AskScreen = ({ name, about }: { name: string; about: RowPlace | null }) =>
  about ? <AskAboutRow name={name} place={about} /> : <AskAboutPage name={name} />;
