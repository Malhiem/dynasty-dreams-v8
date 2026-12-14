# DynaStats Fantasy Sports — Security Threat Model & Conventions

> **Audience**: backend + frontend contributors. Read this before adding any
> new HTTP endpoint, Socket.IO room, or admin action. Last updated
> Iter 230L–230m (post-audit hardening).

This document is the source of truth for the conventions enforced by the
February 2026 security audit. Every finding had a remediation pattern,
and those patterns are listed here as one-liners you can copy into new
code. If your endpoint or surface area can't be described by one of the
patterns below, it probably needs a security review.

---

## 1. Threat Model

We protect against three primary classes of attacker:

| # | Class                            | Example                                                                      |
| - | -------------------------------- | ---------------------------------------------------------------------------- |
| 1 | **Unauthenticated internet**     | Anonymous client hitting the public preview URL.                             |
| 2 | **Authenticated league outsider**| A logged-in user trying to read another league's data they don't belong to. |
| 3 | **Adjacent league member**       | A league mate trying to mutate someone else's team / proposed trade.         |

The three OWASP categories that map to those attackers — and that this
repo has had real findings against — are:

* **BOLA / IDOR (Broken Object-Level Authorization)** — the resource-id
  in the URL is trusted without checking the caller owns it.
  *(Cause of audit findings SEC-001 & SEC-002.)*
* **A01:2025 Broken Access Control** — admin / commissioner / read-only
  impersonation gates not enforced uniformly.
  *(Cause of P3 hardening: impersonation read-only.)*
* **A07:2025 Identification & Authentication Failures** —
  enumeration, missing rate limits, refresh tokens outliving a reset.
  *(Cause of P3 hardening: register enumeration, forgot-password
  throttle, refresh-token revocation.)*

---

## 2. The Seven-Endpoint Auth Pattern

Every `GET /resource/{id}` endpoint that returns league-scoped data
MUST follow this pattern, in this exact order:

```python
@router.get("/resource/{resource_id}")
async def get_resource(resource_id: str, request: Request):
    # ── 1. Auth FIRST, before any DB lookup ─────────────────────────
    # This is critical — without it, attackers can probe id-existence
    # via the 404-vs-401 timing difference even though the data is
    # nominally gated. SEC-002 specifically called this out.
    await _require_user(request)

    # ── 2. Then load the resource ───────────────────────────────────
    resource = await db.collection.find_one({"_id": _safe_object_id(resource_id, "resource_id")})
    if not resource:
        raise HTTPException(status_code=404, detail="Resource not found")

    # ── 3. Then enforce league membership ───────────────────────────
    await _require_league_member(request, str(resource.get("league_id") or ""))

    return resource_to_response(resource)
```

The helpers (`_require_user`, `_require_league_member`,
`_require_league_member_for_team`) live next to the routes that use them
(`routes/teams.py`, `routes/roster.py`). Membership semantics:

* Platform admin (`roles: ["admin"]`) — always passes.
* League commissioner / league admin / league owner — passes.
* Team owner or co-owner inside the league — passes.
* Anyone else — `403 Not a member of this league`.

### Why "auth first, then lookup"

If you reverse the order (lookup → existence check → auth check) an
attacker gets `404` for "doesn't exist" and `401` for "exists but not
auth'd". That's enough to enumerate every team-id in the system.
The whole point of P1+P2 was to close that channel.

### Endpoints currently following this pattern

