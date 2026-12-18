# Local E2E tests

This stack runs MongoDB, the API, and the React app in containers. Nginx serves the app and reverse-proxies `/api` to the API, so Playwright exercises same-origin cookie authentication.

## Prerequisites

Install Podman and `podman-compose`. The wrapper defaults to `podman-compose`; set `PODMAN_COMPOSE_CMD` if a compatible provider is preferred.

## Run

```sh
./e2e/run.sh
```

The script uses Compose project `dynasty-dreams-e2e` by default, removes its volumes before startup, runs the `e2e` service, then removes the stack and volumes. Override `E2E_PROJECT_NAME` to run an isolated stack.

## Playwright UI mode

Use UI mode to choose and run tests from Playwright's browser interface. Unlike `./e2e/run.sh`, these commands leave the stack running while the UI is open.

```sh
P=dynasty-dreams-e2e
C="podman-compose -p $P -f docker-compose.e2e.yml"

# Optional: begin with an empty E2E database.
$C down --volumes --remove-orphans

# Start the services Playwright needs.
$C up --detach --build mongo backend web

# Serve Playwright UI locally, then open http://127.0.0.1:9323.
$C run --rm --build -p 127.0.0.1:9323:9323 \
  e2e npx playwright test --config=e2e/playwright.config.ts \
  --ui --ui-host=0.0.0.0 --ui-port=9323
```

The browser tests run inside the Compose network, so their base URL is `http://web`; do not change it to `localhost`. The suite is TypeScript; run `cd e2e && npm run typecheck` to validate it. When finished, stop the UI with `Ctrl+C`, then remove the stack and its test data:

```sh
$C down --volumes --remove-orphans
```

The initial test logs in with the test-only admin account configured in `docker-compose.e2e.yml`. `E2E_MODE=true` disables background workers and marks payment endpoints unavailable with HTTP 503. It must never be used outside the E2E stack.

For browser debugging, the app is published only on `127.0.0.1:3000` while the stack is running.

## Backend pytest suite

`backend/tests/` talks to a real MongoDB and a running API, and its fixtures can delete data. Run it only against this disposable stack, never against a shared or preview environment. `backend-tests` is a Compose profile: it adds `api-proxy` (nginx without the SPA build, answering to the hostname `web`) and the `pytest` service.

```sh
P=dynasty-dreams-backend-tests
C="docker compose -p $P -f docker-compose.e2e.yml --profile backend-tests"  # or podman-compose

$C down --volumes --remove-orphans          # optional: start from an empty database
$C up --detach --build mongo backend api-proxy

$C run --rm pytest                          # whole suite
$C run --rm pytest tests/test_iter230L_security_fixes.py tests/test_iter230m_p3_hardening.py
$C run --rm pytest tests/test_iter233_auto_pick_authorization.py   # any pytest arguments

$C down --volumes --remove-orphans
```

- The `pytest` service runs `e2e/backend-tests.sh`. It refuses to start unless `MONGO_URL` is `mongodb://mongo:27017`, `DB_NAME` is `dynasty_dreams_e2e`, `REACT_APP_BACKEND_URL` is `http://web` and `TEST_SUITE_ISOLATED=1`, matching `tests/isolated_seed.py`.
- The repo is mounted read-only and copied to `/app` inside the container, because the suite hard-codes `/app/backend`, `/app/frontend/src` and `/app/mobile/src`. The script also writes the gitignored `/app/frontend/.env` and `/app/backend/.env` that some tests read. Nothing is written to your working tree except `test-results/junit.xml`.
- Tests run serially. They share one database and sweep it between modules, so do not add `-n` parallelism.
- Do not run `api-proxy` and `web` together; both claim the hostname `web`.
- `E2E_MODE=true` is set for both the API and the test process. It makes payment endpoints return 503 and lets `import server` work without the private `emergentintegrations` package.
- `test_draft_salary_feasibility.py` writes to its own `draft_disposable_salary_tests` database on the same Mongo (it insists on a name containing "draft" and "disposable").
- `BACKEND_TESTS_API_ONLY=1` makes tests that need the React app (e.g. `test_frontend_loads`) skip; the Playwright suite covers those.

## Backend coverage

Two processes run backend code during the suite: the API container and the pytest process (tests that `import server` or mount a router in-process), so both are measured. Add the coverage override and ask the pytest service to measure itself:

```sh
mkdir -p test-results/coverage && chmod -R 777 test-results
C="docker compose -p $P -f docker-compose.e2e.yml -f docker-compose.coverage.yml --profile backend-tests"
$C up --detach --build mongo backend api-proxy
$C run --rm -e COVERAGE_RUN=1 pytest
$C stop --timeout 30 backend                # lets the API write its coverage data
python3 -m pip install coverage==7.18.0
python3 .github/scripts/coverage_report.py test-results/coverage
```

