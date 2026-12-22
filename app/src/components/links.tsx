import { ArrowLeft, ExternalLink, LayoutGrid } from "lucide-react";
import type { ReactNode } from "react";
import { homeHref, type Look, PICKER_HREF } from "../lib/router";
import { cn } from "../lib/utils";
import { buttonVariants } from "./ui/button";

/** Everything you can do still happens in Discord, and the link says so. */
export function DiscordLink({
  href,
  children = "Open in Discord",
  variant = "outline",
  className,
}: {
  href: string;
  children?: ReactNode;
  variant?: "outline" | "ghost";
  className?: string;
}) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className={cn(buttonVariants({ variant }), className)}
    >
      {children}
      <ExternalLink aria-hidden />
    </a>
  );
}

export function BackLink({ look }: { look: Look }) {
  return (
    <a href={homeHref(look)} aria-label="Back to home" className={buttonVariants({ variant: "icon" })}>
      <ArrowLeft aria-hidden />
    </a>
  );
}

export function PickerLink() {
  return (
    <a href={PICKER_HREF} aria-label="Other looks" title="Other looks" className={buttonVariants({ variant: "icon" })}>
      <LayoutGrid aria-hidden />
    </a>
  );
}