* `GET /api/teams` *(any auth'd user; per-league check when scoped)*
* `GET /api/teams/{id}`
* `GET /api/teams/{id}/dead-cap-schedule`
* `GET /api/teams/{id}/depth-projections`
* `GET /api/teams/{id}/depth-lineup`
* `GET /api/teams/{id}/roster-truncated`
* `GET /api/roster/{team_id}`
* `GET /api/roster/{team_id}/detail`

---

## 3. Socket.IO Room Allowlist

Real-time eavesdropping is the second-easiest cross-user leak in any
multi-tenant app. Ours has two invariants:

### Connect handshake
Every Socket.IO connection MUST present a valid JWT. The order checked
is:

1. `auth: { token: "<jwt>" }` from `io(url, { auth })` (preferred).
2. `Authorization: Bearer <jwt>` header.
3. `access_token=<jwt>` cookie (web browsers — httpOnly cookies still
   flow on same-origin handshake).

If none of those decode to a valid `access` or `impersonation` token,
the server raises `socketio.exceptions.ConnectionRefusedError("authentication required")`.

### Join-room authorization
Once connected, `join_room` calls go through `_user_can_join_room(user_id, room_id)`
which enforces an **allowlist** (deny by default — adding a new room
namespace requires touching this function):

| Room prefix       | Who may join                                                                              |
| ----------------- | ----------------------------------------------------------------------------------------- |
| `user_{X}`        | Only the user whose authenticated id matches X.                                           |
| `league_{X}`      | Team owner / co-owner / league commissioner / league `admin_ids` / platform admin.        |
| `draft_{X}`       | Same membership rule, but evaluated against the draft's parent `league_id`.               |
| *(anything else)* | **DENIED**. Don't add a new namespace without extending the allowlist + this table.       |

The client-supplied `user_id` field in `join_room` payloads is
**ignored** — the server uses the verified id stamped on the session
during `connect`. Personal notification rooms always derive from the
authenticated id.

On connect the server also enters the socket into `user_{id}` and into the
`league_{id}` room of every league the verified user belongs to (derived from
the database, never from the client). League-wide events (`trade_processed`,
`championship_crowned`, `consolation_crowned`, `conference_crowned`,
`division_crowned`, `season_auto_snapshotted`) are emitted to
`league_{league_id}` only. Every `sio.emit` must pass `room=` or `to=`; the one
global event is `live_scoring_update` (public game scores, no league data).
`tests/test_iter245_socket_rooms.py` enforces this.

When a join is denied the server emits `room_join_denied` with
`{ room_id, reason: "not_authorized" }` so the client can react instead
of silently failing.

---

## 4. Auth Hardening Conventions

The P3 hardening pass added four invariants:

### 4.1 No register enumeration
`POST /api/auth/register` returns a **single generic** error for any
collision (`"Email or username is already in use"`). The error text
MUST be identical whether the email collides, the username collides, or
both. Test: `tests/test_iter230m_p3_hardening.py::test_p3_register_collision_uses_generic_error`.

### 4.2 Forgot-password throttle
`POST /api/auth/forgot-password` enforces:

* per-email: 1/min, 5/h
* per-IP: 3/min, 10/h

When throttled, the response shape is **identical to the success
branch** — this preserves the non-enumeration invariant (no `429`,
no different message). Every request — even for a non-existent email
— writes a row to `db.password_reset_throttle` so silent-drop timing
doesn't leak existence either.

### 4.3 Password reset revokes refresh tokens
On successful `POST /api/auth/reset-password` the user doc receives
`password_changed_at = now()`. The refresh endpoint compares the
incoming refresh token's `iat` against `password_changed_at`; any
older token returns `401 Session revoked — please sign in again` and
the cookies are cleared. This stops a stolen 7-day refresh token from
outliving a password reset. New tokens retain fractional epoch seconds and
new password-change timestamps retain ISO microseconds, avoiding false
revocation of a login issued later in the same second. Legacy integer-token
and Mongo datetime records remain supported; missing issue times are
rejected after a password change.

### 4.4 Impersonation modes
When an admin starts impersonation (`POST /api/auth/impersonate-start`)
the current sandbox endpoint permits only `is_test_account=true` targets and
issues `type=impersonation, mode=sandbox` tokens that allow writes. Ordinary
users cannot start impersonation, and real accounts cannot be targets.
Separately, tokens carrying `type=impersonation, mode=read_only` remain
strictly read-only.
`get_current_user` in `server.py` blocks any HTTP method outside
`GET/HEAD/OPTIONS` while that mode is active, returning
`403 Impersonation session is read-only — writes are blocked.` This
guarantee is enforced **globally** — every endpoint that calls
`get_current_user` inherits it automatically; no per-endpoint opt-in
required.

---

## 5. Reporting Issues

Found a new BOLA / IDOR / auth-bypass / room-leak in this codebase?

* If you can confirm exploitability: do **not** open a public PR.
  File an issue tagged `security:p1` with the affected file paths and
  reproduction steps.
* Pure hardening suggestions (rate limits, log redaction, CSP, etc.):
  file as `security:hardening` — those can go through normal review.

---

## 6. Regression Tests

The security invariants are guarded by:

* `backend/tests/test_iter230L_security_fixes.py` — SEC-001 + SEC-002
* `backend/tests/test_iter230m_p3_hardening.py` — P3 hardening pass
* `backend/tests/test_iter300_generated_access_matrix.py` and `test_iter301_off_path_league_access.py` — every
  route refuses a signed-out caller and a stranger unless `backend/tests/access_policy.py` says otherwise

Both files are part of the standard pytest suite. **CI must run them
on every PR.** If any test in those files fails, treat it as a release
blocker — the audit findings have regressed.


### Running the HTTP security regressions locally

Use a dedicated disposable API/Mongo stack, never the shared preview or a
database used concurrently by browser tests. Set `SECURITY_TEST_ISOLATED=1`,
`MONGO_URL`, `DB_NAME`, and `REACT_APP_BACKEND_URL` explicitly. The Mongo
settings must match the running API; fixtures verify this by registering a
fresh user and finding it in that database. Provide the isolated stack's
`ADMIN_EMAIL`, `ADMIN_PASSWORD`, and `JWT_SECRET` for sandbox and token-mode
checks. Fixtures create and clean up their own accounts and leagues.

## Read access to league data

Every endpoint that returns a league's data (waivers, trade threads and votes, the trade block, player
ownership and lineup history) requires a signed-in member of that league
(`routes/league_guards.require_league_member`); lists with no league filter are limited to the caller's own
leagues (`member_league_ids`). `backend/tests/test_iter258_read_authorization.py` checks anonymous, outsider and
member access. The admin account is only created when `ADMIN_PASSWORD` is set; there is no default password.

