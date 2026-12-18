import type { Page } from "@playwright/test";
import { selectors } from "./ownership-change.selectors";
import { chooseWindow, open } from "./ownership-change.actions";

export class OwnershipChangePage {
  readonly selectors = selectors;
  constructor(private readonly page: Page) {}
  goto(leagueId: string, path: string) { return open(this.page, leagueId, path); }
  choose(value: string) { return chooseWindow(this.page, value); }
}
