// @ts-nocheck
// League Administration -> Transactions -> Trades: anonymous voting, what happens when the veto threshold is met, and
// slow mode. (Threshold and voting roster live in TradesConfigCard.) Backed by transactions_config.trades.
// anonymous_voting / veto_action / veto_slow_mode_hours; rules in backend services/trade_veto.py.
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import InfoHint from "@/components/ui/info-hint";

const SLOW_MODE_CHOICES = [0, 1, 2, 4, 6, 12];

export default function TradeVetoSettings({ trades, set }) {
  const action = trades.veto_action || "auto_cancel";
  const slow = Number(trades.veto_slow_mode_hours || 0);
  return (
    <div className="space-y-4" data-testid="trade-veto-settings">
      <div className="flex items-center gap-3">
        <Switch
          checked={trades.anonymous_voting}
          onCheckedChange={set("anonymous_voting")}
          id="trade-anon-voting"
          data-testid="trade-anonymous-voting-switch"
        />
        <Label htmlFor="trade-anon-voting" className="cursor-pointer text-sm">
          Anonymous voting
          <InfoHint
            testId="info-trade-anonymous"
            text="When on, managers see only the running vote count, not who voted which way. Commissioners always see who voted."
          />
        </Label>
      </div>
      <div className="space-y-2">
        <Label className="text-sm">
          When the veto threshold is met
          <InfoHint
            testId="info-trade-veto-action"
            text="Cancel immediately: the trade is cancelled the moment enough teams vote Veto. Commissioner decides: the trade is held (it will not process) until a league admin cancels it or lets it through."
          />
        </Label>
        <RadioGroup value={action} onValueChange={set("veto_action")} className="flex flex-wrap gap-4" data-testid="trade-veto-action-group">
          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <RadioGroupItem value="auto_cancel" data-testid="trade-veto-action-auto" /> Cancel the trade immediately
          </label>
          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <RadioGroupItem value="commissioner_decides" data-testid="trade-veto-action-commissioner" /> Hold it for a league admin to decide
          </label>
        </RadioGroup>
      </div>
      <div className="space-y-2">
        <Label className="text-sm" htmlFor="trade-veto-slow-mode">
          Vote slow mode
          <InfoHint
            testId="info-trade-veto-slow-mode"
            text="Teams can always change their vote, but with slow mode on a team can change an existing vote only once every set number of hours. A team's first vote is never delayed."
          />
        </Label>
        <Select value={String(slow)} onValueChange={(v) => set("veto_slow_mode_hours")(Number(v))}>
          <SelectTrigger id="trade-veto-slow-mode" className="w-56" data-testid="trade-veto-slow-mode-select">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {SLOW_MODE_CHOICES.map((h) => (
              <SelectItem key={h} value={String(h)} data-testid={`trade-veto-slow-mode-${h}`}>
                {h === 0 ? "Off — change any time" : `Every ${h} hour${h === 1 ? "" : "s"}`}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
    </div>
  );
}
