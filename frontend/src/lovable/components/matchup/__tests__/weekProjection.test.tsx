// @ts-nocheck
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { PlayerProjectionLine, TeamProjectionLine } from "../ProjectionResult";
import { projectionNote, rateBasisText, signed, type PlayerProjection } from "../weekProjection";

const player = (over: Partial<PlayerProjection> = {}): PlayerProjection => ({
  player_id: "p1", scheduled_games: 4, expected_games: 4, games_played: 4,
  projected: 20, actual: 26, difference: 6, result: "exceeded", note: null, ...over,
});

test("signed shows direction and uses a real minus sign", () => {
  expect(signed(6)).toBe("+6.0");
  expect(signed(-2.55)).toBe("−2.5");
  expect(signed(0)).toBe("0.0");
});

test("notes explain a goalie's back-to-back and unavailable players", () => {
  expect(projectionNote(player({ note: "back_to_back", expected_games: 3 }))).toBe("Back-to-back: 3 of 4 games");
  expect(projectionNote(player({ note: "injured" }))).toBe("Injured: not projected");
  expect(projectionNote(player({ note: "suspended" }))).toBe("Suspended: not projected");
  expect(projectionNote(player())).toBeNull();
});

test("day-to-day players and early-season rates are explained", () => {
  expect(projectionNote(player({ note: "day_to_day", expected_games: 2 }))).toBe("Day-to-day: about 2 of 4 games");
  expect(rateBasisText(player({ rate_basis: "blend", current_season_weight: 0.25 }))).toBe("Mix of last season (75%) and this season");
  expect(rateBasisText(player({ rate_basis: "previous" }))).toBe("Based on last season's rate");
  expect(rateBasisText(player({ rate_basis: "current" }))).toBeNull();
});

test("a player line shows the difference, the projection and the verdict", () => {
  const html = renderToStaticMarkup(<PlayerProjectionLine proj={player({ result: "below", difference: -4.2, projected: 20.7 })} />);
  expect(html).toContain('data-result="below"');
  expect(html).toContain("−4.2");
  expect(html).toContain("Proj 20.7");
});

test("a team line names whether the team exceeded, met or fell short", () => {
  const html = renderToStaticMarkup(<TeamProjectionLine proj={{ team_id: "t", players: {}, projected: 116, actual: 108.3, result: "below" }} />);
  expect(html).toContain("Below");
  expect(html).toContain("Proj 116.0 (−7.7)");
});
