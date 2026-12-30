import { Camera, FileText, ImageOff, ImagePlus, Images, LoaderCircle, Paperclip, X } from "lucide-react";
import { use, useEffect, useRef, useState } from "react";
import type { FileKind } from "../../contract";
import type { Attached } from "../lib/files";
import { bytes } from "../lib/format";
import { LoginContext, useOutbox } from "../lib/login";
import { NOT_ADDING } from "../lib/outbox";
import type { Picture } from "../lib/pictures";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/*
 * Pictures and files that go with a message: picked, taken, pasted or dropped.
 * The outbox makes them ready (lib/pictures.ts and lib/files.ts), and they wait
 * in the draft like voice clips do.
 */

const NONE: readonly never[] = [];

/** The pictures and files in the draft of `to`, and adding more. `kinds`: the files the bot takes, see `Outbox`. */
export function useAttached(to: string, kinds: readonly FileKind[]) {
  const outbox = use(LoginContext)?.outbox;
  const { count, notice } = useOutbox((from) => from.adding(to), NOT_ADDING);
  return {
    pictures: useOutbox<readonly Picture[]>((from) => from.draftPictures(to), NONE),
    files: useOutbox<readonly Attached[]>((from) => from.draftFiles(to), NONE),
    /** How many are being made ready. */
    adding: count,
    /** Why something was not added, or null. */
    notice,
    add: (files: readonly File[]) => outbox?.add(to, files, kinds),
    removePicture: (pictureId: string) => outbox?.dropPicture(to, pictureId),
    removeFile: (fileId: string) => outbox?.dropFile(to, fileId),
  };
}

/**
 * The button for it, and what it opens. On a phone it is asked which of them:
 * one field does not offer them all on every Android. `takesFiles`: more than
 * pictures.
 */
export function usePicker(add: (files: readonly File[]) => void, takesFiles: boolean) {
  const photos = useRef<HTMLInputElement>(null);
  const camera = useRef<HTMLInputElement>(null);
  const files = useRef<HTMLInputElement>(null);
  const [asks, setAsks] = useState(false);
  const pick = (field: HTMLInputElement | null) => {
    setAsks(false);
    field?.click();
  };
  const field = {
    type: "file",
    hidden: true,
    onChange: ({ currentTarget }: { currentTarget: HTMLInputElement }) => {
      add([...(currentTarget.files ?? [])]);
      // Or the same one could not be picked again.
      currentTarget.value = "";
    },
  } as const;
  const what = takesFiles ? "Add pictures or files" : "Add pictures";
  const ways = [
    ["Photos", Images, photos],
    ["Camera", Camera, camera],
    ...(takesFiles ? [["File", FileText, files] as const] : []),
  ] as const;
  const button = (
    <Button
      variant="icon"
      aria-label={what}
      aria-expanded={asks}
      onMouseDown={(event) => event.preventDefault()}
      onClick={() => {
        if (window.matchMedia?.("(pointer: coarse)").matches) setAsks((before) => !before);
        else pick((takesFiles ? files : photos).current);
      }}
      className={cn("rounded-full [&>svg]:size-5", asks && "bg-white/12 text-foreground")}
    >
      {takesFiles ? <Paperclip aria-hidden /> : <ImagePlus aria-hidden />}
    </Button>
  );
  const choice = (
    <>
      <input ref={photos} {...field} accept="image/*" multiple />
      <input ref={camera} {...field} accept="image/*" capture="environment" />
      {/* Not which ones: Android greys out every file it has no type for, like a log or code. */}
      {takesFiles && <input ref={files} {...field} multiple />}
      {asks && (
        <div role="group" aria-label={`${what} from`} className="flex flex-wrap gap-1.5 px-2 pt-2 *:min-w-fit">
          {ways.map(([name, Icon, from]) => (
            <Button
              key={name}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => pick(from.current)}
              className="flex-1 rounded-full"
            >
              <Icon aria-hidden />
              {name}
            </Button>
          ))}
        </div>
      )}
    </>
  );
  return { button, choice };
}

/** Words that were copied from a document can bring a picture of themselves. */
const isWords = (data: DataTransfer) => data.types.includes("text/html") && data.getData("text/plain").trim() !== "";
const hasFiles = (event: DragEvent) => event.dataTransfer?.types.includes("Files") ?? false;

/** Pasted and dropped, anywhere on the page. Gives whether something is held over it now. */
export function useDropped(add: (files: readonly File[]) => void): boolean {
  const [over, setOver] = useState(false);
  const latest = useRef(add);
  useEffect(() => {
    latest.current = add;
  });
  useEffect(() => {
    const paste = (event: ClipboardEvent) => {
      const data = event.clipboardData;
      if (!data || data.files.length === 0 || isWords(data)) return;
      event.preventDefault();
      latest.current([...data.files]);
    };
    // Without these the browser would leave the page and open the file.
    const drag = (event: DragEvent) => {
      if (!hasFiles(event) || !event.dataTransfer) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "copy";
      setOver(true);
    };
    const leave = (event: DragEvent) => !event.relatedTarget && setOver(false);
    const drop = (event: DragEvent) => {
      setOver(false);
      if (!hasFiles(event) || !event.dataTransfer) return;
      event.preventDefault();
      latest.current([...event.dataTransfer.files]);
    };
    window.addEventListener("paste", paste);
    window.addEventListener("dragover", drag);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("paste", paste);
      window.removeEventListener("dragover", drag);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
    };
  }, []);
  return over;
}

