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

- Hits, blocked shots and faceoff wins come from the NHL `realtime` and `faceoffwins` reports. Their field
  names were written from the library's documentation and have not been checked against a live response from
  the development sandbox, which cannot reach the NHL. A stat is only written when the row carries its field,
  so a rename keeps the stored value instead of zeroing it, and the refresh summary lists it under
  `missing_fields` (also shown by `GET /api/admin/stats-status`). To check the names once, run
  `python scripts/check_nhl_fields.py` from any machine that can reach `api.nhle.com`.
- Playoff totals are not part of `players.*` (regular season only); playoff per-game stats are in `live_stats`.