### Routes that take the league in the query or body

The generated access matrix (`backend/tests/test_iter300_generated_access_matrix.py`) calls every route as a
signed-out caller and as a signed-in stranger to a private league. The rule is default-deny: a route that answers
either caller must be listed in `backend/tests/access_policy.py` with the reason, so a new open route is a reviewed
decision. `test_iter301_off_path_league_access.py` covers routes the matrix cannot build a body for. The matrix found
and these changes closed:

- `GET /api/trades/conditional`, `GET /api/matchup-stars` and `GET /api/players/{id}/usage` need a league member.
  The first two answered anyone, signed out included.
- `POST /api/teams` refuses a private league unless the caller manages it. A team makes its owner a member, so any
  signed-in user could join any private league that was not full. Joining is `join-by-invite` or `join-public`.
- `POST /api/matchups/{id}/score-adjustment` signs the caller in before it looks the matchup up.
- `POST /api/auth/forgot-password` and `POST /api/auth/reset-password` answer 422 to a missing or malformed body,
  where they used to fail with a 500.

### Ownership percentages and their change

- `POST /api/players/ownership-bulk` needs a signed-in user, and a league member when a `league_id` is given. It used
  to answer anyone, including anonymous callers, with a league's ownership figures.
- The "across DynaStats" figure and its change over 7, 14, 30, 60 days or the season are aggregates over every league,
  private ones included. Only the daily percentage per player is stored (`ownership_snapshots`); no snapshot names a
  league, team or owner, so these numbers don't reveal anything about a private league.
- Open: `GET /api/players?league_id=…` is still public, so it returns each player's owning team in any league and the
  league's ownership share to anyone who knows the id. Closing it needs a decision on the join and browse flows.

## Admin access

- **Tiers.** Admin tools follow the permission tier (user, moderator, admin, senior_admin; an account with only
  `role=admin` counts as senior_admin). The league settings history and league search need admin; restoring a
  settings change needs senior_admin. A read-only view-as session cannot use them. (`services/admin_access.py`)
- **Changing tiers** (`POST /admin/platform/users/{id}/permission-tier`) is senior_admin only, needs a reason, is
  audit-logged, cannot target yourself, and granting admin or senior_admin needs the granter's own password again.
  Because a senior admin cannot change their own tier, another senior admin always remains.
- **The first admin.** `ADMIN_EMAIL` / `ADMIN_PASSWORD` is a one-time bootstrap: the account is created only while
  no senior admin exists, and an existing account's password is never overwritten (the disposable E2E stack, with
  `E2E_MODE`, is the one exception). After that, senior admins promote named people from the dashboard and the
  bootstrap account can be demoted. Start-up never writes the password to disk (it used to leave a plain-text copy
  in `/app/memory/test_credentials.md`; that file is no longer written).
  Every endpoint in `routes/admin.py` follows the tiers: reads (health, stats status, archived drafts, draft audit,
  player checks) need admin; everything else (seeding, season jobs, player imports, draft purge/restore) needs
  senior_admin. No admin tool depends on a specific email address.
- **Trade appraiser.** It is an internal tool for trade disputes, not a member feature. Everything under
  `/trade-analyzer` (appraise a real trade by id, appraise a hypothetical one, value a player or pick) needs admin, is
  refused in a read-only view-as session, and reads trades across leagues. `/players/{id}/projections` stays a member endpoint.
