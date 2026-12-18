/** How a stored settings value reads in the history list. */
export const showValue = (v: unknown): string =>
  v === null || v === undefined ? "not set" : typeof v === "object" ? JSON.stringify(v) : String(v);
