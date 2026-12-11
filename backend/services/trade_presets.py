"""Pre-setting where incoming players go while a trade is processing.

Once a trade is accepted and in its review window (`status: pending`), the owner of each team that receives players
can choose Bench, IR or Minors for each of them. The choice is stored on the trade (`incoming_presets[team_id]
[player_id]`), checked for eligibility and section space when saved, previewed against the roster as it will stand
after the trade (illegal-roster reasons), and applied when the trade executes. If a preset is no longer valid by then
(the player healed, aged out of the minors, the section is full) the player goes to the Bench and the owner is told
through the notification bell.
"""
from __future__ import annotations

import logging
from typing import Optional

from bson import ObjectId
from fastapi import HTTPException

from services.roster_compliance import (ir_eligibility, load_players, minors_eligibility, roster_reasons,
                                        section_capacity)
from services.salary_policy import payroll, trade_transfers

logger = logging.getLogger(__name__)

SECTIONS = ("bench", "ir", "minors")
SLOT = {"bench": "BN", "ir": "IR", "minors": "MIN"}


def moves_for(trade: dict, team_id: str) -> tuple[list[str], list[str]]:
    """(player ids the team receives, player ids it sends) in a two-team or multi-team trade."""
    transfers = trade_transfers(trade)
    got = [a["player_id"] for _, to, a in transfers if to == team_id and a.get("player_id")]
    sent = [a["player_id"] for frm, _, a in transfers if frm == team_id and a.get("player_id")]
    return got, sent


def owners_of(team: dict) -> list[str]:
    return [u for u in [team.get("owner_id"), *(team.get("co_owner_ids") or [])] if u]


def eligibility(player: dict, section: str, league: dict) -> tuple[bool, Optional[str]]:
    if section == "ir":
        return ir_eligibility(player, league)
    if section == "minors":
        return minors_eligibility(player, league)
    return True, None


def _space_error(section: str, league: dict, lineup: dict, taking: int) -> Optional[str]:
    """Why `taking` more players can't go in the section, or None. IR and minors are off when their size is 0."""
    if section == "bench":
        return None                  # a full bench makes the roster illegal (banner) instead of blocking the choice
    used = sum(1 for e in lineup.values() if (e.get("section") or "").lower() == section)
    cap = section_capacity(league, section)
    label = "IR" if section == "ir" else "Minors"
    if cap == 0:
        return f"{label} is disabled for this league"
    if used + taking > cap:
        return f"{label} has {used} of {cap} spots taken, so there is no room for {taking} more"
    return None


async def _incoming_prices(db, trade: dict, league: dict, team_id: str) -> dict[str, float]:
    """What each incoming player is paid on the sending team, so projected payroll uses his real contract."""
    prices: dict[str, float] = {}
    for sender, receiver, asset in trade_transfers(trade):
        if receiver != team_id or not asset.get("player_id"):
            continue
        team = await db.teams.find_one({"_id": ObjectId(sender)})
        if team:
            prices[asset["player_id"]] = (await payroll(db, team, league))["base_prices"].get(asset["player_id"], 0.0)
    return prices


async def preview(db, trade: dict, team: dict) -> dict:
    """Incoming players with the options open to each, the saved presets, and the roster's legality after the trade."""
    league = await db.leagues.find_one({"_id": ObjectId(team["league_id"])}) or {}
    team_id = str(team["_id"])
    got, sent = moves_for(trade, team_id)
    saved = ((trade.get("incoming_presets") or {}).get(team_id)) or {}
    players = await load_players(db, list(team.get("roster") or []) + got)
    lineup = {pid: e for pid, e in (team.get("lineup") or {}).items() if pid not in sent}
    rows, placed = [], dict(lineup)
    for pid in got:
        p = players.get(pid) or {"name": "Unknown"}
        options = {}
        for section in SECTIONS:
            ok, why = eligibility(p, section, league)
            options[section] = {"eligible": ok, "reason": why}
        want = saved.get(pid, "bench")
        stale = not options[want]["eligible"]
        rows.append({"player_id": pid, "name": p.get("name"), "position": p.get("position"),
                     "injury_status": p.get("injury_status") or p.get("status") or None,
                     "preset": "bench" if stale else want, "options": options,
                     "preset_invalid": stale and want != "bench", "invalid_reason": options[want]["reason"] if stale else None})
        placed[pid] = {"section": "bench" if stale else want, "slot": SLOT["bench" if stale else want]}
    roster = [p for p in team.get("roster") or [] if p not in sent] + [p for p in got if p not in (team.get("roster") or [])]
    salary_used = None
    if league.get("salary_cap_enabled"):
        extra = [r for r in trade.get("_financial_retentions") or []]
        salary_used = (await payroll(db, {**team, "lineup": placed}, league, roster=roster,
                                     contract_overrides=await _incoming_prices(db, trade, league, team_id), extra_retained=extra))["used"]
    reasons = roster_reasons(league, roster, placed, players, salary_used)
    return {"trade_id": str(trade["_id"]), "team_id": team_id, "team_name": team.get("name"), "status": trade.get("status"),
            "incoming": rows, "roster_count_after": len(roster), "max_roster": int(league.get("roster_spots") or 25),
            "salary_used_after": salary_used, "salary_cap": league.get("salary_cap") if league.get("salary_cap_enabled") else None,
            "legal": not reasons, "reasons": reasons}


