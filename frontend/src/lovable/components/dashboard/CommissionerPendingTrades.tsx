// @ts-nocheck
import { useEffect, useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Shield, ChevronDown, ChevronUp, ArrowRightLeft, Eye, CheckCircle2 } from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import TeamLink from "@/lovable/components/TeamLink";
import { useActiveLeague } from "@/hooks/use-active-league";

/**
 * CommissionerPendingTrades — the viewed team's trades that are still open (`/leagues/{id}/pending-trades`).
 * Opening a trade's details is recorded in the league activity feed (`POST /trades/{id}/commissioner-view`).
 * A trade in its review window can be cancelled by the commissioner, and one held at the veto threshold can be let
 * through (`POST /trades/{id}/veto-decision`). A trade still waiting on the other team has no commissioner action:
 * the commissioner cannot accept for a team.
 * Renders null if the team has no open trades.
 */
const CommissionerPendingTrades = ({ teamId, teamName }: { teamId: string; teamName: string }) => {
  const { league } = useActiveLeague();
  const [allTrades, setAllTrades] = useState([]);
  const [loaded, setLoaded] = useState(false);

  const [isOpen, setIsOpen] = useState(false);
  const [viewConfirmTradeId, setViewConfirmTradeId] = useState<string | null>(null);
  const [viewingTradeId, setViewingTradeId] = useState<string | null>(null);
  const [confirmedTrades, setConfirmedTrades] = useState<Set<string>>(new Set());
  const [decision, setDecision] = useState<{ tradeId: string; decision: "cancel" | "allow" } | null>(null);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    if (!league?.id) return;
    let cancelled = false;
    api
      .get(`/leagues/${league.id}/pending-trades`)
      .then(({ data }) => {
        if (cancelled) return;
        setAllTrades(data?.pending_trades || []);
        setLoaded(true);
      })
      .catch(() => setLoaded(true));
    return () => {
      cancelled = true;
    };
  }, [league?.id, reload]);

  // Filter to only trades involving THIS team (as proposer, target, or party).
  const teamTrades = allTrades.filter((t) => {
    if (t.proposer_team_id === teamId) return true;
    if (t.target_team_id === teamId) return true;
    if (Array.isArray(t.parties)) {
      return t.parties.some((p) => p.team_id === teamId);
    }
    return false;
  });
  const activeTrades = teamTrades;

  const summarize = (t) => {
    const offered = (t.assets_offered || []).slice(0, 2).map((a) => a.player_name).filter(Boolean);
    const requested = (t.assets_requested || []).slice(0, 2).map((a) => a.player_name).filter(Boolean);
    if (!offered.length && !requested.length) return "Picks / FAAB";
    return `${offered.join(", ") || "—"} for ${requested.join(", ") || "—"}`;
  };

  const tradeDate = (t) => {
    if (!t.submitted_at) return "—";
    try {
      return new Date(t.submitted_at).toLocaleDateString();
    } catch {
      return "—";
    }
  };

  const handleViewConfirm = (tradeId: string) => setViewConfirmTradeId(tradeId);
  // Details open only once the server has recorded the view, so the "logged" promise in the dialog is true.
  const handleViewApproved = async () => {
    const tradeId = viewConfirmTradeId;
    setViewConfirmTradeId(null);
    if (!tradeId) return;
    try {
      await api.post(`/trades/${tradeId}/commissioner-view`);
      setConfirmedTrades((prev) => new Set([...prev, tradeId]));
      setViewingTradeId(tradeId);
      toast.info("Trade view logged in the league activity feed.");
    } catch (e) {
      toast.error("Couldn't open the trade", { description: e?.response?.data?.detail || e?.message });
    }
  };

  const handleDecisionApproved = async () => {
    const pending = decision;
    setDecision(null);
    if (!pending) return;
    try {
      await api.post(`/trades/${pending.tradeId}/veto-decision`, { decision: pending.decision });
      toast.success(pending.decision === "cancel" ? "Trade cancelled" : "Trade allowed to process");
      setViewingTradeId(null);
      setReload((n) => n + 1);
    } catch (e) {
      toast.error("Couldn't update the trade", { description: e?.response?.data?.detail || e?.message });
    }
  };

  // Don't render until we know the answer — and don't render at all when
  // there are zero pending trades for this team.
  if (!loaded || activeTrades.length === 0) return null;

  const viewingTrade = teamTrades.find((t) => (t._id || t.id) === viewingTradeId);

  return (
    <>
      <Collapsible open={isOpen} onOpenChange={setIsOpen}>
        <Card className="border-primary/30 bg-primary/5" data-testid="commissioner-pending-trades">
          <CollapsibleTrigger asChild>
            <CardHeader className="pb-3 cursor-pointer hover:bg-primary/10 transition-colors rounded-t-lg">
              <div className="flex items-center justify-between">
                <CardTitle className="text-sm flex items-center gap-2">
                  <Shield className="h-4 w-4 text-primary" />
                  <span className="text-primary">Commissioner: Pending Trades</span>
                  <Badge variant="secondary" className="text-[10px]">
                    {activeTrades.length} pending
                  </Badge>
                </CardTitle>
                {isOpen ? (
                  <ChevronUp className="h-4 w-4 text-muted-foreground" />
                ) : (
                  <ChevronDown className="h-4 w-4 text-muted-foreground" />
                )}
              </div>
            </CardHeader>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <CardContent className="space-y-3 pt-0">
              {activeTrades.map((trade) => {
                const tid = trade._id || trade.id;
                const fromName = trade.proposer_team_name || "?";
                const toName = trade.target_team_name || "?";
                return (
                  <div
                    key={tid}
                    className="flex items-center justify-between p-3 rounded-lg bg-secondary/30 border border-border/50"
                    data-testid={`commissioner-pending-trade-${tid}`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2 mb-1">
                        <ArrowRightLeft className="h-3.5 w-3.5 text-accent" />
                        {confirmedTrades.has(tid) ? (
                          <p className="text-sm font-medium truncate">
                            <TeamLink name={fromName} /> ↔ <TeamLink name={toName} />
                          </p>
                        ) : (
                          <p className="text-sm font-medium text-muted-foreground">
                            Pending Trade
                          </p>
                        )}
                      </div>
                      {confirmedTrades.has(tid) ? (
                        <>
                          <p className="text-xs text-muted-foreground truncate">{summarize(trade)}</p>
                          <p className="text-[10px] text-muted-foreground mt-0.5">
                            Proposed: {tradeDate(trade)} · {trade.status === "pending" ? "In league review" : "Waiting on the other team — no commissioner action"}
                          </p>
                        </>
                      ) : (
                        <p className="text-xs text-muted-foreground italic">
                          Details hidden — confirm to view
                        </p>
                      )}
                    </div>
                    <div className="flex items-center gap-2 ml-3 shrink-0">
                      {trade.status === "pending" && confirmedTrades.has(tid) && viewingTradeId === tid ? (
                        <>
                          {trade.veto_review?.status === "awaiting_commissioner" && (
                            <Button
                              size="sm"
                              variant="gold"
                              className="text-xs h-7 px-3"
                              data-testid={`commissioner-allow-${tid}`}
                              onClick={() => setDecision({ tradeId: tid, decision: "allow" })}
                            >
                              <CheckCircle2 className="h-3 w-3 mr-1" />
                              Let it through
                            </Button>
                          )}
                          <Button
                            size="sm"
                            variant="destructive"
                            className="text-xs h-7 px-3"
                            data-testid={`commissioner-cancel-${tid}`}
                            onClick={() => setDecision({ tradeId: tid, decision: "cancel" })}
                          >
                            Cancel trade
                          </Button>
                        </>
                      ) : (
                        <Button
                          size="sm"
                          variant="ice"
                          className="text-xs h-7 px-3"
                          onClick={() =>
                            confirmedTrades.has(tid) ? setViewingTradeId(tid) : handleViewConfirm(tid)
                          }
                        >
                          <Eye className="h-3 w-3 mr-1" />
                          View
                        </Button>
                      )}
                    </div>
                  </div>
                );
              })}

              {/* Expanded trade details */}
              {viewingTrade && (
                <div className="mt-2 p-4 rounded-lg bg-card border border-border space-y-3">
                  <div className="flex items-center gap-2 mb-2">
                    <ArrowRightLeft className="h-4 w-4 text-primary" />
                    <span className="text-sm font-semibold">
                      Trade Details: {viewingTrade.proposer_team_name} ↔ {viewingTrade.target_team_name}
                    </span>
                  </div>
                  <div className="grid grid-cols-2 gap-4">
                    <div className="space-y-1.5">
                      <p className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
                        {viewingTrade.proposer_team_name} Sends
                      </p>
                      {(viewingTrade.assets_offered || []).map((a, i) => (
                        <div key={i} className="text-sm px-2 py-1.5 rounded bg-destructive/10 border border-destructive/20">
                          {a.player_name || a.description || `${a.asset_type} asset`}
                        </div>
                      ))}
                    </div>
                    <div className="space-y-1.5">
                      <p className="text-xs font-medium text-muted-foreground uppercase tracking-wider">
                        {viewingTrade.proposer_team_name} Receives
                      </p>
                      {(viewingTrade.assets_requested || []).map((a, i) => (
                        <div key={i} className="text-sm px-2 py-1.5 rounded bg-emerald-500/10 border border-emerald-500/20">
                          {a.player_name || a.description || `${a.asset_type} asset`}
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}
            </CardContent>
          </CollapsibleContent>
        </Card>
      </Collapsible>

      {/* View Confirmation Dialog */}
      <AlertDialog open={!!viewConfirmTradeId} onOpenChange={(open) => !open && setViewConfirmTradeId(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle className="flex items-center gap-2">
              <Shield className="h-5 w-5 text-primary" />
              Commissioner Action — View Trade
            </AlertDialogTitle>
            <AlertDialogDescription className="space-y-2">
              <span className="block">
                You are about to view a pending trade for <strong>{teamName}</strong>. This action
                will be <strong>logged in the league activity feed</strong>.
              </span>
              <span className="block text-muted-foreground">
                Are you sure you would like to proceed?
              </span>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>No</AlertDialogCancel>
            <AlertDialogAction onClick={handleViewApproved}>Yes</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {/* Decision Confirmation Dialog */}
      <AlertDialog open={!!decision} onOpenChange={(open) => !open && setDecision(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle className="flex items-center gap-2">
              <Shield className="h-5 w-5 text-accent" />
              Commissioner Action — {decision?.decision === "allow" ? "Let the trade through" : "Cancel trade"}
            </AlertDialogTitle>
            <AlertDialogDescription className="space-y-2">
              <span className="block">
                {decision?.decision === "allow"
                  ? "The trade reached the veto threshold. It will go on to process, and the vote can't hold it again."
                  : "The trade will be vetoed by the commissioner and shown that way in League History. This can't be undone."}
              </span>
              <span className="block text-muted-foreground">Are you sure you would like to proceed?</span>
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>No</AlertDialogCancel>
            <AlertDialogAction onClick={handleDecisionApproved} data-testid="commissioner-decision-confirm">Yes</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
};

export default CommissionerPendingTrades;
