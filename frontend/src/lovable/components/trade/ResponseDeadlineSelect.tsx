// @ts-nocheck
// How long the other team has to answer a trade. Used by the trade maker and
// the proposal/counter modal.
import { DEADLINE_OPTIONS } from "@/lovable/lib/tradeDeadline";

export function ResponseDeadlineSelect({ value, onChange, id = "trade-deadline-select" }) {
  return (
    <div className="flex items-center gap-2">
      <label htmlFor={id} className="text-xs text-muted-foreground whitespace-nowrap">
        Respond within
      </label>
      <select
        id={id}
        value={value || "indefinite"}
        onChange={(e) => onChange(e.target.value)}
        className="h-8 rounded-md border border-border bg-background px-2 text-xs"
        data-testid="trade-deadline-select"
      >
        {DEADLINE_OPTIONS.map((o) => (
          <option key={o.value} value={o.value}>{o.label}</option>
        ))}
      </select>
    </div>
  );
}
