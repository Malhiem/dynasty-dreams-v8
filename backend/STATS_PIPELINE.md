# Player stats pipeline

How player stats get into the database and stay current. Source today: the NHL public API
(`api-web.nhle.com` through the `nhlpy` library).

| Data | Written by | Where | Cadence |
|---|---|---|---|
| Season totals (goals, assists, hits, wins, saves, ...) | `services/season_totals.py` | `players.*`, mirrored to `player_season_stats` | every 3 h, plus `POST /api/admin/season-totals/refresh` |
| Per-game stats (drive matchup and roto scoring) | `live_scoring_worker.py` | `players.live_stats.{game_id}` | every 60 s while games are on |
| Games the live worker missed | `services/game_catchup.py` | same `live_stats`, plus `games` and `processed_games` | every 10 min until caught up, plus `POST /api/admin/game-catchup/run` |
| Rosters / team moves | `services/nhl_roster_sync_worker.py` | `players.current_team_*` | every 6 h |

## Rules

- **Season totals have one writer.** `refresh_official_totals` replaces a player's totals with the NHL's
  official numbers (`$set` on stat fields only; it never inserts or deletes players), so a correction fixes
  itself. Live per-game stats are never added on top. Each player carries `stats_updated_at`, `stats_source`
  and `season`. A response with far fewer rows than we have players is refused. When the season turns over
  (July), last season's totals are copied into `player_season_stats` first.
- **Per-game stats are not summed into totals.** The box score has no game-winning goals, power-play or
  short-handed points, or faceoffs, so a sum would be incomplete.
- **Catch-up** walks the schedule from a saved cursor (`system_state` `game_catchup`) to yesterday and records
  each finished regular-season or playoff game once (`processed_games` is the ledger, shared with the live
  worker). A game whose box score fails five times is marked `failed` and skipped so later days still process.
  When caught up it makes no network calls.
- **The seed (`seed_nhl_data.py`) upserts by `nhl_id`.** It no longer deletes players, so team, roster,
  ownership and any provider-id references to a player's `_id` survive a re-seed.
- **Trade conditions** read these season fields. `fantasy_points` is computed from the league's scoring
  settings; `live_fantasy_points` is that plus games currently in progress.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `SEASON_TOTALS_ENABLED` | `true` | set `false` to stop the totals worker |
| `SEASON_TOTALS_INTERVAL` | `10800` | seconds between refreshes |
| `GAME_CATCHUP_ENABLED` | `true` | set `false` to stop the catch-up worker |
| `GAME_CATCHUP_INTERVAL` | `600` | seconds between catch-up runs |
| `GAME_CATCHUP_DAYS_PER_RUN` | `10` | days processed per run when far behind |

Neither worker starts under pytest or `E2E_MODE`. Admin endpoints (site admin only): `GET /api/admin/stats-status`
shows the last refresh, the catch-up cursor and the number of failed games.

## Known gaps

- Hits and blocked shots come from the NHL `realtime` report and faceoff wins from `faceoffwins`
  (`hits`, `blockedShots`, `totalFaceoffWins`). The field names were checked against real responses on
  2026-12-03 and a sample is kept in `tests/fixtures/nhl_stats_sample.json`. A stat is only written when the
  row carries its field, so a later rename keeps the stored value instead of zeroing it, and the refresh
  summary lists it under `missing_fields` (also in `GET /api/admin/stats-status`). To re-check, run
  `python scripts/check_nhl_fields.py` from a machine that can reach `api.nhle.com`.
- Playoff totals are not part of `players.*` (regular season only); playoff per-game stats are in `live_stats`.

## Catch-up cursor and health warnings

- The catch-up uses the Eastern date (NHL schedule dates are Eastern), not UTC.
- A tracked game that is not final holds the cursor on its day for up to 2 days
  (`WAIT_FOR_UNFINISHED_DAYS`). Postponed games (`gameScheduleState != OK`) and games
  still unfinished after that do not block it. Held games appear as `waiting_on`.
- `GET /api/admin/stats-status` now returns `warnings`: failed refresh, renamed NHL
  fields, no refresh in 36 hours, catch-up more than 3 days behind, games that failed
  repeatedly. Staleness warnings apply only October to June.

## Running on several replicas, corrections, first-deploy backfill

