import { Download, FileText, LoaderCircle } from "lucide-react";
import { type ReactNode, use, useState } from "react";
import type { FileInfo } from "../../contract";
import { useData } from "../lib/data";
import type { ContentItem } from "../lib/fold";
import { bytes } from "../lib/format";
import { isPage, type NotThere, pageShot, whyNotThere } from "../lib/gallery";
import type { PicturePlace } from "../lib/router";
import { canSave, saveAs, SHOWN_CHARS } from "../lib/sent-files";
import { CopyButton } from "./copy-button";
import { GalleryContext } from "./gallery";
import { MadePageContext, PageCard } from "./made-page";
import { Sheet, useSheet } from "./sheet";
import { Button } from "./ui/button";

/** What is in the sheet of a text. */
type Got = { state: "loading" } | { state: "here"; text: string; blob: Blob } | ({ state: "not there" } & NotThere);

const WHY = "This file could not be loaded.";
/** The installed apps are a window on the page, and have no place to put a file. */
export const NO_SAVING = "To save it, open your bot in the browser.";

/** A way to a file, at least as high as a finger. */
function FileButton({ icon, onClick, busy, children }: { icon: ReactNode; onClick(): void; busy?: boolean; children: ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-busy={busy}
      className="flex min-h-11 w-full max-w-md items-center gap-2.5 rounded-xl bg-white/6 px-3.5 py-2 text-start text-[0.9375rem] hover:bg-white/10 [&>svg]:size-4 [&>svg]:shrink-0"
    >
      {icon}
      {children}
    </button>
  );
}

const Spinner = () => <LoaderCircle aria-hidden className="motion-safe:animate-spin" />;

function Text({ got, name, again }: { got: Got; name: string; again(): void }) {
  if (got.state === "loading") {
    return (
      <p role="status" className="flex items-center gap-2.5 px-2 py-6 text-medium [&_svg]:size-5">
        <Spinner />
        Loading the file
      </p>
    );
  }
  if (got.state === "not there") {
    return (
      <div role="alert" className="grid justify-items-start gap-3 px-2 py-4">
        <p>{got.why}</p>
        {!got.gone && <Button onClick={again}>Try again</Button>}
      </div>
    );
  }
  const { text, blob } = got;
  const cut = text.length > SHOWN_CHARS;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-2 px-2">
        <CopyButton text={text} label="Copy all of it" />
        {canSave() && (
          <Button onClick={() => saveAs(blob, name)}>
            <Download aria-hidden />
            Save
          </Button>
        )}
      </div>
      {!canSave() && <p className="px-2 text-sm text-medium">{NO_SAVING}</p>}
      {cut && <p className="px-2 text-sm text-medium">This is the beginning. The file is too long to show all of it here.</p>}
      {text === "" ? (
        <p className="px-2 text-medium">This file is empty.</p>
      ) : (
        <pre
          tabIndex={0}
          aria-label="What is in the file"
          className="rounded-[0.875rem] bg-card p-3.5 font-mono text-[0.8rem] leading-[1.6] whitespace-pre-wrap wrap-anywhere"
        >
          {cut ? text.slice(0, SHOWN_CHARS) : text}
        </pre>
      )}
    </div>
  );
}

/** One to read here. Never as anything but plain text, whatever it says it is. */
function TextFile({ threadId, place, name, line, children }: {
  threadId: string;
  place: PicturePlace;
  name: string;
  line: string;
  children: ReactNode;
}) {
  const data = useData();
  const sheet = useSheet();
  const [got, setGot] = useState<Got>({ state: "loading" });
  const get = async () => {
    setGot({ state: "loading" });
    try {
      const blob = await data.file(threadId, place);
      setGot({ state: "here", text: await blob.text(), blob });
    } catch (error) {
      setGot({ state: "not there", ...whyNotThere(error, WHY) });
    }
  };
  return (
    <>
      <FileButton
        icon={<FileText aria-hidden />}
        onClick={() => {
          sheet.open();
          // What is here stays as it is: a file that was sent does not change.
          if (got.state !== "here") void get();
        }}
      >
        {children}
      </FileButton>
      <Sheet dialog={sheet.dialog} title={name} line={line} close={sheet.close}>
        {sheet.opened > 0 && <Text got={got} name={name} again={() => void get()} />}
      </Sheet>
    </>
  );
}

/** One that only another program can open. */
function OtherFile({ threadId, place, name, children }: {
  threadId: string;
  place: PicturePlace;
  name: string;
  children: ReactNode;
}) {
  const data = useData();
  const [busy, setBusy] = useState(false);
  const [lost, setLost] = useState<string | null>(null);
  const save = async () => {
    if (busy) return;
    setBusy(true);
    setLost(null);
    try {
      saveAs(await data.file(threadId, place), name);
    } catch (error) {
      setLost(whyNotThere(error, WHY).why);
    }
    setBusy(false);
  };
  return (
    <>
      <FileButton icon={busy ? <Spinner /> : <Download aria-hidden />} busy={busy} onClick={() => void save()}>
        <span className="min-w-0">
          <span className="sr-only">Save</span> {children}
        </span>
      </FileButton>
      {lost && (
        <p role="alert" className="pt-1 text-sm text-medium">
          {lost}
        </p>
      )}
    </>
  );
}

/** A file in a message: a way to it where the bot has one, else its name. */
export function SentFile({ item, at, file }: { item: ContentItem; at: number; file: FileInfo }) {
  const threadId = use(GalleryContext);
  const pages = use(MadePageContext);
  const { name, open } = file;
  const line = file.size === undefined ? "" : bytes(file.size);
  const says = (
    <span className="min-w-0 wrap-anywhere">
      {name}
      {line && `, ${line}`}
    </span>
  );
  const place = { event: item.id, at };
  if (threadId !== null && pages && isPage(file)) {
    return (
      <li>
        <PageCard threadId={threadId} title={file.title || name} shot={pageShot(item)} open={() => pages.open({ place, title: file.title || name })} />
      </li>
    );
  }
  if (threadId !== null && open === "text") {
    return (
      <li>
        <TextFile threadId={threadId} place={place} name={name} line={line}>
          {says}
        </TextFile>
      </li>
    );
  }
  if (threadId !== null && open === "save" && canSave()) {
    return (
      <li>
        <OtherFile threadId={threadId} place={place} name={name}>
          {says}
        </OtherFile>
      </li>
    );
  }
  return (
    <li className="flex items-start gap-2 text-[0.92em] [&_svg]:mt-[0.2em] [&_svg]:size-4 [&_svg]:shrink-0">
      <FileText aria-hidden />
      <span className="min-w-0 wrap-anywhere">
        <span className="opacity-80">{says}</span>
        {threadId !== null && open === "save" && <span className="block text-sm text-medium">{NO_SAVING}</span>}
      </span>
    </li>
  );
}