The report prints totals per folder, writes `coverage.xml`, `coverage.json` and `htmlcov/` next to the data, and exits
non-zero when total coverage is below `backend/coverage-floor.txt`. When a change raises coverage by a point or more, raise
the floor in the same pull request; it must never go down. `backend/.coveragerc` decides what counts (tests, `scripts/` and
`seed_*.py` do not). GitHub Actions does all of this for the backend job and shows the numbers on the run summary.

On pull requests the backend job also prints how much of the code the pull request adds or changes was run by the tests
(`diff-cover`, compared with the base branch) and fails the build when less than 80 percent of those lines were run. To see it locally, run
`python3 -m diff_cover.diff_cover_tool test-results/coverage/coverage.xml --compare-branch=origin/main --src-roots backend`
after `pip install diff-cover`.

## Test results on GitHub

`.github/workflows/tests.yml` runs the backend pytest suite, the web app's jest tests and lint, and these Playwright
tests on every pull request and push to `main`, using the same Compose stack as above. Open the run on the repository's
Actions tab: the summary page lists passed, failed and skipped counts and the names of failed tests, and the
**Artifacts** section has the full results for 14 days:

- `backend-results`: `junit.xml`, the coverage report (`coverage/`: `summary.md`, `coverage.xml`, `htmlcov/`) and, when something failed, the API log.
- `e2e-results`: the Playwright HTML report (`playwright-report/`, open `index.html`), traces and screenshots of
  failures (`test-results/`), `results.xml` and the API log.
- `frontend-results`: the jest results as JSON.

Lint is informational because some files were already over their size ceilings when it was added.
With `CI=true` the Playwright config retries a failing test twice and also writes the HTML and JUnit reports.

## League Setup / Rotisserie acceptance coverage

`tests/league-scoring.spec.ts` exercises all five League Setup scoring buttons,
their H2H restriction message, and persistence through the league API. It also
checks the real Rotisserie endpoint with 12 uniquely ranked teams, each with two
contributing players: goals alone, assists alone, then both categories. Each
category must award 12 through 1 points; combined totals must sum those awards
and sort the leader first. Separate tests cover category-rank columns, playoff
availability in setup/standings/the bracket API, and season-completion champion.

The typed fixture uses the existing authenticated league creation API and the
`mongodb` dev dependency to seed only `mongo/dynasty_dreams_e2e` inside Compose.
It refuses to run unless `E2E_BASE_URL=http://web`. Every test creates a unique
league; only that new league's auto-created team is replaced. Fixture data stays
available for debugging in the disposable volume.

Weekly allocation is explicitly `test.fixme`: the Rotisserie endpoint currently
has no period parameter or historical team-stat source. The numeric test proves
current roster aggregate calculations, **not** season-long ownership history or
weekly accumulation. It does not mock missing behavior or treat it as passing.
Tied-category policy and rate-stat aggregation are outside this focused fixture.
The acceptance tests intentionally fail while the corresponding functionality
is missing; do not convert observed failures to expected failures.

To run through the installed provider and retain failure evidence (from the repo
root in WSL):

```sh
podman compose -p dynasty-dreams-e2e -f docker-compose.e2e.yml up -d --build mongo backend web
podman compose -p dynasty-dreams-e2e -f docker-compose.e2e.yml build e2e
RUN=roto-e2e-$(date +%s)
podman compose -p dynasty-dreams-e2e -f docker-compose.e2e.yml run --name "$RUN" \
  -e PLAYWRIGHT_JSON_OUTPUT_FILE=/work/results.json e2e bash -lc \
  'npm --prefix e2e run typecheck && npx playwright test --config=e2e/playwright.config.ts league-scoring.spec.ts --trace=on --reporter=list,json'

# Run these even when Playwright exits 1. Keep the runner and volume until reviewed.
mkdir -p /tmp/"$RUN"
podman cp "$RUN":/work/results.json /tmp/"$RUN"/results.json
podman cp "$RUN":/work/e2e/test-results /tmp/"$RUN"/test-results
podman logs "$RUN" > /tmp/"$RUN"/runner.log 2>&1
```

Omit `league-scoring.spec.ts` to include the existing login, invite, and schedule
regressions. Avoid `./e2e/run.sh` while investigating failures: it removes volumes.

## Optional Rotisserie playoffs (revised acceptance criteria)

`rotisserie-playoffs.spec.ts` replaces the obsolete unconditional no-playoffs test.
It checks the main toggle, available condensed format, and saving/reloading an
eight-team elimination bracket with projected matchup counts 4/2/1. Three explicit
blocked scenarios cover disabled-season scheduling, condensed scoring/bonuses,
and actual scored elimination progression/champion declaration. Projection alone
does not satisfy actual progression. Fixtures set Rotisserie through the API;
these tests do not demonstrate that the scoring-format UI saves successfully.
Run with the documented evidence-preserving Compose command, substituting
`rotisserie-playoffs.spec.ts` for the spec filter.