- **One replica at a time.** Both loops take a lease (`services/worker_lease.py`, collection
  `worker_leases`) before each run. The lease also remembers when the job last finished, so
  replicas waking minutes apart do not each run it within one interval. A crashed holder's
  lease expires (20 min for the catch-up, 15 min for season totals).
- **Corrections.** After each catch-up run, games that finished in the last 3 days are
  re-read (at least 6 hours apart, at most 4 times each). Only players whose numbers
  changed are written. Summary: `system_state` `game_catchup.latest_recheck`.
  Matchup totals already stored as completed are not recomputed by this.
- **First deploy.** Box scores are fetched 4 at a time (`GAME_CATCHUP_CONCURRENCY`), and
  while there is still a gap the next run follows after 5 seconds instead of 10 minutes,
  so about 60 days of games should clear in minutes, not an hour. Failed games still hold
  the cursor until they hit the 5-attempt cap.

## Closing a week, and season fantasy points

- `POST /matchups/simulate-week` closes a week and refuses (409) until it is ready
  (`services/week_readiness.py`): its last day has passed (Eastern), the catch-up has
  collected through that day, and no recorded game in it is unfinished. Leagues with no
  `season_start_date`, or where the stats feed has never run, are not held.
- **A closed week is not final** (`services/matchup_rescore.py`). It is re-scored when
  (a) the NHL corrects a game or the catch-up backfills one into that week (done by the
  catch-up loop right after the re-read), or (b) the commissioner calls
  `POST /matchups/rescore-week` or `POST /matchups/{id}/score-adjustment` (points added
  to either side, with a required reason; kept through later corrections). In category
  leagues the override is by category instead: `category_stat_adjustments` (stats added or
  taken off per side) and/or `category_winners` (a category assigned to home, away or tie
  while the stats stay as they were; shown as `overridden` in `category_results`). A flipped result (win, loss or tie) also updates both teams' wins, losses, ties
  and points, the week summary, the ELO change (redone from the pre-game ratings; later
  games are not replayed), the next playoff slot, and notifies both owners. Each change is
  written to `audit_log` (`matchup_rescored`) with before and after; adjustments are in
  `adjustment_log` on the matchup.
- Not reversed: XP already granted for a win. Refused with a reason: a playoff flip once
  the next round has been played, a flipped final after the champion was crowned, a
  playoff tie, and results set by hand with mark-winner.
- Season fantasy points come from `services/condition_metrics.season_points_in_league`
  (stats under the league's scoring). `players.fantasy_points` is not maintained by any
  job and is used only when a player has no stats at all.

## Showing members what changed

Matchup endpoints (`/matchups/{league}`, `/current-week`, `/results`) add an `intervention`
summary to any matchup that was re-scored or adjusted: `rescored`, `rescore_count`,
`adjusted`, the adjusted and awarded categories, and a `history` of commissioner
adjustments with their reasons (the commissioner is shown as "Commissioner", not by id).
Web (`ScoreAdjustmentNotice`) and mobile (`ScoreAdjustmentNotice`) show it to every
member as an amber strip (commissioner) or blue strip (NHL correction). The commissioner
alone gets "Adjust score" on a closed week (points, or per-category stats and awards).

## Projected vs actual for a closed week

`services/week_projection.py`, served by `GET /matchups/{league_id}/week-projection?week=N` (any league member).
A player's projection is points per game (season totals under the league's scoring) x expected games:

- games = the NHL games their team played that week (`games`, by team abbreviation and date);
- goalies skip the second game of a back-to-back (4 games with one back-to-back = 3; three in a row = 2);
- an injured (IR, IR-LT, OUT) or suspended player is projected for 0 games; a day-to-day player (DTD, no IR needed) for half of them (`DAY_TO_DAY_SHARE`);
- points per game mixes last season (`player_season_stats`) with this season: this season's weight is games played / 20 (`BLEND_FULL_GAMES`), so early weeks lean on last season; a rookie uses this season only.

A player or team "met" the projection when within 1 point or 5% (whichever is larger); otherwise it exceeded
or fell below it. The projection is saved in `week_projections` when the week closes (or the first time it is
asked for on a week closed earlier), so later injuries and trades do not change how the week is judged.
Limits: points per game includes the week itself, injury status is as of that moment (there is no status
history), and a goalie's rest days are inferred from the schedule, not from who the coach starts.

