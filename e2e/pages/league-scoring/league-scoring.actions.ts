import type { Page } from "@playwright/test";
import { leagueScoringSelectors as selectors } from "./league-scoring.selectors";

export async function openLeaguePage(page: Page, leagueId: string, path: string) {
  await page.addInitScript((id) => localStorage.setItem("dd_active_league_id", id), leagueId);
  await page.goto(path);
}

/** Picks a scoring format and confirms the change dialog the app shows before a format changes.
 *  Choosing the format the league already has opens no dialog. */
export async function selectFormat(page: Page, label: string) {
  await selectors.format(page, label).click();
  const confirm = page.getByTestId("confirm-league-change-ok");
  if (await confirm.waitFor({ state: "visible", timeout: 2000 }).then(() => true, () => false)) await confirm.click();
}
