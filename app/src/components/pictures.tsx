import { Camera, ImageOff, ImagePlus, Images, LoaderCircle, X } from "lucide-react";
import { use, useEffect, useRef, useState } from "react";
import { LoginContext, useOutbox } from "../lib/login";
import { MAX_PICTURES, NoPicture, type Picture, prepare } from "../lib/pictures";
import { cn } from "../lib/utils";
import { Button } from "./ui/button";

/*
 * Pictures that go with a message: picked, taken, pasted or dropped. They are
 * made ready one by one (lib/pictures.ts) and wait in the draft, like voice
 * clips do.
 */

const NONE: readonly Picture[] = [];

const OTHER = "Only pictures can go with a message.";
const FULL = `${MAX_PICTURES} pictures is the most for one message. Send these, and add the rest to the next one.`;

/** A phone does not always know what a file is, and then opening it tells. */
const canBePicture = ({ type }: File) => type === "" || type.startsWith("image/");

/** The pictures in the draft of `to`, and adding more. */
export function usePictures(to: string) {
  const outbox = use(LoginContext)?.outbox;
  const pictures = useOutbox((from) => from.draftPictures(to), NONE);
  /** How many are being made ready. */
  const [adding, setAdding] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  /** One at a time: a large photo takes a lot of memory while it is open. */
  const line = useRef<Promise<void>>(Promise.resolve());

  async function addOne(file: File): Promise<string | null> {
    if (!outbox) return null;
    if (!canBePicture(file)) return OTHER;
    if (outbox.draftPictures(to).length >= MAX_PICTURES) return FULL;
    try {
      // It goes to the draft, so it is there when you went on meanwhile.
      outbox.keepPicture(to, await prepare(file));
      return null;
    } catch (error) {
      return error instanceof NoPicture ? error.message : String(error);
    }
  }
  function add(files: readonly File[]) {
    if (!outbox || files.length === 0) return;
    setNotice(null);
    setAdding((before) => before + files.length);
    line.current = line.current.then(async () => {
      const problems = new Set<string>();
      for (const file of files) {
        const problem = await addOne(file);
        if (problem !== null) problems.add(problem);
        setAdding((before) => before - 1);
      }
      if (problems.size > 0) setNotice([...problems].join(" "));
    });
  }
  return {
    pictures,
    adding,
    /** Why something was not added, or null. */
    notice,
    add,
    remove: (pictureId: string) => {
      setNotice(null);
      outbox?.dropPicture(to, pictureId);
    },
  };
}

/** The button for it, and what it opens. On a phone it is asked which of the two: one field does not offer both on every Android. */
export function usePicker(add: (files: readonly File[]) => void) {
  const photos = useRef<HTMLInputElement>(null);
  const camera = useRef<HTMLInputElement>(null);
  const [asks, setAsks] = useState(false);
  const pick = (field: HTMLInputElement | null) => {
    setAsks(false);
    field?.click();
  };
  const field = {
    type: "file",
    accept: "image/*",
    hidden: true,
    onChange: ({ currentTarget }: { currentTarget: HTMLInputElement }) => {
      add([...(currentTarget.files ?? [])]);
      // Or the same one could not be picked again.
      currentTarget.value = "";
    },
  } as const;
  const button = (
    <Button
      variant="icon"
      aria-label="Add pictures"
      aria-expanded={asks}
      onMouseDown={(event) => event.preventDefault()}
      onClick={() => {
        if (window.matchMedia?.("(pointer: coarse)").matches) setAsks((before) => !before);
        else pick(photos.current);
      }}
      className={cn("rounded-full [&>svg]:size-5", asks && "bg-white/12 text-foreground")}
    >
      <ImagePlus aria-hidden />
    </Button>
  );
  const choice = (
    <>
      <input ref={photos} {...field} multiple />
      <input ref={camera} {...field} capture="environment" />
      {asks && (
        <div role="group" aria-label="Add pictures from" className="flex gap-1.5 px-2 pt-2">
          {([["Photos", Images, photos], ["Camera", Camera, camera]] as const).map(([name, Icon, from]) => (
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
        <span className="sr-only">Adding a picture</span>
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