## Standings order and division crown

`services/standings_rank.py`. Standings, division/conference ranks and playoff seeding (`rank_teams`):
most wins, then the league's tiebreakers in the order its league manager chose (League Administration >
Tiebreakers; league field `standings_tiebreakers`). Options: wins against the other tied teams, wins in their
own division, wins in their own conference, most points scored, points scored against the tied teams. The
default order is wins against the tied teams, points scored, points scored against the tied teams (team id
last, only to keep the order stable). A division winner is crowned when
the last regular-season week closes: the team ranked 1st among that division's teams by the same order, so the
crown always matches the division table. Head-to-head is read from closed regular-season matchup rows, so
re-scored and commissioner-adjusted results count as they now stand. The conference winner is crowned by
winning the conference final, not by a tiebreak.

Category leagues (`scoring_format: h2h-categories`) rank on most wins, then their own tiebreakers, because each matchup
is decided by categories won (`home_categories_won` / `away_categories_won` on the closed matchup): most categories won,
categories won against the other tied teams, categories won inside the division, inside the conference, then points
scored (`CATEGORY_OPTIONS`; the league manager can reorder or switch any off). Points rules saved before a league
switched to categories are ignored in favour of this default. True rotisserie leagues are ranked by roto points
(`roto_tiebreak`), not by this module.

## Trophies

`services/trophies.py`, shown in the Trophy Room and League History. New: Runner-up (the team that lost the
championship final, `playoff_runner_up_at`) and Playoff MVP (the player with the most fantasy points for his team across the
playoff weeks, computed when the season is completed and saved in the season snapshot). A league manager can switch any
trophy off (`trophies_enabled`, League Structure > Trophies); a missing key is on. Switching one off hides it and
deletes nothing. Team awards that conditional trades read (division winner, champion, ...) are not affected.

## Scoring format decides the settings and the awards

`services/standings_rank.scoring_family(league)` (mirrored by the frontend `scoringFamily`) sorts the
scoring formats into three families: **points** (total points, head-to-head points), **categories**
(head-to-head categories, each category) and **roto** (rotisserie).

- **League Administration → Scoring**: a points league shows the skater/goalie point values; a categories or
  roto league shows only the category picker (a weekly matchup is won on categories, so there are no point
  values). The scheduling-cadence, tiebreak and roto-playoff options appear for roto only. The tiebreaker order
  card already offers points or category options by format.
- **Awards** (`routes/seasons._build_season_trophies`): the President's Trophy goes to the most points scored in a
  points league, and to the most categories won (then points scored) otherwise (`categories_won` is stored on each
  team in the season snapshot, summed from the closed regular-season matchups). Season MVP, Best Goalie and Best
  Defenseman use fantasy points in a points league; elsewhere a player's output is the average, over the league's
  categories that apply to his position, of his total as a share of the best at that position (lower-is-better
  categories inverted), 0-100. Playoff MVP is points-based and is not given in category or roto leagues.
