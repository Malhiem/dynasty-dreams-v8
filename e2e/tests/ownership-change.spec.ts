import { expect, test } from "@playwright/test";

import { actors, dispose, league, type Actors } from "../support/access-history";
import { database, result } from "../support/h2h";
import { OwnershipChangePage } from "../pages/ownership-change/ownership-change.page";

let a: Actors;
test.beforeAll(async () => { a = await actors(); });
test.afterAll(async () => { if (a) await dispose(a); });

const dayStamp = (daysAgo: number) => new Date(Date.now() - daysAgo * 86400000).toISOString().slice(0, 10);

// Gives a player a snapshot `daysAgo` days back from which today's across-DynaStats figure has moved by `change` points.
async function seedHistory(leagueId: string, playerId: string, daysAgo: number, change: number) {
  const now = await result(await a.manager.api.post("/api/players/ownership-bulk", { data: { player_ids: [playerId], league_id: leagueId } }));
  const baseline = Math.round((now.ownership[playerId].global_pct - change) * 10) / 10;
  await database((db) => db.collection("ownership_snapshots").insertOne({ player_id: playerId, snapshot_date: dayStamp(daysAgo), global_pct: baseline }));
}

test("the change follows the window picked in the settings cog, on the roster, player card, trade builder and trade block", async ({ page }) => {
  const l = await league(a);
  const [pid] = l.teams[0].players;
  await database((db) => db.collection("ownership_snapshots").deleteMany({}));
  await seedHistory(l.id, pid, 14, -5);   // across DynaStats it is 5.0 points lower than 14 days ago
  await seedHistory(l.id, pid, 7, 2);     // and 2.0 points higher than a week ago
  await result(await a.manager.api.post("/api/trade-block", { data: { league_id: l.id, team_id: l.teams[0].id, item_type: "player", player_id: pid, looking_for: [] } }));
  await page.context().addCookies((await a.manager.api.storageState()).cookies);
  const own = new OwnershipChangePage(page);

  // Roster: 14 days is the default.
  await own.goto(l.id, "/team");
  await expect(own.selectors.rosterCell(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveText("−5.0");
  await expect(own.selectors.rosterCell(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveAttribute("data-window", "14");

  // One choice in the cog changes it everywhere.
  await own.choose("7");
  await expect(own.selectors.rosterCell(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveText("+2.0");
  await expect(page.getByTestId("app-preferences-menu")).toBeHidden();
  await own.selectors.cog(page).click();
  await expect(own.selectors.activeWindow(page, "7")).toBeVisible();
  await page.keyboard.press("Escape");

  // Player card
  await own.selectors.playerRow(page, pid).getByText("H2H 1 player 1").first().click();
  await expect(own.selectors.playerCardOwnership(page).getByTestId(`ownership-change-${pid}`)).toHaveText("+2.0");
  await page.keyboard.press("Escape");

  // Trade builder
  await own.selectors.tradeButton(page, pid).click();
  await expect(own.selectors.tradeAsset(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveText("+2.0");

  // Trade block (remembered across pages)
  await page.goto("/trade-block");
  await expect(own.selectors.tradeBlockOwnership(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveText("+2.0");
  await own.choose("14");
  await expect(own.selectors.tradeBlockOwnership(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveText("−5.0");
});

test("a window with too little history shows a dash instead of a made-up number, and the waiver pool's column names the window", async ({ page }) => {
  const l = await league(a);
  const [pid] = l.teams[0].players;
  await database((db) => db.collection("ownership_snapshots").deleteMany({}));
  await seedHistory(l.id, pid, 9, 1);     // we have only started tracking 9 days ago
  await page.context().addCookies((await a.manager.api.storageState()).cookies);
  const own = new OwnershipChangePage(page);

  await own.goto(l.id, "/team");
  await expect(own.selectors.rosterCell(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveText("—");   // 14 days is longer than our history
  await own.selectors.rosterCell(page, pid).getByTestId(`ownership-change-${pid}`).hover();
  await expect(page.getByRole("tooltip").first()).toContainText("Not enough history for 14 days yet");
  await own.choose("7");
  await expect(own.selectors.rosterCell(page, pid).getByTestId(`ownership-change-${pid}`)).toHaveText("+1.0");

  // Waiver pool
  await page.goto("/players");
  await expect(own.selectors.poolHeader(page, "% Chg 7d")).toBeVisible();
  await own.choose("30");
  await expect(own.selectors.poolHeader(page, "% Chg 30d")).toBeVisible();
  await expect(own.selectors.anyChange(page).first()).toHaveAttribute("data-window", "30");
});
