// @ts-nocheck
/** Small form fields used only by the Waiver Wire card (limit selector, visibility radio). */
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";

export function WaiverLimitField({ label, value, onChange, error, testId }) {
  const unlimited = value === null || value === undefined || value === "";
  return (
    <div className="space-y-1.5">
      <Label className="text-xs">{label}</Label>
      <div className="flex items-center gap-2">
        <Select
          value={unlimited ? "unlimited" : "limited"}
          onValueChange={(v) => onChange(v === "unlimited" ? null : (value ?? 1))}
        >
          <SelectTrigger className="bg-secondary border-border w-32 h-8" data-testid={`${testId}-mode`}>
            <SelectValue />
          </SelectTrigger>
          <SelectContent className="bg-popover border-border z-50">
            <SelectItem value="unlimited">Unlimited</SelectItem>
            <SelectItem value="limited">Limited…</SelectItem>
          </SelectContent>
        </Select>
        {!unlimited && (
          <Input
            type="number" min={1} max={500}
            value={value ?? ""}
            onChange={(e) => {
              const raw = e.target.value;
              if (raw === "") return onChange(null);
              const n = Math.min(Math.max(parseInt(raw, 10) || 0, 1), 500);
              onChange(n);
            }}
            className={`bg-secondary border-border w-24 h-8 ${error ? "border-rose-500" : ""}`}
            data-testid={`${testId}-input`}
          />
        )}
      </div>
      {error && (
        <p className="text-[10px] text-rose-400" data-testid={`${testId}-error`}>{error}</p>
      )}
    </div>
  );
}

export function WaiverVisibilityRadio({ label, value, onChange, testId }) {
  return (
    <div className="space-y-2">
      <Label className="text-sm">{label}</Label>
      <RadioGroup value={value} onValueChange={onChange} className="flex flex-col gap-2" data-testid={`${testId}-group`}>
        <label className="flex items-center gap-2 cursor-pointer text-sm">
          <RadioGroupItem value="own" data-testid={`${testId}-own`} /> Own Team
        </label>
        <label className="flex items-center gap-2 cursor-pointer text-sm">
          <RadioGroupItem value="all_teams" data-testid={`${testId}-all`} /> All Teams
        </label>
        <label className="flex items-center gap-2 cursor-pointer text-sm">
          <RadioGroupItem value="all_teams_anonymous" data-testid={`${testId}-anon`} /> All Teams (anonymous — number only)
        </label>
        <label className="flex items-center gap-2 cursor-pointer text-sm">
          <RadioGroupItem value="league_admin" data-testid={`${testId}-admin`} /> League Admin only
        </label>
      </RadioGroup>
    </div>
  );
}
