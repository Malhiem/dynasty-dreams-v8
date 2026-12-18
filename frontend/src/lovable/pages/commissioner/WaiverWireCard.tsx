// @ts-nocheck
/**
 * League Administration → Transactions → Waiver Wire card.
 *
 * Split out of TransactionsConfigCards.tsx (which re-exports it, so existing
 * imports keep working). Reads/writes `cfg.waiver` of the shared
 * `/api/leagues/{id}/transactions-config` envelope; the parent owns load/save.
 */
import { useEffect } from "react";
import { ChevronUp, ChevronDown, GripVertical, Plus, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Input } from "@/components/ui/input";
import { ClockPicker } from "@/components/ui/clock-picker";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Separator } from "@/components/ui/separator";
import InfoHint from "@/components/ui/info-hint";
import { WaiverLimitField, WaiverVisibilityRadio } from "./WaiverFields";

const DAY_LABELS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/* ───────────── Waiver Wire card ──────────────────────────────────── */

export function WaiverWireCard({ cfg, setCfg, leagueTeams }) {
  const w = cfg.waiver;
  const set = (key) => (val) => setCfg((prev) => ({ ...prev, waiver: { ...prev.waiver, [key]: val } }));
  const setLimit = (key) => (val) =>
    setCfg((prev) => ({
      ...prev,
      waiver: {
        ...prev.waiver,
        claim_limits: { ...(prev.waiver.claim_limits || {}), [key]: val },
      },
    }));

  // Iter 120 — auto-seed manual priority list with all teams the first
  // time the LM picks "manual" so the page isn't a confusing empty list.
  useEffect(() => {
    if (w.enabled
      && w.priority_order === "manual"
      && (w.manual_priority_order || []).length === 0
      && (leagueTeams || []).length > 0
    ) {
      set("manual_priority_order")(leagueTeams.map((t) => t.id));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [w.enabled, w.priority_order, leagueTeams?.length]);

  const moveOrder = (idx, dir) => {
    const next = [...(w.manual_priority_order || [])];
    const swap = idx + dir;
    if (swap < 0 || swap >= next.length) return;
    [next[idx], next[swap]] = [next[swap], next[idx]];
    set("manual_priority_order")(next);
  };
  const teamName = (id) => (leagueTeams || []).find((t) => t.id === id)?.name || id;

  // Inline validation: FA / Waiver cap must not exceed Total when set
  const limits = w.claim_limits || {};
  const faError = limits.total != null && limits.fa != null && limits.fa > limits.total
    ? `Exceeds Total (${limits.total})` : null;
  const wvError = limits.total != null && limits.waivers != null && limits.waivers > limits.total
    ? `Exceeds Total (${limits.total})` : null;

  const addSlot = () => {
    if (w.processing_schedule.length >= 3) {
      toast("Up to 3 processing slots per week");
      return;
    }
    set("processing_schedule")([...w.processing_schedule, { day_of_week: 2, time: "21:00" }]);
  };

  return (
    <Card className="bg-card border-border" data-testid="transactions-waiver-card">
      <CardHeader>
        <CardTitle>
          Waivers
          <InfoHint
            testId="info-waivers"
            text="Separate rule set for the waiver wire (priority claims) versus open free-agency. Turn off to make every add/drop run through free-agency rules."
          />
        </CardTitle>
        <CardDescription>
          Enable a separate waiver-wire rule set distinct from free-agency.
          When off, free-agency rules govern all add/drop flows.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex items-center gap-3">
          <Switch
            checked={w.enabled}
            onCheckedChange={set("enabled")}
            id="waivers-enabled"
            data-testid="waiver-enabled"
          />
          <Label htmlFor="waivers-enabled" className="cursor-pointer text-sm">
            Enable waiver wire (use distinct rules — claims with priority)
          </Label>
        </div>

        {w.enabled && (
          <div className="rounded-md border border-border p-4 space-y-5">

            {/* Iter 120 — Waiver Wire System dropdown */}
            <div className="space-y-2">
              <Label className="text-sm font-semibold">
                Waiver Wire System
                <InfoHint
                  testId="info-waiver-system-type"
                  text="Automated Priority Order = teams win claims by current priority rank, recalculated each cycle. FAAB = teams bid blind dollars, highest bid wins (priority breaks ties)."
                />
              </Label>
              <Select value={w.system_type} onValueChange={set("system_type")}>
                <SelectTrigger className="bg-secondary border-border w-full md:w-80" data-testid="waiver-system-type">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent className="bg-popover border-border z-50">
                  <SelectItem value="auto_priority" data-testid="waiver-system-auto-priority">Automated Priority Order</SelectItem>
                  <SelectItem value="faab" data-testid="waiver-system-faab">Free Agent Acquisition Budget (FAAB)</SelectItem>
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                {w.system_type === "faab"
                  ? "Teams bid blind FAAB dollars on claims; highest bid wins (priority order tiebreaks ties)."
                  : "Highest priority team wins each claim; the order recalculates each processing cycle."}
              </p>
            </div>

            {/* Iter 126 — FAAB customization (visible only when FAAB system) */}
            {w.system_type === "faab" && (
              <div
                className="space-y-3 rounded-md border border-emerald-500/30 bg-emerald-500/5 p-4"
                data-testid="waiver-faab-block"
              >
                <div className="flex items-start gap-3">
                  <div className="flex-1">
                    <Label className="text-sm font-semibold text-emerald-200">
                      FAAB Customization
                      <InfoHint
                        testId="info-faab-customization"
                        text="FAAB (Free Agent Acquisition Budget) gives every team a single budget at draft. Owners enter blind dollar bids on each claim; highest bid wins, ties broken by current priority order. Unspent budget can roll over or reset depending on the per-season setting below."
                      />
                    </Label>
                    <p className="text-xs text-muted-foreground mt-0.5">
                      Configure the per-team blind-bid budget and the clearing
                      window before winning bids are processed.
                    </p>
                  </div>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                  <div className="space-y-1">
                    <Label htmlFor="waiver-faab-budget" className="text-xs">
                      FAAB Budget per Team ($)
                      <InfoHint
                        testId="info-faab-budget"
                        text="Dollars each team gets to spend on FAAB bids this season. Common values: $100 (default), $200, $500 (deep markets). Reset at the start of each draft."
                      />
                    </Label>
                    <Input
                      id="waiver-faab-budget"
                      type="number"
                      min={0}
                      max={10000}
                      value={w.faab_budget ?? ""}
                      onChange={(e) => {
                        const v = e.target.value === "" ? null : Number(e.target.value);
                        set("faab_budget")(v ?? 0);
                      }}
                      data-testid="waiver-faab-budget-input"
                      placeholder="100"
                      className="bg-background"
                    />
                    <p className="text-[10px] text-muted-foreground">
                      Reset per season at draft. Common values: $100 (default), $500 (deep markets).
                    </p>
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor="waiver-clearing-period" className="text-xs">
                      Waiver Clearing Period (days)
                      <InfoHint
                        testId="info-clearing-period"
                        text="Number of days a claim sits before bids are evaluated. 0 = instant (bid placed, processed immediately). 1-2 days is standard. 7 = weekly process."
                      />
                    </Label>
                    <Input
                      id="waiver-clearing-period"
                      type="number"
                      min={0}
                      max={7}
                      value={w.processing_days_count ?? ""}
                      onChange={(e) => {
                        const v = e.target.value === "" ? 0 : Number(e.target.value);
                        set("processing_days_count")(Math.max(0, Math.min(7, v)));
                      }}
                      data-testid="waiver-clearing-period-input"
                      placeholder="1"
                      className="bg-background"
                    />
                    <p className="text-[10px] text-muted-foreground">
                      Days a claim sits before bids are evaluated. 0 = instant.
                    </p>
                  </div>
                </div>
              </div>
            )}

            {w.system_type === "auto_priority" && (
              <div className="space-y-3 rounded-md border border-border p-3" data-testid="waiver-auto-priority-block">
                <Label className="text-sm font-semibold">
                  Priority Order
                  <InfoHint
                    testId="info-priority-order"
                    text="How the priority queue is recalculated each waiver cycle. Serpentine reverses direction every round (snake draft style). Non-serpentine keeps the same order. Manual lets the commissioner drag teams. Random reseeds each cycle."
                  />
                </Label>
                <RadioGroup
                  value={w.priority_order}
                  onValueChange={set("priority_order")}
                  className="flex flex-col gap-3"
                  data-testid="waiver-priority-order-group"
                >
                  <label className="flex items-start gap-2 cursor-pointer text-sm rounded-md border border-border p-3">
                    <RadioGroupItem value="reverse_standings_serpentine" data-testid="waiver-priority-serpentine" className="mt-0.5" />
                    <span>
                      <strong>Reverse Order of Standings — Serpentine</strong>
                      <p className="text-xs text-muted-foreground mt-1">
                        When claims process, the lowest-ranked team in the current
                        standings gets first pick, then the second lowest, and so on
                        up to first place. The next round reverses: first place picks
                        first, then second, down to last. Teams with no pending claims
                        are skipped. In a 4-team league: 4, 3, 2, 1, 1, 2, 3, 4, 4, 3,
                        2, 1, … until everyone is out of claims.
                      </p>
                    </span>
                  </label>
                  <label className="flex items-start gap-2 cursor-pointer text-sm rounded-md border border-border p-3">
                    <RadioGroupItem value="reverse_standings" data-testid="waiver-priority-reverse" className="mt-0.5" />
                    <span>
                      <strong>Reverse Order of Standings (non-serpentine)</strong>
                      <p className="text-xs text-muted-foreground mt-1">
                        Same order every round: lowest-ranked team always picks first,
                        first place always picks last. Round-robin until all claims
                        are processed.
                      </p>
                    </span>
                  </label>
                  <label className="flex items-start gap-2 cursor-pointer text-sm rounded-md border border-border p-3">
                    <RadioGroupItem value="manual" data-testid="waiver-priority-manual" className="mt-0.5" />
                    <span>
                      <strong>Manual</strong>
                      <p className="text-xs text-muted-foreground mt-1">
                        League Administrator sets the priority order below. Same
                        order applies every round.
                      </p>
                    </span>
                  </label>
                  <label className="flex items-start gap-2 cursor-pointer text-sm rounded-md border border-border p-3">
                    <RadioGroupItem value="random" data-testid="waiver-priority-random" className="mt-0.5" />
                    <span>
                      <strong>Random</strong>
                      <p className="text-xs text-muted-foreground mt-1">
                        Each processing cycle assigns a fresh random order.
                      </p>
                    </span>
                  </label>
                </RadioGroup>

                {w.priority_order === "manual" && (
                  <div className="space-y-2 pt-1">
                    <Label className="text-xs">Manual order (highest priority first)</Label>
                    <div className="rounded-md border border-border max-h-72 overflow-y-auto" data-testid="waiver-manual-order-list">
                      {(w.manual_priority_order || []).length === 0 ? (
                        <div className="text-sm text-muted-foreground italic p-3">
                          No teams yet — auto-seeds when leagueTeams loads.
                        </div>
                      ) : (w.manual_priority_order || []).map((tid, idx) => (
                        <div key={tid} className="flex items-center justify-between gap-2 p-2 border-b border-border last:border-0" data-testid={`waiver-manual-row-${idx}`}>
                          <div className="flex items-center gap-2">
                            <GripVertical className="h-4 w-4 text-muted-foreground" />
                            <span className="text-xs text-muted-foreground w-6">{idx + 1}.</span>
                            <span className="text-sm font-medium">{teamName(tid)}</span>
                          </div>
                          <div className="flex gap-1">
                            <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => moveOrder(idx, -1)} disabled={idx === 0} data-testid={`waiver-manual-up-${idx}`}>
                              <ChevronUp className="h-4 w-4" />
                            </Button>
                            <Button size="icon" variant="ghost" className="h-7 w-7" onClick={() => moveOrder(idx, +1)} disabled={idx === (w.manual_priority_order || []).length - 1} data-testid={`waiver-manual-down-${idx}`}>
                              <ChevronDown className="h-4 w-4" />
                            </Button>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}

            <Separator />
            {/* Iter 119 — per-Setting claim limits */}
            <div>
              <div className="text-sm font-semibold mb-2">Max claims per Setting (1-500 or Unlimited)</div>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <WaiverLimitField label="Total" value={limits.total} onChange={setLimit("total")} testId="waiver-limit-total" />
                <WaiverLimitField label="Free Agency" value={limits.fa} onChange={setLimit("fa")} error={faError} testId="waiver-limit-fa" />
                <WaiverLimitField label="Waiver Wire" value={limits.waivers} onChange={setLimit("waivers")} error={wvError} testId="waiver-limit-waivers" />
              </div>
              <p className="text-[11px] text-muted-foreground mt-2">
                Free Agency and Waiver Wire caps cannot exceed the Total cap when Total is finite.
              </p>
            </div>

            <Separator />

            {/* Processing window */}
            <div className="space-y-2">
              <Label className="text-sm">Claims processed</Label>
              <RadioGroup value={w.processing_mode} onValueChange={set("processing_mode")} className="flex flex-col gap-2">
                <label className="flex items-center gap-2 cursor-pointer text-sm">
                  <RadioGroupItem value="days" data-testid="waiver-mode-days" /> After N days
                </label>
                <label className="flex items-center gap-2 cursor-pointer text-sm">
                  <RadioGroupItem value="scheduled" data-testid="waiver-mode-scheduled" /> On specific day(s) & time(s)
                </label>
              </RadioGroup>
            </div>

            {w.processing_mode === "days" && (
              <div className="space-y-1.5 max-w-xs">
                <Label className="text-xs">Days until processing (0 = next worker cycle)</Label>
                <Input
                  type="number" min={0} max={7}
                  value={w.processing_days_count}
                  onChange={(e) => set("processing_days_count")(Math.min(Math.max(parseInt(e.target.value, 10) || 0, 0), 7))}
                  className="bg-secondary border-border w-24"
                  data-testid="waiver-days-input"
                />
              </div>
            )}

            {w.processing_mode === "scheduled" && (
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <Label className="text-sm">Processing slots (up to 3 per week)</Label>
                  <Button size="sm" variant="outline" onClick={addSlot} disabled={w.processing_schedule.length >= 3} className="gap-1" data-testid="waiver-schedule-add">
                    <Plus className="h-3 w-3" /> Add slot
                  </Button>
                </div>
                {(w.processing_schedule || []).length === 0 ? (
                  <p className="text-xs text-muted-foreground italic">Add at least one slot — e.g. Wednesday 21:00.</p>
                ) : (
                  <div className="space-y-2">
                    {w.processing_schedule.map((slot, idx) => (
                      <div key={idx} className="flex items-center gap-2" data-testid={`waiver-schedule-row-${idx}`}>
                        <Select
                          value={String(slot.day_of_week)}
                          onValueChange={(v) => {
                            const arr = [...w.processing_schedule];
                            arr[idx] = { ...slot, day_of_week: parseInt(v, 10) };
                            set("processing_schedule")(arr);
                          }}
                        >
                          <SelectTrigger className="bg-secondary border-border w-40 h-8" data-testid={`waiver-schedule-${idx}-day`}>
                            <SelectValue />
                          </SelectTrigger>
                          <SelectContent className="bg-popover border-border z-50">
                            {DAY_LABELS.map((d, i) => (<SelectItem key={i} value={String(i)}>{d}</SelectItem>))}
                          </SelectContent>
                        </Select>
                        <ClockPicker
                          value={slot.time}
                          onChange={(time) => {
                            const arr = [...w.processing_schedule];
                            arr[idx] = { ...slot, time };
                            set("processing_schedule")(arr);
                          }}
                          className="w-32"
                          data-testid={`waiver-schedule-${idx}-time`}
                        />
                        <Button
                          size="icon" variant="ghost" className="h-7 w-7 text-rose-400"
                          onClick={() => set("processing_schedule")(w.processing_schedule.filter((_, i) => i !== idx))}
                          data-testid={`waiver-schedule-${idx}-remove`}
                        >
                          <Trash2 className="h-4 w-4" />
                        </Button>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}

            <Separator />

            {/* Iter 119 — player filters */}
            <div className="space-y-3">
              <Label className="text-sm font-semibold">Player eligibility filters</Label>

              <div className="space-y-2">
                <Label className="text-xs">Prevent claims for injured players</Label>
                <RadioGroup value={w.prevent_injured} onValueChange={set("prevent_injured")} className="flex flex-wrap gap-4" data-testid="waiver-prevent-injured-group">
                  <label className="flex items-center gap-2 cursor-pointer text-sm">
                    <RadioGroupItem value="off" data-testid="waiver-prevent-injured-off" /> Off
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer text-sm">
                    <RadioGroupItem value="nhl_ir" data-testid="waiver-prevent-injured-ir" /> NHL Injury Reserve
                  </label>
                  <label className="flex items-center gap-2 cursor-pointer text-sm">
                    <RadioGroupItem value="all_flags" data-testid="waiver-prevent-injured-flags" /> All Injury Flags
                  </label>
                </RadioGroup>
              </div>

              <div className="flex items-center gap-3">
                <Switch checked={w.prevent_minors} onCheckedChange={set("prevent_minors")} id="waiver-prevent-minors" data-testid="waiver-prevent-minors" />
                <Label htmlFor="waiver-prevent-minors" className="cursor-pointer text-sm">
                  Prevent claims on players in minors
                </Label>
              </div>

              <div className="flex items-center gap-3">
                <Switch checked={w.prevent_prospects} onCheckedChange={set("prevent_prospects")} id="waiver-prevent-prospects" data-testid="waiver-prevent-prospects" />
                <Label htmlFor="waiver-prevent-prospects" className="cursor-pointer text-sm">
                  Prevent claims on prospects (per league prospect guidelines)
                </Label>
              </div>
            </div>

            <Separator />

            {/* Iter 119 — visibility */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <WaiverVisibilityRadio
                label="Pending claims viewable by"
                value={w.pending_visibility}
                onChange={set("pending_visibility")}
                testId="waiver-pending-visibility"
              />
              <WaiverVisibilityRadio
                label="Failed claims viewable by"
                value={w.failed_visibility}
                onChange={set("failed_visibility")}
                testId="waiver-failed-visibility"
              />
            </div>

            <Separator />

            {/* Iter 119 — force toggles */}
            <div className="space-y-3">
              <div className="flex items-center gap-3">
                <Switch checked={w.force_drop_on_claim} onCheckedChange={set("force_drop_on_claim")} id="waiver-force-drop" data-testid="waiver-force-drop-on-claim" />
                <Label htmlFor="waiver-force-drop" className="cursor-pointer text-sm">
                  Force drop on each claim (or move a player to injury reserve)
                </Label>
              </div>
              <div className="flex items-center gap-3">
                <Switch checked={w.force_claim_on_drop} onCheckedChange={set("force_claim_on_drop")} id="waiver-force-claim" data-testid="waiver-force-claim-on-drop" />
                <Label htmlFor="waiver-force-claim" className="cursor-pointer text-sm">
                  Force claim on each drop (require an add when dropping)
                </Label>
              </div>
            </div>

            <Separator />

            {/* Existing abuse rule */}
            <div className="space-y-2">
              <div className="flex items-center gap-3">
                <Switch
                  checked={w.abuse_window_enabled}
                  onCheckedChange={set("abuse_window_enabled")}
                  id="waiver-abuse"
                  data-testid="waiver-abuse-enabled"
                />
                <Label htmlFor="waiver-abuse" className="cursor-pointer text-sm">
                  Waiver-wire abuse rule (drop-then-readd block)
                </Label>
              </div>
              {w.abuse_window_enabled && (
                <div className="pl-12 flex items-center gap-2">
                  <Label className="text-xs">Window (days)</Label>
                  <Input
                    type="number" min={1} max={7}
                    value={w.abuse_window_days}
                    onChange={(e) => set("abuse_window_days")(Math.min(Math.max(parseInt(e.target.value, 10) || 1, 1), 7))}
                    className="bg-secondary border-border w-20 h-8"
                    data-testid="waiver-abuse-days"
                  />
                  <span className="text-xs text-muted-foreground">
                    A team that drops a player can't re-add them within this window.
                  </span>
                </div>
              )}
            </div>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