- `h2h-each` is scored like `h2h-categories`: weekly matchups are decided on categories won
  (`services/standings_rank.uses_category_matchups`), and its standings are ranked on the **category record**
  (`category_wins`, then the league's tiebreakers) instead of matchup wins.
- **Weekly win or loss vs categories won** is chosen by the scoring format (League Setup), not a separate setting:
  *Head-to-Head Most Categories* (`h2h-categories`) gives the week to whoever takes more categories (5 of 9 beats 4 of 9 =
  one win) and the standings count those wins, losses and ties (`standings_basis` = `matchup_record`); *Head-to-Head Each
  Category* (`h2h-each`) counts every category (5 of 9 adds 5-4 to the Cat. W-L-T, the opponent's 4-5) and the standings
  count that record (`category_record`). Both store the weekly result and the category record. Changing to either
  rebuilds the category record so earlier weeks count.
- **Playoff matchups** follow the format too: the winner stored on a category-league matchup (more categories won; a
  commissioner's mark for a tie) is what the bracket shows and advances, never the fantasy-point totals, and the
  bracket cards show categories won (`home_categories_won` / `away_categories_won`).
  A tied playoff matchup (any head-to-head league) is settled by the league's **playoff tiebreakers**
  (`playoff_tiebreakers`, League Administration → League Structure): an ordered list of the same rules as the
  regular season for the league's format, plus `higher_seed` (the regular-season standings order, the default). The
  first rule that separates the two teams decides (`services/standings_rank.break_tie`,
  `services/category_tiebreak.playoff_tie_winner`), judged on the regular-season matchup rows. The matchup is flagged `decided_by_tiebreaker` and the bracket says so. If no rule
  separates them (or none is on), nobody advances until the commissioner marks the winner.
- **Playoff results are kept out of the season record** (`services/season_record.py`). `wins`, `losses`, `ties`,
  `points_for` and `points_against` on a team are regular-season only, so seeding, tiebreakers and the standings stop
  moving once the playoffs start. Playoff games count in `playoff_*` fields and consolation games in
  `consolation_*` fields (closing a week and re-scoring both write to the stage the matchup belongs to). The
  bracket page shows them as "Playoff standings" (`GET /leagues/{id}/playoff-standings`). Leagues that counted
  playoff games in the season record are corrected once at startup (`separate_playoff_results`, idempotent, marked
  per matchup with `record_separated`). Recalculate league stats skips playoff and consolation games.
- **Category leagues score recorded stat points, not a scoring formula.** A category matchup's `home_score` /
  `away_score` are the teams' points (goals + assists) 1:1 from the player stats, with commissioner stat
  adjustments applied; the points-scoring settings (skater/goalie point values) are not used. They are shown
  in the standings as PF / PA / +/-, hidden by default and turned on in Customize ("Points scored"; a "Show
  points scored" toggle on mobile).
- **Weekly W-L-T** is hidden by default in a categories-won league (standings Customize → "Weekly matchup record").
- **Settings history**: every league settings update stores what each changed field was and became in
  `league_settings_history` (TTL 30 days). Site admins read it at `GET /admin/leagues/{id}/settings-history` so a change
  can be undone; commissioners are warned before changing the scoring format, standings points or tiebreakers. **Restore** (Admin dashboard → Settings History,
  `POST /admin/leagues/{id}/settings-history/{entry}/restore`) puts one change's previous values back (a setting that
  had no value is removed). A setting changed again since is left as it is and reported. The restore is itself
  recorded (`restores`, role `site_admin`) and audited, and a change can be restored once.
  **Back to before this change** (`?through=true`) undoes that change and every later one, newest first, so a league
  that changed format several times can go back across all of those versions. Nothing a format change leaves behind
  is deleted (scoring values, categories, standings points and tiebreakers stay on the league), and every version
  is kept for 30 days, so the earlier ones remain available.
- **Standings points** (`standings_points`, default `{"win": 2, "tie": 1, "loss": 0}`, each 0-10, set in the same
  card): category leagues are ranked on points = wins x win + ties x tie + losses x loss, counted from the record
  the format uses (category record or matchup record), before the league's tiebreakers. This also
  sets playoff seeding and the division crown. Points leagues are still ranked on wins.
- **Games back** (`services/standings_rank.games_back`): half the gap in (matchup wins minus losses), except in a
  category league ranked on its category record, where it is the gap in standings points divided by the points a win
  is worth (6 points back at 2 per win = 3 games back). A league that awards one win per matchup keeps the matchup form.
  The standings endpoint returns `category_record` (`wins`/`losses`/`ties`, null outside category leagues) per team and the
  league's derived `standings_basis`; the web table shows it as a "Cat. W-L-T" column (toggleable) and the mobile row as "Cat W-L-T".
- **Category record** (`services/category_record.py`): each closed matchup stores `home_categories_won`,
  `away_categories_won` and `categories_tied`; the team counters `category_wins` / `category_losses` /
  `category_ties` are rebuilt from the closed regular-season matchup rows after a week closes and after every
  re-score or commissioner adjustment, never incremented, so they cannot drift. Matchups closed before this
  change have no `categories_tied`; it is counted from `category_results` when missing.
- **Category winners**: at season completion, category and roto leagues get one award per scoring category
  (`services/trophies.category_awards`): the team with the best season total in it (lowest for lower-is-better
  categories; ties share it; a category nobody scored in, or everyone tied, is skipped). Stored in the snapshot as
  `category_awards`, shown as "Category Winner" banners in the Trophy Room, and switchable with the
  `category_winners` trophy toggle. Not given in points leagues.

## ELO ratings

Source: `backend/routes/ratings.py`. A closed matchup updates both teams (standard ELO, start 1500) and records
`rating_before/after`, `delta` and the `k` it used in each team's `rating_history`.

- **Opt-out.** A league with `elo_enabled: false` (League Administration > League Setup) or a Test Sandbox league is
  not rated: closing a week there changes no rating, and its teams are left out of every pool and user rating.
  The change goes through the normal settings history (30-day restore).
- **League difficulty.** A team with no rating history starts from its owner's rating in other counting leagues
  (matchup-weighted, pulled toward 1500 until the owner has 20 rated matchups) instead of a flat 1500, so a strong
  league is made of strong ratings and beating its teams is worth more. Teams with fewer than 10 rated matchups use
  K 48 (otherwise 32) so a new rating settles faster; each result is still zero-sum.
- **Tiers.** Percentiles are taken only over teams that have 5 or more rated matchups in counting leagues with at
  least 4 teams; below 5 rated matchups a team or user is `Unranked` (`percentile: null`, `provisional: true`). A
  league's percentile compares its average with other qualifying leagues.
- **Re-scoring** redoes a result from the stored pre-game ratings and the `k` that was stored with it (32 for old entries).

## Manager skill: lineup efficiency, waiver, draft and trade value, percentiles and badges

Sources: `services/lineup_efficiency.py`, `services/waiver_value.py`, `services/manager_skill.py`, endpoints in
`routes/manager_skill.py` (`GET /api/teams/{id}/manager-skill`, `GET /api/u/{username}/manager-skill`). Display only:
none of it feeds standings, tiebreakers or ELO.

**Lineup efficiency.** For every day a team's players had games, `actual` is the fantasy points of the players who
counted (owned at puck drop and in an active section, the same rule as daily scoring) and `optimal` is the best
lineup that day from all players the team owned who played. Slots: 2 C, LW, RW, a W flex, 2 D, a UTIL and
`league.goalie_slots` goalies (default 2, an assumption: the lineup code has no per-position active caps).
Efficiency is the season's `actual / optimal`; a user's number pools points over their teams.

**Waiver value.** For each add (ownership source `add` or `waiver`): the points the added player scored while in an
active slot, minus the points of the player dropped in the same transaction (a release within 2 minutes on the same
team, not a trade/admin move) over the same window, capped at +/-100 per add. No drop counts as 0. A benched add earns
nothing and a bad swap is negative, so churn is neutral in expectation. Trades and draft value are not scored.

**Draft value** (`services/draft_value.py`). In a completed draft each drafted player gets his points in the sport's futures
horizon after the pick (hockey: four years, as for trades). The slot equivalent of overall pick k is the k-th best total in that draft, and a pick is worth the
player's points minus that, capped at +/-150, credited to the team that made the pick. It is zero-sum per draft and
needs no outside rankings. A draft is scored once the whole window since its last pick has passed; before that its picks are pending.

**Trade value** (`services/trade_value.py`). For an executed two-team trade, a side's value is what its incoming assets
produced for it minus what the other side's incoming assets produced for it (zero-sum, capped at +/-150). A player
counts for the points he scores on the receiving team while in an active slot, until he leaves it or the horizon ends.
A pick counts as the player it became: when the pick is used, that player's production from then on counts for the team
that made the pick (a pick the receiver traded on counts 0 here; it belongs to its own trade). A prospect counts like
any player, so nothing until he plays. Futures take time: a trade is **pending**, with no verdict, percentile or badge,
until the horizon has passed (by sport; hockey is 4 years if either side got a pick or a prospect and 1 year for veterans only, other sports default to 2 years and 1 year) and every pick
in it has been used. So a star-for-futures trade shows as pending while the picks are unspent, then settles on what the
futures actually delivered against the star. Multi-team trades are not scored.

**Cache and percentiles.** `manager_skill` holds one document per team, rebuilt nightly by a leased worker and on
demand when a team has none or a stale (over 26 hours) one. Percentiles compare with every qualifying team (league not
opted out or a sandbox, at least 4 teams): lineup needs 10 scored game days, waiver value 3 adds, draft value 5 scored picks, trade value 3 settled trades, otherwise the
measure is `provisional` with no percentile and no badge.

**Badges.** Lineup Genius, Waiver Wizard, Draft Savant and Trade Shark at Top 25%, 10%, 5% and 1%; a manager
shows the best level reached. Visibility matches ELO: opted-out and sandbox leagues are not counted, private-league
teams are for members only, and a user's public number includes private leagues without naming them. Members also see
a team's best and worst adds, picks and trades.

## Trade roster pre-set

While a trade is processing (`status: pending`, after acceptance, until `processes_at`), the owner of each team that
receives players can choose Bench, IR or Minors for each one (`services/trade_presets.py`, `routes/trade_presets.py`,
UI `IncomingRosterCard` on the trade page). Choices are stored on the trade as `incoming_presets[team_id][player_id]`.

- IR needs an injured player whose status the league accepts (`ir_eligibility_modes`); Minors needs the player to be
  within both of the league's minors limits (`prospect_max_age` AND `prospect_max_career_games`; going over either loses prospect status, and a prospect flag does not override that); the section must have room
  (`ir_slots`, `minors_spots`; 0 disables it). Rules live in `services/roster_compliance.py`, shared with
  `GET /teams/{id}/compliance`.
- The response also carries what the trade is judged on, for the players received and the players sent: every category
  the league scores (non-zero weight in `skater_scoring` / `goalie_scoring`; the defaults when none is configured),
  games played, fantasy points and FP/G in the league's scoring, and cap hit (the player's contract on his current
  team; only when the league has a salary cap, so no salary figures appear otherwise), with totals for each side. The
  lines come from `services/player_lines.py`, the same helper the Rosters page uses.
- Scoring-config category ids and player/game-log field names differ (`blocks` vs `blocked_shots`, `shots_on_goal` vs
  `shots`/`sog`, `shorthanded_points` vs `short_handed_points`). `services/stat_categories.py` is the one alias table:
  labels, abbreviations and the fields each category reads from. Aliased values are fed into the fantasy-points
  calculation, so a category that is shown is also counted. A category the data doesn't carry (takeaways/giveaways
  exist only in game logs, not on season records) is shown as "—", never as a misleading 0.
- Windows: Season (stat bucket), Last 30 days and Last 7 days. Nothing populates `players.stats.l30`/`l7`, so the
  windows are summed from `player_game_logs` (skaters) and from `live_stats` by game date (goalies, who have no
  game logs). Rate stats (SV%, GAA) aren't additive and show as unavailable in a window; a window with no games is null.
- Each line carries `minor_eligible`, computed by `utils.roster_rules.compute_minor_eligible`, and the card renders the
  same Sprout `MinorEligibleBadge` as the rosters and player pool. That function is the single rule for the badge, the
  Minors button, minors auto-placement, the roster page and the roster-legality check: age (from the birth date, else
  the stored age) <= the league's prospect max age AND career games <= its prospect max career games (League
  Administration -> Rosters, `prospect_max_age` / `prospect_max_career_games`, defaults 24 / 100; the legacy
  `minors_max_*` fields have no screen and are only a fallback; see `utils.roster_rules.minors_limits`); a value not on record counts as
  within the limit. A minors player who goes over a limit makes `GET /teams/{id}/compliance` report `minor_ineligible`,
  and the Team page shows an "This roster is illegal" banner (`IllegalRosterBanner`).
