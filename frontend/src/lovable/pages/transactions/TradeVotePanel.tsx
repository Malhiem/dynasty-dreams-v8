// @ts-nocheck
// Veto controls for a trade in its processing window: the threshold and live tally, Veto / Approve, slow-mode wait,
// who voted (when the league isn't anonymous, or to commissioners), the hold banner when the threshold is met, and
// the commissioner's Cancel / Let it through. Teams in the trade can't vote; they get the mutual cancel instead (every
// team in the trade has to ask). Data comes from GET /trades/{id}/votes (backend services/trade_veto.py, trade_cancel.py).
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { ThumbsUp, ThumbsDown, ShieldAlert, Timer } from "lucide-react";

function when(iso) {
  try {
    return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  } catch {
    return iso;
  }
}

export function TradeVotePanel({ trade }) {
  const info = trade.voteInfo;
  const th = info?.veto_threshold;
  const vetoes = trade.votes.veto;
  const waiting = info?.can_change_at && new Date(info.can_change_at) > new Date();
  const canVote = !!info?.can_vote && !!trade.onVote;
  const party = !!info?.is_party;
  const cancel = info?.cancel;
  const unreachable = th?.enabled && info?.eligible_teams != null && th.teams_required > info.eligible_teams;
  const hold = info?.veto_review?.status === "awaiting_commissioner";
  const slow = info?.settings?.slow_mode_hours || 0;
  const voteButton = (vote) => {
    const mine = trade.yourVote === vote;
    const locked = !canVote || (waiting && trade.yourVote && !mine);
    const tone = vote === "veto"
      ? (mine ? "bg-destructive/40 text-destructive-foreground border-destructive hover:bg-destructive/50" : "text-destructive border-destructive/30 hover:bg-destructive/10")
      : (mine ? "bg-emerald-500/30 text-emerald-300 border-emerald-500/50 hover:bg-emerald-500/40" : "text-emerald-400 border-emerald-500/30 hover:bg-emerald-500/10");
    const Icon = vote === "veto" ? ThumbsDown : ThumbsUp;
    return (
      <Button
        variant={mine ? "default" : "outline"}
        size="sm"
        className={tone}
        onClick={() => trade.onVote?.(vote)}
        disabled={locked}
        data-testid={`trade-vote-${vote}-${trade.id}`}
        title={locked && waiting ? `Slow mode — you can change your vote at ${when(info.can_change_at)}` : mine ? `You voted ${vote}` : `Vote ${vote}`}
      >
        <Icon className="h-3.5 w-3.5 mr-1" /> {vote === "veto" ? "Veto" : "Approve"}
        {mine && <span className="ml-1 text-[10px]">(your vote)</span>}
      </Button>
    );
  };

  return (
    <div className="flex flex-col items-end gap-2 mt-4" data-testid={`trade-vote-panel-${trade.id}`}>
      <div className="text-xs text-muted-foreground" data-testid={`trade-veto-threshold-${trade.id}`}>
        {th?.enabled ? (
          <>
            <span className="font-semibold text-foreground">{vetoes}</span> of{" "}
            <span className="font-semibold text-foreground">{th.teams_required}</span> {th.teams_required === 1 ? "veto" : "vetoes"} needed to block
            ({th.total_teams} teams).
          </>
        ) : (
          "Vetoes are disabled — the trade will process at the scheduled time."
        )}
      </div>

      {hold && (
        <Badge variant="outline" className="border-amber-500/50 text-amber-300 gap-1" data-testid={`trade-veto-hold-${trade.id}`}>
          <ShieldAlert className="h-3 w-3" /> Veto threshold met — on hold for a league admin to decide
        </Badge>
      )}

      {unreachable && (
        <p className="text-[11px] text-amber-300" data-testid={`trade-veto-unreachable-${trade.id}`}>
          Only {info.eligible_teams} team{info.eligible_teams === 1 ? "" : "s"} can vote on this trade, fewer than the {th.teams_required} needed — only a commissioner can stop it.
        </p>
      )}

      {th?.enabled && !party && (
        <div className="flex gap-2 justify-end">
          {voteButton("approve")}
          {voteButton("veto")}
        </div>
      )}

      {party && cancel && (
        <div className="flex flex-col items-end gap-1" data-testid={`trade-cancel-${trade.id}`}>
          <p className="text-[11px] text-muted-foreground text-right">
            Your team is in this trade, so it can't vote. It is cancelled only if every team asks to cancel
            {cancel.asked.length ? ` — asked so far: ${cancel.asked.join(", ")}` : ""}
            {cancel.waiting_on.length ? `; waiting on: ${cancel.waiting_on.join(", ")}` : ""}.
          </p>
          {cancel.can_request && (
            <Button size="sm" variant="outline" onClick={() => trade.onCancel?.(cancel.you_asked)} data-testid={`trade-cancel-btn-${trade.id}`}>
              {cancel.you_asked ? "Withdraw cancel request" : "Ask to cancel"}
            </Button>
          )}
        </div>
      )}

      {info && !party && !info.can_vote && info.cannot_vote_reason && (
        <p className="text-[11px] text-muted-foreground" data-testid={`trade-vote-cannot-${trade.id}`}>{info.cannot_vote_reason}</p>
      )}
      {slow > 0 && th?.enabled && (
        <p className="text-[11px] text-muted-foreground flex items-center gap-1" data-testid={`trade-vote-slow-${trade.id}`}>
          <Timer className="h-3 w-3" />
          {waiting ? `Slow mode: you can change your vote again at ${when(info.can_change_at)}.` : `Slow mode: your team can change its vote once every ${slow} hour${slow === 1 ? "" : "s"}.`}
        </p>
      )}

      {info?.ballots ? (
        <p className="text-[11px] text-muted-foreground text-right" data-testid={`trade-ballots-${trade.id}`}>
          {info.settings?.anonymous ? "Anonymous to managers — " : ""}
          {info.ballots.length === 0 ? "no votes yet" : info.ballots.map((b) => `${b.team_name}: ${b.vote}`).join(" · ")}
        </p>
      ) : (
        info?.settings?.anonymous && <p className="text-[11px] text-muted-foreground" data-testid={`trade-anonymous-${trade.id}`}>Voting is anonymous.</p>
      )}

      {info?.can_decide && (
        <div className="flex gap-2 justify-end" data-testid={`trade-commissioner-actions-${trade.id}`}>
          {hold && (
            <Button size="sm" variant="outline" onClick={() => trade.onDecide?.("allow")} data-testid={`trade-veto-allow-${trade.id}`}>
              Let it through
            </Button>
          )}
          <Button size="sm" variant="destructive" onClick={() => trade.onDecide?.("cancel")} data-testid={`trade-veto-cancel-${trade.id}`}>
            Cancel trade
          </Button>
        </div>
      )}
    </div>
  );
}
