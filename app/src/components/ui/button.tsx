import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "../../lib/utils";

/** Also for links that should look like a button. Never under 44 px high. */
export const buttonVariants = cva(
  "inline-flex min-h-11 items-center justify-center gap-2 rounded-[0.8125rem] text-[0.9375rem] font-semibold transition-colors disabled:opacity-60 [&>svg]:size-4 [&>svg]:shrink-0",
  {
    variants: {
      variant: {
        /** Only where something needs the owner. */
        need: "bg-need px-4 text-need-ink hover:bg-need/90",
        primary: "bg-foreground px-4 text-background hover:bg-foreground/90",
        soft: "bg-white/8 px-4 hover:bg-white/12",
        ghost: "px-3 font-medium text-medium hover:bg-white/5",
        icon: "size-11 shrink-0 text-muted-foreground hover:bg-white/5 hover:text-foreground [&>svg]:size-6",
      },
    },
    defaultVariants: { variant: "soft" },
  },
);

export function Button({
  className,
  variant,
  type = "button",
  ...props
}: ComponentProps<"button"> & VariantProps<typeof buttonVariants>) {
  return <button type={type} className={cn(buttonVariants({ variant }), className)} {...props} />;
}
