/**
 * Class-string helpers for the chrome. The React original builds its class
 * names with `cn()` (clsx + tailwind-merge) and shadcn's `buttonVariants`
 * (class-variance-authority). The port keeps the exact same class strings;
 * these helpers only join them. There is no tailwind-merge: templates never
 * pass a class that conflicts with a base class, except where noted (the
 * call sites drop the overridden base class themselves).
 */

export type ClassValue = string | false | null | undefined | 0;

/** Join the truthy class strings (clsx for the cases the original uses). */
export function cn(...inputs: ClassValue[]): string {
  let out = '';
  for (const c of inputs) {
    if (!c) continue;
    out = out ? `${out} ${c}` : c;
  }
  return out;
}

export type ButtonVariant = 'default' | 'destructive' | 'outline' | 'secondary' | 'ghost' | 'link';
export type ButtonSize = 'default' | 'sm' | 'lg' | 'icon';

const BUTTON_BASE =
  'inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-md text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0';

const BUTTON_VARIANT: Record<ButtonVariant, string> = {
  default: 'bg-primary text-primary-foreground shadow hover:bg-primary/90',
  destructive: 'bg-destructive text-destructive-foreground shadow-sm hover:bg-destructive/90',
  outline: 'border border-input bg-background shadow-sm hover:bg-accent hover:text-accent-foreground',
  secondary: 'bg-secondary text-secondary-foreground shadow-sm hover:bg-secondary/80',
  ghost: 'hover:bg-accent hover:text-accent-foreground',
  link: 'text-primary underline-offset-4 hover:underline',
};

const BUTTON_SIZE: Record<ButtonSize, string> = {
  default: 'h-9 px-4 py-2',
  sm: 'h-8 rounded-md px-3 text-xs',
  lg: 'h-10 rounded-md px-8',
  icon: 'h-9 w-9',
};

/**
 * Port of the original's `components/ui/button.tsx` (`buttonVariants`).
 * `extra` is appended; where the original's `className` overrode a base class
 * through tailwind-merge (e.g. `h-7 w-7` on an `icon` button), pass
 * `{ omit: ['h-9', 'w-9'] }` to drop the base classes it replaced.
 */
export function buttonVariants(
  variant: ButtonVariant = 'default',
  size: ButtonSize = 'default',
  extra = '',
  omit: readonly string[] = [],
): string {
  let cls = `${BUTTON_BASE} ${BUTTON_VARIANT[variant]} ${BUTTON_SIZE[size]}`;
  if (omit.length) cls = cls.split(' ').filter((c) => !omit.includes(c)).join(' ');
  return extra ? `${cls} ${extra}` : cls;
}
