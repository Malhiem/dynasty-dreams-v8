/**
 * Roster spots open after a drop.
 *
 * The count comes from the server because the team list held in context is not refreshed by a drop; going by it, a
 * second drop in the same session counts against the roster size from before the first. `fallbackCount` is only used if
 * the roster request fails.
 */
export async function openRosterSpots(
  api: { get: (url: string) => Promise<{ data?: { players?: unknown[] } }> },
  teamId: string,
  maxRoster: number,
  fallbackCount: number,
): Promise<number> {
  let count = fallbackCount;
  try {
    count = ((await api.get(`/roster/${teamId}`)).data?.players || []).length;
  } catch {
    /* keep the fallback */
  }
  return Math.max(0, maxRoster - count);
}
