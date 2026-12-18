// @ts-nocheck
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import {
  DEFAULT_OWNERSHIP_WINDOW, OWNERSHIP_WINDOWS, OWNERSHIP_WINDOW_KEY, getOwnershipWindow, setOwnershipWindow, useOwnershipWindow, windowLabel, windowShort,
} from "../ownership-window";
import { describeChange, directionOf, formatChange } from "../ownership-change";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
beforeEach(() => localStorage.clear());

describe("the window choice", () => {
  test("offers 7, 14, 30, 60 days and the season, and starts at 14 days", () => {
    expect(OWNERSHIP_WINDOWS.map((w) => w.value)).toEqual(["7", "14", "30", "60", "season"]);
    expect(DEFAULT_OWNERSHIP_WINDOW).toBe("14");
    expect(getOwnershipWindow()).toBe("14");
    expect([windowShort("30"), windowShort("season"), windowLabel("60")]).toEqual(["30d", "Season", "60 days"]);
  });

  test("is remembered, and a stored value that is not on offer is ignored", () => {
    setOwnershipWindow("30");
    expect(localStorage.getItem(OWNERSHIP_WINDOW_KEY)).toBe("30");
    expect(getOwnershipWindow()).toBe("30");
    localStorage.setItem(OWNERSHIP_WINDOW_KEY, "45");
    expect(getOwnershipWindow()).toBe("14");
    setOwnershipWindow("45" as any);
    expect(localStorage.getItem(OWNERSHIP_WINDOW_KEY)).toBe("45");   // untouched: a bad value is not written
  });

  test("every component using it follows a change at once", () => {
    const seen: string[] = [];
    const Probe = ({ id }) => { const [w] = useOwnershipWindow(); seen.push(`${id}:${w}`); return null; };
    const root = createRoot(document.createElement("div"));
    act(() => root.render(<><Probe id="roster" /><Probe id="trade" /></>));
    seen.length = 0;
    act(() => setOwnershipWindow("season"));
    expect(seen).toEqual(expect.arrayContaining(["roster:season", "trade:season"]));
    act(() => root.unmount());
  });
});

describe("wording", () => {
  test("changes are in points with a sign", () => {
    expect([formatChange(7.5), formatChange(-5), formatChange(0), formatChange(0.04), formatChange(-0.04)]).toEqual(["+7.5", "−5.0", "0.0", "0.0", "0.0"]);
    expect([directionOf(2), directionOf(-1), directionOf(0), directionOf(0.01), directionOf(null), directionOf(undefined)]).toEqual(["up", "down", "flat", "flat", "none", "none"]);
  });

  test("the hover text gives the figures, or says why there is none", () => {
    const meta = { baseline_date: "2026-11-30", earliest_date: "2026-11-20" };
    expect(describeChange({ global_pct: 20, global_change: 7.5 }, meta, "14")).toBe("20% owned across DynaStats, up 7.5 points over 14 days since Nov 30.");
    expect(describeChange({ global_pct: 5, global_change: -2 }, meta, "season")).toBe("5% owned across DynaStats, down 2.0 points over the season since Nov 30.");
    expect(describeChange({ global_pct: 5, global_change: 0 }, meta, "7")).toMatch(/unchanged over 7 days/);
    expect(describeChange({ global_pct: 5, global_change: null }, { earliest_date: "2026-12-10" }, "30")).toBe("Not enough history for 30 days yet: we started tracking on Dec 10.");
    expect(describeChange({ global_change: null }, { earliest_date: "2026-12-10" }, "season")).toMatch(/only started tracking on Dec 10/);
    expect(describeChange(undefined, {}, "14")).toBe("No ownership history yet.");
  });
});

jest.mock("@/components/ui/tooltip", () => ({
  Tooltip: ({ children }) => <>{children}</>, TooltipProvider: ({ children }) => <>{children}</>,
  TooltipTrigger: ({ children }) => <>{children}</>, TooltipContent: ({ children }) => <i data-tip>{children}</i>,
}));
import { OwnershipChange, OwnershipLine } from "@/components/player/OwnershipChange";

describe("what is shown", () => {
  const html = (el) => renderToStaticMarkup(el);
  test("a rise, a fall and no history", () => {
    expect(html(<OwnershipChange ownership={{ global_pct: 20, global_change: 7.5 }} playerId="a" />)).toMatch(/data-direction="up"[^>]*>.*\+7\.5/);
    expect(html(<OwnershipChange ownership={{ global_pct: 20, global_change: -5 }} playerId="a" />)).toMatch(/data-direction="down"[^>]*>.*−5\.0/);
    const none = html(<OwnershipChange ownership={{ global_pct: 20, global_change: null }} meta={{ earliest_date: "2026-12-10" }} playerId="a" />);
    expect(none).toMatch(/data-direction="none"[^>]*>—/);
    expect(none).toMatch(/Not enough history for 14 days yet/);
  });
  test("the window is the one chosen in the settings", () => {
    setOwnershipWindow("60");
    expect(html(<OwnershipChange ownership={{ global_pct: 20, global_change: 1 }} playerId="a" showWindow />)).toMatch(/data-window="60"[^>]*>.*60d/);
  });
  test("the line gives league and across-DS figures with the change, and nothing without data", () => {
    const line = html(<OwnershipLine ownership={{ league_pct: 12.5, global_pct: 0.3, global_change: 0.1 }} playerId="a" />);
    expect(line).toMatch(/12\.5%.*league/);
    expect(line).toMatch(/0\.3%.*DS/);
    expect(line).toMatch(/\+0\.1/);
    expect(html(<OwnershipLine ownership={undefined} playerId="a" />)).toBe("");
  });
});
