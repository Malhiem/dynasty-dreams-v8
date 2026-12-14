import type { Page } from "@playwright/test";
import { selectors } from "./ownership-change.selectors";

export async function open(page: Page, leagueId: string, path: string) {
  await page.addInitScript((id: string) => localStorage.setItem("dd_active_league_id", id), leagueId);
  await page.goto(path);
}

export async function chooseWindow(page: Page, value: string) {
  await selectors.cog(page).click();
  await selectors.windowOption(page, value).click();
}
