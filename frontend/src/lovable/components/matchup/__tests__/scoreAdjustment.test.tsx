// @ts-nocheck
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describeEntry, resultFor, categoryLabel } from "../scoreAdjustmentText";

let mockUser = { id: "u-commish" };
jest.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: jest.fn() } }));
// Radix ships ESM that this Jest setup does not transform; plain stand-ins are enough here.
jest.mock("@/components/ui/dialog", () => {
  const Pass = ({ children }) => <div>{children}</div>;
  return { Dialog: ({ open, children }) => (open ? <div>{children}</div> : null), DialogContent: Pass, DialogDescription: Pass,
    DialogFooter: Pass, DialogHeader: Pass, DialogTitle: Pass };
});
jest.mock("@/components/ui/button", () => ({ Button: ({ children, ...p }) => <button {...p}>{children}</button> }));
jest.mock("@/components/ui/input", () => ({ Input: (p) => <input {...p} /> }));
jest.mock("@/components/ui/textarea", () => ({ Textarea: (p) => <textarea {...p} /> }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));

import ScoreAdjustmentNotice from "../ScoreAdjustmentNotice";

const teams = [{ id: "h", name: "Home Team" }, { id: "a", name: "Away Team" }];
const league = { id: "l1", commissioner_id: "u-commish", scoring_format: "head_to_head" };
const closed = { id: "m1", status: "completed", home_team_id: "h", away_team_id: "a", home_score: 100, away_score: 90 };
const render = (props) => renderToStaticMarkup(<ScoreAdjustmentNotice teams={teams} league={league} {...props} />);

test("members see nothing on an untouched matchup", () => {
  mockUser = { id: "someone-else" };
  expect(render({ matchup: closed })).toBe("");
});

test("members get a transparency strip when the commissioner changed a score", () => {
  mockUser = { id: "someone-else" };
  const html = render({ matchup: { ...closed, intervention: {
    rescored: true, rescore_count: 1, adjusted: true, history: [{ reason: "Illegal lineup", by: "Commissioner", home: 0, away: -5 }] } } });
  expect(html).toContain("Score changed by the commissioner");
  expect(html).not.toContain("Adjust score");                       // members cannot edit
});

test("an NHL-only re-score is labelled as a stat correction", () => {
  mockUser = { id: "someone-else" };
  const html = render({ matchup: { ...closed, intervention: { rescored: true, rescore_count: 2, adjusted: false, history: [] } } });
  expect(html).toContain("Re-scored after an NHL stat correction");
  expect(html).not.toContain("commissioner after the week closed");
});

test("the commissioner gets the Adjust score button on a closed week only", () => {
  mockUser = { id: "u-commish" };
  expect(render({ matchup: closed })).toContain("Adjust score");
  expect(render({ matchup: { ...closed, status: "scheduled" } })).toBe("");
});

test("adjustment lines read in plain language", () => {
  expect(describeEntry({ home: 3, away: -5 }, "Home", "Away")).toEqual(["Home +3 pts", "Away −5 pts"]);
  expect(describeEntry({ category_adjustments: { stats: { away: { hits: -20 } }, winners: { wins: "home" } } }, "Home", "Away"))
    .toEqual(["Hits: Away −20", "Wins: awarded to Home"]);
  expect(describeEntry({ home: 0, away: 0 }, "H", "A")).toEqual(["Adjustment removed"]);
  expect(resultFor(10, 10, "H", "A")).toBe("Tie");
  expect(categoryLabel("power_play_points")).toBe("Power Play Points");
});