export const DropHere = () => (
  <div className="pointer-events-none fixed inset-0 z-40 grid place-items-center bg-background/80 p-4">
    <p className="flex items-center gap-2.5 rounded-3xl border-2 border-dashed border-foreground/45 bg-card px-8 py-6 text-lg font-semibold">
      <ImagePlus aria-hidden className="size-6" />
      Drop to add
    </p>
  </div>
);

/** `2 pictures`. */
export const PicturesLine = ({ pictures }: { pictures: readonly Picture[] }) => (
  <p className="mt-0.5 flex items-center gap-1.5 text-[0.9375rem] text-muted-foreground">
    <Images aria-hidden className="size-4 shrink-0" />
    {pictures.length === 1 ? "Picture" : `${pictures.length} pictures`}
  </p>
);

/** `2 files`, or the name of the only one. */
export const FilesLine = ({ files }: { files: readonly Attached[] }) => (
  <p className="mt-0.5 flex items-center gap-1.5 text-[0.9375rem] text-muted-foreground">
    <FileText aria-hidden className="size-4 shrink-0" />
    <span className="min-w-0 wrap-anywhere">{files.length === 1 ? files[0]!.name : `${files.length} files`}</span>
  </p>
);

/** The files of a message that are on this device. */
export const FileRows = ({ files, label, remove }: {
  files: readonly Attached[];
  label: string;
  remove?: (fileId: string) => void;
}) => (
  <ul aria-label={label} className="space-y-1">
    {files.map(({ id, name, bytes: size }) => (
      <li key={id} className="flex min-h-11 items-center gap-2 rounded-xl bg-white/8 ps-3">
        <FileText aria-hidden className="size-4 shrink-0" />
        <span className="min-w-0 flex-1 py-1.5 text-[0.9375rem] leading-snug wrap-anywhere">
          {name}, <span className="whitespace-nowrap">{bytes(size)}</span>
        </span>
        {remove && (
          <button
            type="button"
            aria-label={`Remove ${name}`}
            className="grid size-11 shrink-0 place-items-center"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => remove(id)}
          >
            <X aria-hidden className="size-4" />
          </button>
        )}
      </li>
    ))}
  </ul>
);

const tile = "grid size-18 shrink-0 place-items-center overflow-hidden rounded-xl bg-white/8";

/** Those that are on this device. `adding`: how many more are coming. */
export const Previews = ({ pictures, label, adding = 0, remove }: {
  pictures: readonly Picture[];
  label: string;
  adding?: number;
  remove?: (pictureId: string) => void;
}) => (
  <ul aria-label={label} aria-busy={adding > 0} className="flex flex-wrap gap-2">
    {pictures.map(({ id }, at) => (
      <li key={id} className="relative">
        <Preview id={id} nr={at + 1} />
        {remove && (
          // The whole corner takes the tap, and only a small part of the picture is covered.
          <button
            type="button"
            aria-label={`Remove picture ${at + 1}`}
            className="absolute -end-1 -top-1 flex size-11 items-start justify-end p-1.5"
            onMouseDown={(event) => event.preventDefault()}
            onClick={() => remove(id)}
          >
            <span className="grid size-6 place-items-center rounded-full bg-background/85 text-foreground">
              <X aria-hidden className="size-4" />
            </span>
          </button>
        )}
      </li>
    ))}
    {Array.from({ length: adding }, (_, at) => (
      <li key={at} className={tile}>
        <LoaderCircle aria-hidden className="size-5 text-muted-foreground motion-safe:animate-spin" />
        <span className="sr-only">Adding it</span>
      </li>
    ))}
  </ul>
);

function Preview({ id, nr }: { id: string; nr: number }) {
  const outbox = use(LoginContext)?.outbox;
  /** Null when it is lost. */
  const [url, setUrl] = useState<string | null>();
  useEffect(() => {
    let here = true;
    let made: string | null = null;
    void outbox?.pictureOf(id).then((picture) => {
      if (!here) return;
      made = picture && URL.createObjectURL(picture);
      setUrl(made);
    });
    return () => {
      here = false;
      if (made !== null) URL.revokeObjectURL(made);
    };
  }, [outbox, id]);
  return (
    <div className={tile}>
      {url ? (
        <img src={url} alt={`Picture ${nr}`} className="size-full object-cover" />
      ) : (
        url === null && (
          <span className="grid justify-items-center gap-1 text-xs text-medium">
            <ImageOff aria-hidden className="size-5" />
            Lost
          </span>
        )
      )}
    </div>
  );
}