- Age and date of birth are part of how a trade is judged: every line carries `age` and `birth_date`, and the totals show
  each side's average age. Age is always computed from the birth date (`utils.roster_rules.player_age`, which reads
  `birth_date`, `date_of_birth` or `dob`), not from the stored `age`. The same values are returned by the roster
  detail, the player pool (`GET /players`) and the profile (`GET /players/{id}`), and shown as an Age column on the
  roster, pool, trade offer and trade card, with the DOB on the player card (`PlayerAgeDob`). An unknown age shows
  "—" and is never defaulted.
- Retention: incoming players show the cap hit, the part the sending team keeps retained, and the charge that lands on
  the receiver; outgoing players show what the caller keeps retained and the cap that actually leaves. Draft picks in
  the trade are listed on each side with no valuation (there are no draft-pick rules yet).
- Proposals (new, counter and multi-party) are checked by `salary_policy.check_retention_limits` before they are saved:
  retention enabled, percentage within `salary_retention_max_pct`, and a free retention slot (`salary_retention_slots`,
  max 3) for each player a team retains on. Ownership and the cap are still checked at execution.
- The response previews the roster as it will stand after the trade, including each preset's effect on the cap
  (IR and minors can be charged differently), and lists illegal-roster reasons: too many or no players, over the salary
  cap, under the cap floor (a new reason, now also reported by the compliance endpoint), healthy player on IR, an
  ineligible player in the minors. The UI shows them as a banner; the trade is not blocked by them.
