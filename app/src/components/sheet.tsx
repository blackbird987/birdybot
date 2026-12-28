import { X } from "lucide-react";
import { type ReactNode, type Ref, type RefObject, useEffect, useId, useRef, useState } from "react";
import { closeTo } from "../lib/router";
import { Button } from "./ui/button";

/** A sheet that a button on the page opens. */
export function useSheet() {
  const dialog = useRef<HTMLDialogElement>(null);
  /** How often it was opened. As a key it makes what is in the sheet start anew, and at 0 there is nothing in it. */
  const [opened, setOpened] = useState(0);
  return {
    dialog,
    opened,
    open: () => {
      setOpened((n) => n + 1);
      dialog.current?.showModal();
    },
    close: () => dialog.current?.close(),
  };
}

/**
 * Something on top of the page `under`. The address says whether it is open,
 * so the browser's Back closes it.
 */
export function useOnTop(open: boolean, under: string) {
  const dialog = useRef<HTMLDialogElement>(null);
  /** Closing is under way, and must not be asked for twice. */
  const closing = useRef(false);
  useEffect(() => {
    closing.current = false;
    const sheet = dialog.current;
    if (!sheet || sheet.open === open) return;
    if (open) sheet.showModal();
    else sheet.close();
  }, [open]);
  const close = () => {
    if (!open || closing.current) return;
    closing.current = true;
    closeTo(under);
  };
  return {
    dialog,
    close,
    // The address decides, so Escape asks for that instead of closing it here.
    onCancel: (event: { preventDefault(): void }) => {
      event.preventDefault();
      close();
    },
    onClose: close,
  };
}

/**
 * The frame of everything that opens on top of a page: what it is, a way to
 * close it, and room for the rest that scrolls. Without children it is empty.
 */
export function Sheet({ dialog, title, line, close, onCancel, onClose, children }: {
  dialog: RefObject<HTMLDialogElement | null>;
  title: string;
  line: ReactNode;
  /** Asked for with the cross, or with a tap next to the sheet. */
  close: () => void;
  onCancel?: (event: { preventDefault(): void }) => void;
  onClose?: () => void;
  children?: ReactNode;
}) {
  const heading = useId();
  return (
    <dialog
      ref={dialog}
      aria-labelledby={heading}
      onCancel={onCancel}
      onClose={onClose}
      onClick={(event) => {
        // What is in the sheet covers all of it, so this is next to it.
        if (event.target === event.currentTarget) close();
      }}
      className="sheet"
    >
      {children && (
        // Not like what is around the button that opened it.
        <div className="pointer-events-auto flex max-h-[inherit] flex-col text-start text-base font-normal whitespace-normal">
          <div className="flex items-start gap-3 py-2 ps-5 pe-3">
            <div className="min-w-0 flex-1 py-2">
              <h2 id={heading} className="line-clamp-2 text-[1.0625rem] leading-snug font-bold tracking-[-0.02em] wrap-anywhere">
                {title}
              </h2>
              <p className="line-clamp-2 text-sm text-muted-foreground wrap-anywhere">{line}</p>
            </div>
            <Button variant="icon" aria-label="Close" onClick={close}>
              <X aria-hidden />
            </Button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 pb-[max(1.25rem,env(safe-area-inset-bottom))]">
            {children}
          </div>
        </div>
      )}
    </dialog>
  );
}

/** What there is to choose in a sheet. */
export const SheetRows = ({ children }: { children: ReactNode }) => (
  <ul className="divided overflow-hidden rounded-[1.125rem] bg-card">{children}</ul>
);

/** One of them, with something about it at the end. */
export const SheetRow = ({ name, disabled, onClick, ref, children }: {
  name: string;
  disabled: boolean;
  onClick(): void;
  ref?: Ref<HTMLButtonElement>;
  children?: ReactNode;
}) => (
  <li>
    <button
      ref={ref}
      type="button"
      disabled={disabled}
      onClick={onClick}
      className="flex min-h-14 w-full items-center gap-3 px-4 py-2.5 text-start font-semibold hover:bg-muted disabled:opacity-60"
    >
      <span className="min-w-0 flex-1">{name}</span>
      <span className="text-[0.9375rem] font-normal text-medium tabular-nums empty:hidden">{children}</span>
    </button>
  </li>
);
