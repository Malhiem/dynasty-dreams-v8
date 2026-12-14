import { expect, test } from "@playwright/test";
import { ObjectId } from "mongodb";

import { actors, dispose, league, type Actors } from "../support/access-history";
import { database } from "../support/h2h";
import { TeamRosterPage } from "../pages/team-roster/team-roster.page";

let a: Actors;
test.beforeAll(async () => { a = await actors(); });
test.afterAll(async () => { if (a) await dispose(a); });

// The manager owns team 0, which holds three players. The league allows three, so each drop opens one more spot.
test("open roster spots after a drop follow the roster, not the team list loaded with the page", async ({ page }) => {
  const l = await league(a);
  await database((db) => db.collection("leagues").updateOne({ _id: new ObjectId(l.id) }, { $set: { roster_spots: 3 } }));
  await page.context().addCookies((await a.manager.api.storageState()).cookies);
  const roster = new TeamRosterPage(page);
  const [first, second] = l.teams[0].players;

  await roster.goto(l.id);
  await roster.drop(first);
  await expect(roster.selectors.openSpotToast(page)).toContainText("1 roster spot now open");
  await roster.selectors.dismissOpenSpotToast(page).click();

  // The page still holds the team list from load (three players). Counting from it would say 1 again.
  await roster.drop(second);
  await expect(roster.selectors.openSpotToast(page)).toContainText("2 roster spots now open");
});

test("players queued for the trade block are dropped when you look at another team", async ({ page }) => {
  const l = await league(a);
  await page.context().addCookies((await a.manager.api.storageState()).cookies);
  const roster = new TeamRosterPage(page);
  const [first, second] = l.teams[0].players;

  await roster.goto(l.id);
  await roster.selectors.bullhorn(page, first).click();
  await expect(roster.selectors.batchToast(page)).toContainText("Put H2H 1 player 1 on the trade block?");

  await roster.switchTo(l.teams[1].id);
  await expect(roster.selectors.batchToast(page)).toBeHidden();

  // Back on your own team, a new bullhorn starts a fresh queue of one. It must not still hold the first player.
  await roster.switchTo(l.teams[0].id);
  await roster.selectors.bullhorn(page, second).click();
  await expect(roster.selectors.batchToast(page)).toContainText("Put H2H 1 player 2 on the trade block?");
});
