import type { Page } from "@playwright/test";
import { selectors } from "./team-roster.selectors";
import { open, dropPlayer, selectTeam } from "./team-roster.actions";

export class TeamRosterPage {
  readonly selectors = selectors;
  constructor(private readonly page: Page) {}
  goto(leagueId: string) { return open(this.page, leagueId); }
  drop(playerId: string) { return dropPlayer(this.page, playerId); }
  switchTo(teamId: string) { return selectTeam(this.page, teamId); }
}
