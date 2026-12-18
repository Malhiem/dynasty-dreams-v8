import { useCallback, useSyncExternalStore } from "react";

/**
 * Which window the ownership change is measured over (7, 14, 30, 60 days or the season).
 * One setting shared by every screen, chosen in the app preferences cog and remembered in this browser.
 */
export const OWNERSHIP_WINDOWS = [
  { value: "7", label: "7 days", short: "7d" },
  { value: "14", label: "14 days", short: "14d" },
  { value: "30", label: "30 days", short: "30d" },
  { value: "60", label: "60 days", short: "60d" },
  { value: "season", label: "Season", short: "Season" },
] as const;

export type OwnershipWindow = (typeof OWNERSHIP_WINDOWS)[number]["value"];
export const DEFAULT_OWNERSHIP_WINDOW: OwnershipWindow = "14";
export const OWNERSHIP_WINDOW_KEY = "ds_ownership_window";

const isWindow = (v: unknown): v is OwnershipWindow => OWNERSHIP_WINDOWS.some((w) => w.value === v);
export const windowShort = (w: string) => OWNERSHIP_WINDOWS.find((x) => x.value === w)?.short ?? `${w}d`;
export const windowLabel = (w: string) => OWNERSHIP_WINDOWS.find((x) => x.value === w)?.label ?? `${w} days`;

const listeners = new Set<() => void>();

export function getOwnershipWindow(): OwnershipWindow {
  try {
    const v = localStorage.getItem(OWNERSHIP_WINDOW_KEY);
    if (isWindow(v)) return v;
  } catch { /* storage unavailable: use the default */ }
  return DEFAULT_OWNERSHIP_WINDOW;
}

// Only set when the browser would not save the choice, so it still applies for the life of the page.
let memory: OwnershipWindow | null = null;

export function setOwnershipWindow(value: OwnershipWindow): void {
  if (!isWindow(value)) return;
  try { localStorage.setItem(OWNERSHIP_WINDOW_KEY, value); memory = null; } catch { memory = value; }
  listeners.forEach((l) => l());
}

const read = (): OwnershipWindow => memory ?? getOwnershipWindow();

function subscribe(cb: () => void) {
  listeners.add(cb);
  const onStorage = (e: StorageEvent) => { if (e.key === OWNERSHIP_WINDOW_KEY) cb(); };
  window.addEventListener("storage", onStorage);   // another tab changed it
  return () => { listeners.delete(cb); window.removeEventListener("storage", onStorage); };
}

export function useOwnershipWindow(): [OwnershipWindow, (v: OwnershipWindow) => void] {
  const value = useSyncExternalStore(subscribe, read, read);
  return [value, useCallback((v: OwnershipWindow) => setOwnershipWindow(v), [])];
}
