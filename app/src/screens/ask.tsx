import type { ReactNode } from "react";
import type { FileKind, RepoResponse, Settings } from "../../contract";
import { OnTheWay, TextBar } from "../components/composer";
import { Content, HomeLink, Message, useScroll, useTitle } from "../components/page";
import { StartSettings } from "../components/settings";
import { TopBar } from "../components/top-bar";
import { type Loaded, useLiveRow, useRepo } from "../lib/data";
import { askHref, liveHref, newHref, repoHref, rowHref, type RowPlace } from "../lib/router";
import { RowFacts, RowGone } from "./live";

/** What there is to say on this screen, once it is known what it is about. */
interface About {
  title: string;
  /** One line: what it is about, and what happens when you send it. */
  line: ReactNode;
  placeholder: string;
  start?: string;
  /** What can be chosen for it, where that is asked. */
  settings?: Settings;
  children?: ReactNode;
}

/** Where you start a session from. `to`: its own address, see `Outbox`. `back`: where it leads when you came from nowhere. */
function Ask<T>({ name, to, back, loaded, hears, kinds, about }: {
  name: string;
  to: string;
  back: string;
  loaded: Loaded<T>;
  /** See `TextBar`. */
  hears: boolean | undefined;
  kinds: readonly FileKind[] | undefined;
  about: (value: T) => About;
}) {
  const session = { title: "New session", repo: name };
  const now = loaded.state === "ready" ? about(loaded.value) : null;
  useTitle(now?.title ?? name);
  useScroll(loaded.state === "ready");
  return (
    <div className="mx-auto flex min-h-dvh max-w-2xl flex-col">
      <TopBar repo={name} fallback={back} title={now?.title ?? "New session"} />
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
          above={now.settings && <StartSettings to={to} settings={now.settings} />}
          hears={hears}
          kinds={kinds}
          outdated={loaded.state === "ready" && loaded.outdated}
        />
      )}
    </div>
  );
}

/** Null when there is no such project, undefined as long as that is not known. */
const pageIn = (loaded: Loaded<RepoResponse | null>) => (loaded.state === "ready" ? loaded.value : undefined);

function AskAboutRow({ name, place }: { name: string; place: RowPlace }) {
  const loaded = useLiveRow(name, place);
  const page = pageIn(useRepo(name));
  if (loaded.state === "ready" && !loaded.value) return <RowGone name={name} />;
  return (
    <Ask
      name={name}
      to={askHref(name, place)}
      back={rowHref(name, place)}
      loaded={loaded}
      hears={page?.voice}
      kinds={page?.files}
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

const NoProject = () => (
  <Message title="This project does not exist">
    <HomeLink />
  </Message>
);

function AskAboutPage({ name }: { name: string }) {
  const loaded = useRepo(name);
  if (pageIn(loaded) === null) return <NoProject />;
  return (
    <Ask
      name={name}
      to={askHref(name)}
      back={liveHref(name)}
      loaded={loaded}
      hears={pageIn(loaded)?.voice}
      kinds={pageIn(loaded)?.files}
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

export function NewScreen({ name }: { name: string }) {
  const loaded = useRepo(name);
  const page = pageIn(loaded);
  if (page === null) return <NoProject />;
  if (page?.settings === null) {
    return (
      <Message title="No session can start here">
        <p className="text-medium">The bot does not know this project any more. Ask any other session to add it again.</p>
        <HomeLink />
      </Message>
    );
  }
  return (
    <Ask
      name={name}
      to={newHref(name)}
      back={repoHref(name)}
      loaded={loaded}
      hears={page?.voice}
      kinds={page?.files}
      about={(value) => ({
        title: "New session",
        line: (
          <>
            What you send starts a session in <span className="font-semibold text-foreground wrap-anywhere">{name}</span>.
            {value?.repo.hidden && " This project is hidden, and comes back when you do."}
          </>
        ),
        placeholder: "What do you want to do?",
        settings: value?.settings ?? undefined,
      })}
    />
  );
}
