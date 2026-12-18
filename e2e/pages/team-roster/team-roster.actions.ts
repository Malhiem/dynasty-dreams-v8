import type { Page } from "@playwright/test";
import { selectors } from "./team-roster.selectors";

export async function open(page: Page, leagueId: string) {
  await page.addInitScript((id: string) => localStorage.setItem("dd_active_league_id", id), leagueId);
  await page.goto("/team");
}

export async function dropPlayer(page: Page, playerId: string) {
  await selectors.dropButton(page, playerId).click();
  await selectors.dropConfirm(page, playerId).click();
}

export async function selectTeam(page: Page, teamId: string) {
  await selectors.teamSwitcher(page).click();
  await selectors.teamOption(page, teamId).click();
}
