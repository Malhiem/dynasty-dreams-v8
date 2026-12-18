"""Re-score matchups that were already closed.

A closed week is not final. Two things can still change its score:
  * the NHL corrects a game (an assist moves, a goal is re-credited), which the
    catch-up's re-read writes into the per-game stats; or
  * the commissioner adds a scoring adjustment (with a reason).
Either way the matchup is recomputed from the same per-game stats the week was
first scored from, plus any commissioner adjustments. When the result flips
(win to loss, loss to win, or a tie either way) everything the close wrote is
brought in line: both teams' records and points, the week summary, the ELO
change, the next playoff slot, and both owners are told.

What is not undone: XP already granted for a win, and a championship once the
final has been crowned (that is refused, see `rescore_matchup`).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional

from bson import ObjectId

from services.standings_rank import uses_category_matchups
from utils.scoring_roster import week_to_time_range

logger = logging.getLogger("matchup_rescore")

Notify = Callable[..., Awaitable[Any]]


async def week_team_score(db, league: dict, config: Optional[dict], team_id: str, week: int,
                          fallback_points: Optional[Callable] = None) -> float:
    """A team's score for a week: only games the team owned and had active at
    puck drop. This is what closing a week uses."""
    team = await db.teams.find_one({"_id": ObjectId(team_id)})
    if not team:
        return 0.0
    from utils.game_allocation import allocate_team_period_fpts
    start, end = week_to_time_range(league, week)
    if start and end:
        alloc = await allocate_team_period_fpts(db, str(team["_id"]), str(league["_id"]), start, end, config)
        return round(alloc["total_fpts"], 1)
    total = 0.0                                   # no season_start_date: season totals
    if fallback_points:
        for pid in (team.get("roster") or []):
            player = await db.players.find_one({"_id": ObjectId(pid)})
            if player:
                total += fallback_points(player, config)
    return round(total, 1)


def _outcome(home: float, away: float) -> str:
    return "home" if home > away else ("away" if away > home else "tie")


def _record_change(old: dict, new: dict, prefix: str = "") -> Dict[str, Dict[str, float]]:
    """$inc documents that turn the old result into the new one for each team.
    `prefix` is the stage ("" regular season, "playoff_", "consolation_")."""
    def side(which: str, result: dict, sign: int) -> Dict[str, float]:
        other = "away" if which == "home" else "home"
        mine, theirs = result[f"{which}_score"], result[f"{other}_score"]
        field = "ties" if result["winner_side"] == "tie" else ("wins" if result["winner_side"] == which else "losses")
        return {prefix + field: sign, prefix + "points_for": sign * mine, prefix + "points_against": sign * theirs}

    out: Dict[str, Dict[str, float]] = {}
    for which in ("home", "away"):
        inc: Dict[str, float] = {}
        for part in (side(which, old, -1), side(which, new, +1)):
            for k, v in part.items():
                inc[k] = round(inc.get(k, 0) + v, 1)
        out[which] = {k: v for k, v in inc.items() if v}
    return out


async def _adjust_elo(db, m: dict, new_winner_side: str) -> None:
    """Re-do this matchup's ELO change from the ratings the teams had before it,
    and shift each rating by the difference. Later matchups are not replayed."""
    if not m.get("elo_applied"):
        return
    from routes.ratings import update_pair
    hid, aid, mid = str(m["home_team_id"]), str(m["away_team_id"]), str(m["_id"])
    home = await db.teams.find_one({"_id": ObjectId(hid)}, {"rating": 1, "rating_history": 1})
    away = await db.teams.find_one({"_id": ObjectId(aid)}, {"rating": 1, "rating_history": 1})
    he = next((h for h in (home or {}).get("rating_history", []) if h.get("matchup_id") == mid), None)
    ae = next((h for h in (away or {}).get("rating_history", []) if h.get("matchup_id") == mid), None)
    if not he or not ae:
        return
    score_h = {"home": 1.0, "away": 0.0, "tie": 0.5}[new_winner_side]
    k = float(he.get("k") or 32.0)       # the K this matchup was rated with (32 before provisional ratings existed)
    new_h_after, new_a_after, new_delta = update_pair(he["rating_before"], ae["rating_before"], score_h, k)
    diff = new_delta - float(he.get("delta") or 0)
    if abs(diff) < 1e-9:
        return
    for tid, entry, delta, after, score in (
        (hid, he, new_delta, new_h_after, score_h), (aid, ae, -new_delta, new_a_after, 1.0 - score_h)
    ):
        sign = 1 if tid == hid else -1
        res = "W" if score == 1.0 else ("L" if score == 0.0 else "T")
        await db.teams.update_one(
            {"_id": ObjectId(tid)},
            {"$inc": {"rating": round(sign * diff, 2)},
             "$set": {"rating_history.$[h].delta": delta, "rating_history.$[h].rating_after": after,
                      "rating_history.$[h].score": score, "rating_history.$[h].result": res},
             "$max": {"peak_rating": round(after, 2)}},
            array_filters=[{"h.matchup_id": mid}],
        )
    await db.matchups.update_one({"_id": m["_id"]}, {"$set": {
        "elo_home_delta": round(new_delta, 2), "elo_away_delta": round(-new_delta, 2),
        "elo_home_rating_after": round(new_h_after, 1), "elo_away_rating_after": round(new_a_after, 1)}})


async def _move_playoff_winner(db, m: dict, old_winner: str, new_winner: Optional[str]) -> Optional[str]:
    """Swap the team that advanced into the next round. Returns a reason when
    that cannot be done safely (and nothing is changed)."""
    if not new_winner:
        return "A playoff tie needs the commissioner to mark the winner."
    if m.get("is_final"):
        return "A final cannot be flipped after the champion was crowned; use the commissioner's mark-winner."
    cur = int(m.get("bracket_round") or 0)
    sibs = await db.matchups.find({"league_id": m["league_id"], "is_playoff": True, "bracket_round": cur}).sort("_id", 1).to_list(50)
    nxt = await db.matchups.find({"league_id": m["league_id"], "is_playoff": True, "bracket_round": cur + 1}).sort("_id", 1).to_list(50)
    idx = next((i for i, x in enumerate(sibs) if x["_id"] == m["_id"]), -1)
    target = nxt[idx // 2] if 0 <= idx // 2 < len(nxt) and idx >= 0 else None
    if not target:
        return None
    if target.get("status") == "completed":
        return "The next playoff round has already been played, so this result cannot flip."
    team = await db.teams.find_one({"_id": ObjectId(new_winner)}, {"name": 1})
    for side in ("home", "away"):
        if str(target.get(f"{side}_team_id") or "") == old_winner:
            await db.matchups.update_one({"_id": target["_id"]}, {"$set": {
                f"{side}_team_id": new_winner, f"{side}_team_name": (team or {}).get("name", "")}})
    return None


async def rescore_matchup(db, league: dict, m: dict, *, config: Optional[dict] = None, actor: str = "system",
                          reason: str = "nhl_correction", notify: Optional[Notify] = None,
                          fallback_points: Optional[Callable] = None) -> Dict[str, Any]:
    """Recompute one closed matchup. Returns {"changed", "result_changed", "blocked", ...}."""
    if m.get("status") != "completed" or not m.get("home_team_id") or not m.get("away_team_id"):
        return {"changed": False, "skipped": "not completed"}
    if m.get("marked_by"):
        return {"changed": False, "skipped": "result was set by hand"}
    week = int(m.get("week") or 0)
    if config is None:
        config = await db.scoring_configs.find_one({"league_id": str(league["_id"])})
    adj = m.get("score_adjustments") or {}
    category_fields: dict = {}
    home_pts = await week_team_score(db, league, config, m["home_team_id"], week, fallback_points)
    away_pts = await week_team_score(db, league, config, m["away_team_id"], week, fallback_points)
    if uses_category_matchups(league):
        # Categories decide the winner; points are shown as scored. The commissioner's
        # category adjustments and forced category winners are applied inside.
        from services.h2h_scoring import category_result
        category_fields = await category_result(db, league, m["home_team_id"], m["away_team_id"], week, m.get("category_adjustments"))
        home, away = category_fields["home_points"], category_fields["away_points"]   # recorded stat points, 1:1
        winner = category_fields["winner"]
        category_fields["decided_by_tiebreaker"] = False
        if not winner and m.get("is_playoff"):
            from services.category_tiebreak import playoff_tie_winner
            winner = await playoff_tie_winner(db, league, m["home_team_id"], m["away_team_id"])
            category_fields["decided_by_tiebreaker"] = bool(winner)
        winner_side = "tie" if not winner else ("home" if winner == m["home_team_id"] else "away")
    else:
        home = round(home_pts + float(adj.get("home") or 0), 1)
        away = round(away_pts + float(adj.get("away") or 0), 1)
        winner_side = _outcome(home, away)
        winner = {"home": m["home_team_id"], "away": m["away_team_id"], "tie": None}[winner_side]
        if m.get("is_playoff"):
            category_fields["decided_by_tiebreaker"] = False
        if not winner and m.get("is_playoff"):
            from services.category_tiebreak import playoff_tie_winner
            winner = await playoff_tie_winner(db, league, m["home_team_id"], m["away_team_id"])
            winner_side = "tie" if not winner else ("home" if winner == m["home_team_id"] else "away")
            category_fields["decided_by_tiebreaker"] = bool(winner)

    old = {"home_score": float(m.get("home_score") or 0), "away_score": float(m.get("away_score") or 0)}
    old["winner_side"] = ("tie" if not m.get("winner") else ("home" if m["winner"] == m["home_team_id"] else "away"))
    new = {"home_score": home, "away_score": away, "winner_side": winner_side}
    same_categories = "category_results" not in category_fields or all(
        m.get(k) == category_fields[k] for k in ("category_results", "home_category_stats", "away_category_stats"))
    if (old["home_score"], old["away_score"], old["winner_side"]) == (home, away, winner_side) and same_categories:
        return {"changed": False}

    result_changed = old["winner_side"] != winner_side
    if result_changed and m.get("is_playoff"):
        blocked = await _move_playoff_winner(db, m, m.get("winner") or "", winner)
        if blocked:
            return {"changed": False, "blocked": blocked, "would_be": new}

    now = datetime.now(timezone.utc)
    await db.matchups.update_one({"_id": m["_id"]}, {"$set": {
        **category_fields, "home_score": home, "away_score": away, "winner": winner,
        "rescored_at": now.isoformat(), "rescored_by": actor, "rescore_reason": reason},
        "$inc": {"rescore_count": 1}})
    if category_fields and not m.get("is_playoff") and not m.get("is_consolation"):
        from services.category_record import rebuild_category_record
        await rebuild_category_record(db, str(league["_id"]))
    from services.season_record import stage_prefix
    changes = _record_change(old, new, stage_prefix(m))
    for side in ("home", "away"):
        if changes[side]:
            await db.teams.update_one({"_id": ObjectId(m[f"{side}_team_id"])}, {"$inc": changes[side]})
    league_id, season = str(league["_id"]), league.get("season")
    for side, opp in (("home", "away"), ("away", "home")):
        tid = m[f"{side}_team_id"]
        mine, theirs = (home, away) if side == "home" else (away, home)
        q = {"league_id": league_id, "week": week, "team_id": tid}
        if season:
            q["season"] = season
        await db.week_summaries.update_one(q, {"$set": {
            "points_for": float(mine), "points_against": float(theirs), "win": winner == tid,
            "loss": bool(winner) and winner != tid, "tie": winner is None}})
    if result_changed:
        await _adjust_elo(db, m, winner_side)
    await db.audit_log.insert_one({
        "league_id": league_id, "actor_id": actor, "action": "matchup_rescored", "role": "system" if actor == "system" else "commissioner",
        "diff": {"matchup_id": str(m["_id"]), "week": week, "reason": reason,
                 "before": {"home": old["home_score"], "away": old["away_score"], "result": old["winner_side"]},
                 "after": {"home": home, "away": away, "result": winner_side}},
        "created_at": now})
    if result_changed and notify:
        await _tell_owners(db, notify, m, week, winner_side, league_id)
    return {"changed": True, "result_changed": result_changed, "before": old, "after": new}


async def _tell_owners(db, notify: Notify, m: dict, week: int, winner_side: str, league_id: str) -> None:
    for side, other in (("home", "away"), ("away", "home")):
        team = await db.teams.find_one({"_id": ObjectId(m[f"{side}_team_id"])}, {"owner_id": 1, "co_owner_ids": 1})
        verdict = "is now a tie" if winner_side == "tie" else ("is now a win" if winner_side == side else "is now a loss")
        for uid in [(team or {}).get("owner_id")] + list((team or {}).get("co_owner_ids") or []):
            if uid:
                try:
                    await notify(uid, "matchup_result_changed", f"Week {week} result updated",
                                 f"After a score update, your Week {week} matchup {verdict}.", league_id, "/matchups")
                except Exception as e:  # a failed notification must not undo the rescore
                    logger.warning("rescore notification failed: %s", e)


async def rescore_week(db, league: dict, week: int, **kw) -> List[Dict[str, Any]]:
    config = await db.scoring_configs.find_one({"league_id": str(league["_id"])})
    out = []
    async for m in db.matchups.find({"league_id": str(league["_id"]), "week": week, "status": "completed"}):
        res = await rescore_matchup(db, league, m, config=config, **kw)
        out.append({"matchup_id": str(m["_id"]), **res})
    return out


async def rescore_for_corrections(db, game_dates: set, *, notify: Optional[Notify] = None) -> Dict[str, int]:
    """After the NHL corrects games on `game_dates` (YYYY-MM-DD), re-score every
    closed week in every league whose dates cover one of them."""
    summary = {"leagues": 0, "matchups_changed": 0, "results_changed": 0, "blocked": 0}
    if not game_dates:
        return summary
    async for league in db.leagues.find({"season_start_date": {"$exists": True, "$nin": [None, ""]}}):
        weeks = await db.matchups.distinct("week", {"league_id": str(league["_id"]), "status": "completed"})
        hit = []
        for w in weeks:
            start, end = week_to_time_range(league, int(w))
            if start and end and any(start.date().isoformat() <= d < end.date().isoformat() for d in game_dates):
                hit.append(int(w))
        if not hit:
            continue
        summary["leagues"] += 1
        for w in hit:
            for r in await rescore_week(db, league, w, notify=notify):
                summary["matchups_changed"] += bool(r.get("changed"))
                summary["results_changed"] += bool(r.get("result_changed"))
                summary["blocked"] += bool(r.get("blocked"))
    return summary


def intervention_summary(m: dict) -> Optional[Dict[str, Any]]:
    """What league members are shown about a matchup the commissioner or the NHL
    changed after it closed: that it was re-scored, and every commissioner
    adjustment with its reason. None when nothing was changed."""
    log = m.get("adjustment_log") or []
    count = int(m.get("rescore_count") or 0)
    if not log and not count:
        return None
    rows = m.get("category_results") or []
    return {
        "rescored": count > 0, "rescore_count": count, "rescored_at": m.get("rescored_at"),
        "rescored_by_commissioner": bool(log) and m.get("rescored_by") not in (None, "system"),
        "adjusted": bool(m.get("score_adjustments") and any(m["score_adjustments"].values())) or any(
            r.get("adjusted") or r.get("overridden") for r in rows),
        "score_adjustments": m.get("score_adjustments") or {},
        "category_adjustments": m.get("category_adjustments") or {},
        "adjusted_categories": [r["category"] for r in rows if r.get("adjusted")],
        "overridden_categories": [r["category"] for r in rows if r.get("overridden")],
        "history": [{"at": e.get("at"), "reason": e.get("reason"), "by": "Commissioner",
                     "home": e.get("home"), "away": e.get("away"),
                     "category_adjustments": e.get("category_adjustments")} for e in log],
    }


def attach_intervention(matchups: list) -> list:
    for m in matchups:
        info = intervention_summary(m)
        if info:
            m["intervention"] = info
        for k in ("adjustment_log", "rescored_by"):         # the summary replaces the raw log (it carries user ids)
            m.pop(k, None)
    return matchups