- **Trade votes and vetoes.** Voting is in `routes/trade_veto.py` (rules in `services/trade_veto.py`). Reading the tally
  and casting or changing a vote (`/trades/{id}/vote`, `/votes`) need membership of the trade's league, and the league's
  voting system (managers / commissioners / both) decides who may vote; each team has one ballot. Anonymous voting hides
  who voted how from everyone but commissioners. `POST /trades/{id}/veto-decision` (cancel / allow) is for commissioners,
  co-commissioners and platform admins only. A trade that met the veto threshold under "commissioner decides" is held by
  the trade engine and never processes until a decision is made. Teams in the trade (and their owners, co-owners and
  commissioners who own one of those teams) can't vote on it, and ballots they have somehow on file are ignored when the
  tally is counted. A commissioner who owns a team in the trade can still make the veto decision.
- **Trade block.** `POST /trade-block` lists only for a team the caller owns or co-owns, in a league they belong to; a
  commissioner or admin has no extra say over another team's block (commissioner mode never edits it). A listed player
  must be on that team's roster and a listed pick must be held by it (`services/trade_block.py`). Only the item's owner
  or its team's owner/co-owner can remove it. The league summary, team note and `GET /leagues/{id}/trade-block/retention`
  need league membership; the retention endpoint returns no teams or figures for a league without a salary cap.
- **One team per player.** `POST /roster/{team_id}/add` rejects a player already on any roster in the league, for owners and
  commissioners alike (before this, only a commissioner add was checked).
- **Commissioner mode (roster).** `POST /roster/{team_id}/drop` and `/add` accept `as_commissioner: true` only from a league
  manager (commissioner, co-commissioner, `admin_ids` or platform admin); anyone else who is not the team's owner gets 403.
  Without the flag, a manager is treated like any other non-owner. The override skips the drop/claim timing rules, the draft
  lock and position limits, but never the roster-full check, the salary cap, or the rule that a player cannot be on two
  teams in a league. Each use is written to League History (`commissioner_action`, `acted_by`) and the team's owners are
  notified (`services/commissioner_roster.py`). Lineup moves use `POST /teams/{id}/lineup`, which already lets managers
  past the lock and logs them. `GET /leagues/{id}/pending-trades` and `/leagues/{id}/trades` need league membership.
  Opening a pending trade's details as commissioner goes through `POST /trades/{id}/commissioner-view`, which records it in
  the activity feed; only managers can call it. A commissioner cannot accept a trade for a team: the only commissioner trade
  powers are `veto-decision` (cancel, or allow when held at the threshold).
- **Mutual cancel.** While a trade is in its review window (`pending`), any team in it can ask to cancel through
  `POST /trades/{id}/cancel` (`{"action": "withdraw"}` takes the request back). Only users who own a team in the trade
  can do this; the trade is cancelled only once every team has asked. Before acceptance (`proposed`) only the proposer can
  cancel. Multi-team trades also get a review window after the last team accepts, so the veto vote applies to them.

## Rating endpoints

- `GET /api/leagues/{id}/rating` needs a league member; an opted-out league answers `enabled: false` with no team list.
- `GET /api/teams/{id}/rating` is a 404 for private leagues unless the caller is a member, and for opted-out or sandbox
  leagues. Only members get the match-by-match `history` (it names opponents).
- `GET /api/users/{id}/rating` and `/api/u/{username}/rating` stay public lookups. Teams in private leagues count toward
  the number but are only named to the user themselves; opted-out leagues are not counted at all.
- `GET /api/teams/{id}/manager-skill` and `GET /api/u/{username}/manager-skill` follow the same rules: private-league
  teams are members-only, opted-out and sandbox leagues are not counted, and private leagues are never named to others. Only members see the names behind a team's best and worst adds, picks and trades.

## Trade roster pre-set

- `GET/PUT /api/trades/{id}/incoming-roster` are for the owners (or co-owners) of a team that receives players in the
  trade. Anyone else, including other league members, gets a 404 so the trade's existence isn't confirmed; a trade that
  isn't `pending` (processing) answers 409.
- `PUT` validates every choice server-side: the player must be coming to the caller's team, the section must be Bench,
  IR or Minors, IR/Minors eligibility is checked against the league's rules (`ir_eligibility_modes`, minors age and
  games-played limits) and the section must have room. The client's eligibility display is a convenience only.
- Trade proposals (new, counter, multi-party) call `check_retention_limits` before saving: a retention percentage the
  league disables, caps lower, or has no slot for is a 400 at proposal time, not only at execution. The client sends
  the percentage, so it is never trusted.