- When the trade executes, sent players leave the lineup and incoming players go to their preset section. A preset
  that is no longer valid (the player healed, aged out, the section filled) is replaced by Bench and the owners get a
  `lineup_problem` notification in the bell. Players with no preset go to Bench. A failure here never undoes the trade.

## Player identity: date of birth and draft class

A new player is only created with a valid date of birth (`services/player_identity.py`). `identity_fields()` stores it as both
`birth_date` and `date_of_birth` (the two names already in use) and derives `draft_eligible_year`: the first NHL draft the player
could enter, i.e. birth year + 18, one year later when the birthday falls after Sept 15 (the NHL cut-off). A player who was in
a draft class but never selected is still valid; the draft year is eligibility, not a pick.

Where it is enforced: `POST /admin/players` (422 without a plausible DOB, 14-60 years old), CSV commit and bulk import (rows
that would create a new player and have no DOB are skipped and reported; updating an existing player needs none), the NHL
sync's new-player inserts, the draft-class sync (admin and nightly: rankings rows without a `birthDate` are skipped).

Known gaps: the picks backfill (`services/prospect_backfill.py`) reads the draft-picks feed, which carries no birth date, so
it is not covered; players created before this rule are not audited.

### Career table on the player card

`GET /players/{id}` returns `career`: NHL regular-season rows from the NHL profile's `seasonTotals` (`services/career_seasons.py`;
playoff and non-NHL rows excluded). Columns are only what the profile carries (skaters GP G A PTS +/- PIM PPP SOG; goalies
GP W L OTL GAA SV% SO); hits, blocks and fantasy points are not in the season totals, so they are not shown for past seasons.
The card shows "No NHL season totals on record" instead of inventing numbers.

