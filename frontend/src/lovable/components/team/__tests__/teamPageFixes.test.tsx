// @ts-nocheck
/**
 * Two bugs on the Team page:
 *  1. After a drop, "open roster spots" came from the team list in context, which a drop never refreshes.
 *  2. The queue of players waiting to go on the trade block survived a change of team or league.
 */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { openRosterSpots } from "../openRosterSpots";
import { useTradeBlockBatch, TRADE_BLOCK_TOAST_ID } from "../useTradeBlockBatch";

jest.mock("sonner", () => ({ toast: { dismiss: jest.fn(), success: jest.fn(), error: jest.fn() } }));
import { toast } from "sonner";

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

describe("open roster spots after a drop", () => {
  const players = (n) => ({ data: { players: Array.from({ length: n }, (_, i) => ({ player_id: String(i) })) } });

  test("counts the roster the server has, for the team that dropped", async () => {
    const api = { get: jest.fn().mockResolvedValue(players(19)) };
    expect(await openRosterSpots(api, "team-1", 20, 99)).toBe(1);
    expect(api.get).toHaveBeenCalledWith("/roster/team-1");
  });

  test("a second drop is counted from the roster as it now is, not from the count before the first", async () => {
    // Context still says 20 on the roster (never refreshed), so the old maths said 1 spot open after each drop.
    const stale = 20 - 1;
    const api = { get: jest.fn().mockResolvedValueOnce(players(19)).mockResolvedValueOnce(players(18)) };
    expect(await openRosterSpots(api, "t", 20, stale)).toBe(1);
    expect(await openRosterSpots(api, "t", 20, stale)).toBe(2);
  });

  test("a roster that is still full has no open spots, and never a negative number", async () => {
    expect(await openRosterSpots({ get: jest.fn().mockResolvedValue(players(20)) }, "t", 20, 5)).toBe(0);
    expect(await openRosterSpots({ get: jest.fn().mockResolvedValue(players(23)) }, "t", 20, 5)).toBe(0);
  });

  test("falls back to the caller's count only when the roster request fails", async () => {
    const down = { get: jest.fn().mockRejectedValue(new Error("network")) };
    expect(await openRosterSpots(down, "t", 20, 18)).toBe(2);
    expect(await openRosterSpots({ get: jest.fn().mockResolvedValue({ data: {} }) }, "t", 20, 18)).toBe(20);
  });
});

describe("the trade-block queue", () => {
  let root, container, handle;
  const Probe = ({ league, team }) => { handle = useTradeBlockBatch(league, team); return null; };
  const show = (league, team) => act(() => { root.render(<Probe league={league} team={team} />); });

  beforeEach(() => {
    container = document.createElement("div");
    root = createRoot(container);
    toast.dismiss.mockClear();
  });
  afterEach(() => act(() => root.unmount()));

  const queue = () => {
    handle.batchRef.current.set("p1", { id: "p1", name: "Queued Player" });
    handle.ownershipRef.current.p1 = { pct: 40 };
  };

  test("a queue is kept while the same team in the same league stays selected", () => {
    show("L1", "T1");
    queue();
    show("L1", "T1");
    expect(handle.batchRef.current.size).toBe(1);
  });

  test("switching team empties the queue and closes its toast", () => {
    show("L1", "T1");
    queue();
    toast.dismiss.mockClear();
    show("L1", "T2");
    expect(handle.batchRef.current.size).toBe(0);
    expect(handle.ownershipRef.current).toEqual({});
    expect(toast.dismiss).toHaveBeenCalledWith(TRADE_BLOCK_TOAST_ID);
  });

  test("switching league empties the queue, so nothing queued for one league is submitted for another", () => {
    show("L1", "T1");
    queue();
    show("L2", "T9");
    expect(handle.batchRef.current.size).toBe(0);
  });

  test("the same refs are handed back each render (the toast keeps working across renders)", () => {
    show("L1", "T1");
    const first = handle.batchRef;
    show("L1", "T1");
    expect(handle.batchRef).toBe(first);
    expect(handle.toastId).toBe(TRADE_BLOCK_TOAST_ID);
  });
});
