// @ts-nocheck
// Pick trades sent by, or waiting on, my team. The team a trade is waiting on
// can accept, decline, or edit it. Editing opens the trade maker on the team
// page with the trade's current assets filled in; sending the edit returns the
// trade to the other team to accept.
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";
import api from "@/lib/api";
import { Card, CardContent } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useTradeBuilder } from "@/lovable/state/TradeBuilderContext";
import { deadlineText } from "@/lovable/lib/tradeDeadline";

const assetLabel = (a) =>
  a.type === "pick"
    ? `${a.year || ""} round ${a.round || "?"} pick${a.original_team_name ? ` (${a.original_team_name})` : ""}`.trim()
    : a.player_name || `Player ${a.player_id}`;

const sideText = (assets) => (assets && assets.length ? assets.map(assetLabel).join(", ") : "nothing");

export function PickTradesPanel({ leagueId, myTeam, leagueTeams, reloadKey = 0 }) {
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(null);
  const builder = useTradeBuilder();
  const navigate = useNavigate();

  const load = useCallback(async () => {
    if (!leagueId) return;
    try {
      const { data } = await api.get(`/drafts/${leagueId}/pick-trades/pending`);
      setRows((data?.pending || []).filter((t) => t.involves_me));
    } catch {
      setRows([]);
    }
  }, [leagueId]);

  useEffect(() => { load(); }, [load, reloadKey]);

  if (!rows.length) return null;

  const act = async (trade, action) => {
    setBusy(`${trade.trade_id}:${action}`);
    try {
      await api.post(`/drafts/${leagueId}/pick-trade/${trade.trade_id}/${action}`);
      toast.success(action === "accept" ? "Trade accepted" : "Trade declined");
      await load();
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Could not update the trade");
    } finally {
      setBusy(null);
    }
  };

  const edit = (trade) => {
    const otherId = trade.proposer_team_id === myTeam?.id ? trade.receiver_team_id : trade.proposer_team_id;
    const other = (leagueTeams || []).find((t) => t.id === otherId);
    if (!myTeam || !other) {
      toast.error("Could not find the other team");
      return;
    }
    builder.startEditPickTrade({
      leagueId,
      trade,
      myTeam: { id: myTeam.id, name: myTeam.name, owner_id: myTeam.owner_id },
      otherTeam: { id: other.id, name: other.name, owner_id: other.owner_id, owner_name: other.owner_name },
    });
    navigate(`/team?team=${other.id}`);
  };

  return (
    <div className="space-y-3" data-testid="pick-trades-panel">
      <h3 className="text-sm font-bold">Pick trades</h3>
      {rows.map((t) => {
        const iAmSender = t.proposer_team_id === myTeam?.id;
        const awaitingMe = t.can_respond;
        const waitingLabel =
          t.status === "pending_draft_review"
            ? "In league review"
            : awaitingMe
              ? "Waiting on you"
              : "Waiting on the other team";
        return (
          <Card key={t.trade_id} data-testid={`pick-trade-${t.trade_id}`}>
            <CardContent className="p-4 space-y-2">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-sm font-semibold">
                  {t.proposer_team_name} → {t.receiver_team_name}
                </span>
                <Badge variant={awaitingMe ? "default" : "secondary"} data-testid={`pick-trade-status-${t.trade_id}`}>
                  {waitingLabel}
                </Badge>
                <span className="text-[11px] text-muted-foreground" data-testid={`pick-trade-deadline-${t.trade_id}`}>
                  {deadlineText(t.response_expires_at)}
                </span>
                {t.revision > 0 && <span className="text-[11px] text-muted-foreground">edited {t.revision}×</span>}
                <span className="text-[11px] text-muted-foreground ml-auto">
                  {iAmSender ? "You sent this" : "Sent to you"}
                </span>
              </div>
              <p className="text-xs text-muted-foreground">
                {t.proposer_team_name} gives: {sideText(t.proposer_assets)}. {t.receiver_team_name} gives:{" "}
                {sideText(t.receiver_assets)}.
              </p>
              {awaitingMe && (
                <div className="flex gap-2">
                  <Button size="sm" disabled={!!busy} onClick={() => act(t, "accept")} data-testid={`pick-trade-accept-${t.trade_id}`}>
                    Accept
                  </Button>
                  <Button size="sm" variant="outline" disabled={!!busy} onClick={() => edit(t)} data-testid={`pick-trade-edit-${t.trade_id}`}>
                    Edit
                  </Button>
                  <Button size="sm" variant="ghost" disabled={!!busy} onClick={() => act(t, "decline")} data-testid={`pick-trade-decline-${t.trade_id}`}>
                    Decline
                  </Button>
                </div>
              )}
            </CardContent>
          </Card>
        );
      })}
    </div>
  );
}