## Appraisal backtest (age curve, steadiness, draft slots and classes)

`scripts/backtest_player_appraisal.py` answers, from real NHL data, the questions the forward-looking trade appraisal depends
on, before any number is put into the product. Nothing here changes trade value, which stays the realised production over the horizon.

```
python scripts/backtest_player_appraisal.py check                     # field names; run where api.nhle.com is reachable
python scripts/backtest_player_appraisal.py fetch   --out DATA_DIR    # skater seasons, bios, draft picks -> CSV (resumable)
python scripts/backtest_player_appraisal.py analyze --data DATA_DIR [--weights goals=3,assists=2] [--cases "Name,Name"]
python scripts/backtest_player_appraisal.py demo    --out DIR         # offline, synthetic data with planted answers
```

Logic is in `services/appraisal_backtest.py` (age curve, steadiness) and `services/appraisal_prospects.py` (slot tables, class
effects, blend validation); both are pure functions over three tables and are tested against `scripts/appraisal_synth.py`.

- **Age curve**: year-over-year change by age and position (F/D), games-weighted, player-level bootstrap. Production is per game
  as a multiple of the average skater of that season and position, so scoring eras cancel. Players who leave the league are
  missing from year-over-year pairs; `retention` shows how much that flatters the older ages.
- **Steadiness**: spread of log production over the last four qualifying seasons after removing the age curve. The test is a regression of next
  season's value (0 if he stops playing) against the window average, with steadiness x years past the peak; the recommended maximum
  shift is the lower end of the 90% interval, rounded down to a half year, so it is 0 unless the data rule out "no effect".
- **Draft slots and classes**: every pick, played or not, is followed season by season; slot buckets 1-3, 4-10, 11-20, 21-32,
  33-64, 65-128, 129+. Class effects are estimated separately for picks 1-10 and 11-64 (variance components and their correlation).
  Predictions blend slot expectation, own results (weight games / (games + K)) and classmates' results (leave-one-class-out, classmates enter only as of the prior season).

Limits: the NHL fetch and its field names are unverified from the build environment (`check` verifies them); goalies are
excluded; junior and AHL results are not used yet (a prospect with no NHL games is judged on slot and class alone); the time-on-ice
`toi_pg` column is fetched but not used.