async def save(db, trade: dict, team: dict, presets: dict) -> dict:
    """Validate and store a team's presets (400 on an unknown player, section, ineligible player or full section)."""
    league = await db.leagues.find_one({"_id": ObjectId(team["league_id"])}) or {}
    team_id = str(team["_id"])
    got, sent = moves_for(trade, team_id)
    players = await load_players(db, got)
    clean: dict[str, str] = {}
    for pid, section in (presets or {}).items():
        section = str(section).lower()
        if pid not in got:
            raise HTTPException(400, "That player is not coming to your team in this trade")
        if section not in SECTIONS:
            raise HTTPException(400, f"Choose Bench, IR or Minors (got '{section}')")
        ok, why = eligibility(players.get(pid) or {"name": "Player"}, section, league)
        if not ok:
            raise HTTPException(400, why)
        if section != "bench":
            clean[pid] = section
    lineup = {pid: e for pid, e in (team.get("lineup") or {}).items() if pid not in sent}
    for section in ("ir", "minors"):
        err = _space_error(section, league, lineup, sum(1 for s in clean.values() if s == section))
        if err and any(s == section for s in clean.values()):
            raise HTTPException(400, err)
    await db.trades.update_one({"_id": trade["_id"]}, {"$set": {f"incoming_presets.{team_id}": clean}})
    return await preview(db, {**trade, "incoming_presets": {**(trade.get("incoming_presets") or {}), team_id: clean}}, team)


async def apply_at_execution(db, trade: dict, notify) -> None:
    """Move each receiving team's lineup to match the trade: sent players out, incoming players to their preset section
    (Bench when there is none or it is no longer valid, with a bell notification for the owners). Never blocks the trade."""
    from routes.notification_events import EVT_LINEUP_PROBLEM
    from utils.scoring_roster import record_lineup_change

    teams = {tid for _, to, _ in trade_transfers(trade) for tid in (to,) if to} | {frm for frm, _, _ in trade_transfers(trade) if frm}
    for team_id in teams:
        try:
            team = await db.teams.find_one({"_id": ObjectId(team_id)})
            if not team:
                continue
            league = await db.leagues.find_one({"_id": ObjectId(team["league_id"])}) or {}
            got, sent = moves_for(trade, team_id)
            saved = ((trade.get("incoming_presets") or {}).get(team_id)) or {}
            players = await load_players(db, got)
            lineup = {pid: e for pid, e in (team.get("lineup") or {}).items() if pid not in sent}
            changed = []
            for pid in got:
                want = saved.get(pid, "bench")
                section, why = want, None
                if want != "bench":
                    ok, why = eligibility(players.get(pid) or {"name": "Player"}, want, league)
                    if ok:
                        why = _space_error(want, league, lineup, 1)
                    if why:
                        section = "bench"
                        changed.append((pid, want, why))
                lineup[pid] = {"section": section, "slot": SLOT[section]}
            await db.teams.update_one({"_id": team["_id"]}, {"$set": {"lineup": lineup}})
            for pid in got:
                await record_lineup_change(db, player_id=pid, team_id=team_id, league_id=team["league_id"], new_position=lineup[pid]["section"])
            for pid, want, why in changed:
                name = (players.get(pid) or {}).get("name") or "A player"
                for uid in owners_of(team):
                    await notify(uid, EVT_LINEUP_PROBLEM, "Trade roster setting changed",
                                 f"{name} can no longer go to {'IR' if want == 'ir' else 'the Minors'} ({why}). He was placed on your Bench.",
                                 league_id=team["league_id"], link="/roster")
        except Exception as exc:       # the trade has already happened; a lineup problem must not undo or fail it
            logger.warning("trade preset apply failed for team %s: %s", team_id, exc)
