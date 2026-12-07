# Claude usage monitor

A self-hosted monitor of **Claude Code token usage and plan limits** across
many laptops and several Claude accounts. It shows how much of each account's
**weekly** and **5-hour** limit each laptop used - including laptops that
switch between accounts, and accounts shared with people who don't run the
monitor.

Zero dependencies: standard-library Python 3.8+ on the server and the laptops,
plain JavaScript in the browser. No pip, no Node at run time, no database
server (SQLite).

![Overview: each account's week, its laptops and their share](docs/images/overview.png)

<details>
<summary><b>More screenshots</b> (dark theme, an account, laptops, history)</summary>

**Overview, dark theme**

![Overview in the dark theme](docs/images/overview-dark.png)

**One account: its week by laptop, day by day, and its 5-hour windows**

![An account's page](docs/images/account.png)

**Laptops: status, accounts used this week, 5-hour windows, agent version**

![The laptops list](docs/images/laptops.png)

**History: past weeks cut at each account's own reset**

![History](docs/images/history.png)

</details>

*Screenshots from the demo database (`python tests/make_demo_db.py demo.db`): made-up accounts and laptops.*

## What it shows

- **Overview**: every Claude account in use, its weekly % (Claude's own
  reading when there is one, otherwise an estimate that grows with every
  message), when it resets, and each laptop's part of it.
- **Per-laptop share** of each account's weekly and 5-hour limit, as a % of
  the plan's limit, never more than the account itself.
- **5-hour windows**: the open window now, each account's windows of the last
  7 days, and each laptop's part of every window.
- **Not tracked**: the part of an account's % that no monitored laptop
  explains (Claude chat, Cowork, phones, computers without the agent), and
  when it happened.
- **History**: past weeks cut at each account's own reset, the last 30 days,
  by account or by person.
- **Weekly Fable limit**: while an account uses Fable (or Mythos, which Claude
  counts toward it) and Claude runs a Fable-only weekly limit, its % and each
  laptop's part, this week and the 4 weeks before. You can hide it in Setup.
- **Health**: laptops that stopped reporting, readings that don't fit, plans
  Claude didn't report, the desktop app's usage record not updating, and
  server checks (backups, disk, certificate) when the doctor runs.
- **My usage**: one laptop's view of its own week.

One admin signs in and sees everything. Edits in the app (typed readings,
renaming, removing laptops or accounts, setting a plan Claude doesn't report)
are switched on with `CUM_DASHBOARD_WRITES=1`.

## How it works

1. **Usage per laptop, per account.** The agent on each laptop reads Claude
   Code's transcripts (`~/.claude/projects/**/*.jsonl`): for every assistant
   message the model and its input, output, cache-read and cache-write
   tokens. Each message is credited to the Claude account signed in when it
   was sent (terminal Claude Code's account from `~/.claude.json`, the desktop
   app's from its own config and per-account session folders; switches are
   logged with their time). Usage is measured in API-equivalent dollars, so
   models count by what they cost; model versions are then weighted by what
   Claude's own readings show they cost against the limit.
2. **The account's real %.** The Claude desktop app keeps its own record of
   the signed-in account's weekly and 5-hour % (`plan-usage-history.json`);
   the agent sends new entries. Terminal Claude Code hands the same figures to
   its status line, which the agent records too. Claude Code's "You've hit
   your limit" notices are exact 100% readings with their reset time. Weekly
   resets are worked out from the drops in these readings: to the hour when a
   reading lands close to the reset, otherwise shown as a range.
3. **What a plan allows (the budget).** Anthropic doesn't publish it, so the
   server learns it: between two readings an account's % rises by dP while the
   monitored laptops used dU. Unmonitored use only makes dP larger, so dU / dP
   is never above the true budget, and an account used only by monitored
   laptops gives it exactly. Plans share one Pro budget scaled per plan (Pro 1,
   Max 5, Ultra 6.5 - measured), learned from each account's steps added up
   (the highest; the second highest once four or more accounts qualify, so one
   odd account can't set it). Each account keeps its own floor, so its laptops
   are never shown above the account's own reading.
4. **Each laptop's %** = its usage on the account this window / the
   account's budget. Everything the account's own % shows beyond that is
   "not tracked". A reached limit is 100%; use beyond it is shown apart.

`tests/soak.py` and `tests/soak_usecases.py` simulate 30 random weeks of
shared accounts, switching laptops and unmonitored use and check the learned
figures stay within tolerance.

## Requirements

- Server: Python 3.8+ (any OS; Linux with systemd and Caddy is described in
  [DEPLOYMENT.md](DEPLOYMENT.md)). Put it behind HTTPS before laptops outside
  your machine report to it.
- Laptops: Python 3.8+ and Claude Code (terminal, VS Code or the desktop app).
  Windows, macOS and Linux.
- Tests: additionally Node.js (page checks) and `openssl` (update flow).

## Quick start

### 1. Run the server

```sh
# a long random ingest token, shared with your laptops' agents
export CUM_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
# the first admin sign-in, with a random password printed once - keep it; ignored once an admin exists
ADMIN_PW="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"; echo "admin password: $ADMIN_PW"
export CUM_ADMIN_BOOTSTRAP="admin:$ADMIN_PW"
export CUM_DB="$PWD/usage.db"          # where the SQLite database lives
export CUM_DASHBOARD_WRITES=1          # allow edits in the app
export CUM_COOKIE_SECURE=0             # only for a plain-http try-out on localhost
python3 server/app.py --host 127.0.0.1 --port 8787
```

Open http://127.0.0.1:8787 and sign in as `admin`. (On Windows PowerShell set
the variables with `$env:CUM_TOKEN = "..."`.) To set or change the password
later: `python3 server/auth.py set-password admin`.

| Variable | Purpose |
| --- | --- |
| `CUM_TOKEN` | The agents' shared ingest token (`X-Api-Key`). Without it reports are refused (`CUM_OPEN_INGEST=1` allows them for a local try-out). |
| `CUM_DB` | The SQLite database file (default: `usage.db` in the project folder). |
| `CUM_HOST` / `CUM_PORT` | Listen address (default `0.0.0.0:8787`; use `127.0.0.1` behind a proxy). |
| `CUM_ADMIN_BOOTSTRAP` | `user:password` creates the admin sign-in when none exists. |
| `CUM_DASHBOARD_WRITES` | `1` enables edits in the app (`POST /api/v3/*`). |
| `CUM_AUTH` | `on` (default): the app's own sign-in guards everything except the agents' endpoints. `off` only for tests. |
| `CUM_COOKIE_SECURE` | `1` (default): the session cookie is HTTPS-only. `0` for plain http on localhost. |
| `CUM_RELEASE_DIR` | Where published agent versions are served from (default: `agent-release/` next to the database). |
| `CUM_USER_PAGES` | `on` turns on private per-laptop pages (`/me/<link>`); off by default. |

### 2. Install the agent on a laptop

1. Copy `config.example.json` to `dist/claude-usage-agent/config.json` and set
   `server` (your monitor's address) and `token` (the same `CUM_TOKEN`).
   This file holds the token: never commit or publish it (`.gitignore`
   already excludes it).
2. Build the agent package: `python release.py --build-only` makes
   `dist/claude-usage-agent.zip`.
3. On the laptop, unzip it somewhere permanent and run the installer with the
   name to show in the app:
   - Windows (PowerShell): `powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -Label "Their Name"`
   - macOS / Linux: `sh install-mac-linux.sh "Their Name"`

The installer uploads the laptop's Claude Code history once, then a scheduled
task (Windows) or cron line (macOS / Linux) runs the agent every minute. The
laptop appears in the app within a minute. `dist/claude-usage-agent/README.txt`
explains updating and removing it.

### 3. Publish agent updates

```sh
python release.py --bump patch --notes "What changed" --to-dir /path/to/the/server/agent-release
```

builds, signs and publishes a new version into the server's release folder
(`CUM_RELEASE_DIR`); agents check every 15 minutes and install a newer signed
version by themselves (tested, and rolled back if it doesn't start).

## Release signing (generate your own key)

Agents install an update only if it is signed with **your** release key. This
repository ships **no key**: `agent/signing.py` has `N = None`, so agents
refuse every update until you configure one. Once:

```sh
mkdir -p ~/.claude-usage-monitor
openssl genrsa -out ~/.claude-usage-monitor/release-key.pem 3072
python release.py --show-public-key        # prints the  N = int(...)  lines
```

Paste the printed lines into `agent/signing.py` (replacing `N = None`), build
the package (`python release.py --build-only`) and install that package on
your laptops; from then on `release.py` signs every release with the private
key (`CUM_RELEASE_KEY` points elsewhere if you keep it in another place).
Keep the private key off the server and back it up: without it no laptop
accepts another update.

## Running the tests

```sh
python tests/qa_all.py
```

runs everything start to finish: compile checks, the unit / API / scenario
tests (`python -m unittest discover -s tests -p "test_*.py"`), both soaks
(`python tests/soak.py 30`, `python tests/soak_usecases.py 30`), the page
checks (`python tests/qa_pages.py`, needs Node.js), the agent update flow
(`python tests/qa_update_flow.py`, needs openssl and a built agent package -
step 2 of the quick start) and end-to-end scenarios with real agents on fake
laptops (`python tests/qa_e2e.py`). Every test runs a throwaway server on a
free local port with a scratch database, and fake laptops in fake home
folders; nothing touches a real server or your own `~/.claude`.

## Privacy

- **No Claude sign-in is ever read.** The agent never touches
  `~/.claude/.credentials.json`, the Keychain or the desktop app's encrypted
  store, and never calls Anthropic. The account's % comes only from what the
  Claude desktop app and Claude Code already record on the laptop.
- **What leaves a laptop**, to your own server only: for each Claude Code
  message its id, session id, time, model, token counts, API-equivalent cost,
  the account it was credited to and how that was known, which Claude program
  sent it (terminal, desktop app, VS Code) and the project's folder name and
  working directory path; the account's id, email and plan name as Claude Code
  records them; the desktop app's weekly / 5-hour % entries; the text of
  Claude Code's "limit reached" notices; the laptop's name, OS and the agent's
  version and health.
- **What never leaves it**: prompts, replies, code, file contents, Claude's
  sign-in, anything outside Claude's own folders.
- `config.json` holds the ingest token in plain text: treat it as a
  credential. The database holds account emails and project paths, never
  message content. Every field a laptop sends is validated on the server; the
  app sends a strict Content-Security-Policy.

## The code

```
server/app.py             HTTP: ingest, the app's API (/api/v3/*), sign-in, agent releases, pages
server/engine.py          the calculation: plan budgets, plans, each laptop's %, limit reached (pure)
server/store.py           loads the database, runs the engine, shapes the app's state (cached 20 s)
server/planusage.py       places the desktop app's % readings in their weekly / 5-hour windows; reset ranges
server/history.py         History: past weeks cut at each account's reset, 30 days, 5-hour windows
server/weights.py         how much each model version counts toward Claude's limits, learned from readings
server/planchange.py      a plan change seen in Claude's readings
server/untracked.py       when and how much of each account no monitored laptop explains
server/notices.py         Claude Code's "limit reached" notices -> exact 100% readings with their resets
server/fable.py           the weekly Fable limit
server/doctor.py          the Health checks (every refresh) and the server checks (systemd timer)
server/auth.py            sign-in: password hashes, sessions, lockout; set-password command
server/orgs.py            the signed-in admin and their one setting (show / hide the Fable limit)
server/ingest.py          validates every field a laptop sends
server/db.py              SQLite schema and migrations
server/pricing.py         token prices (API-equivalent $, the unit of usage)
server/app/               the app (index.html, app.css, app.js, sign-in, the private page me.*)
agent/shipper.py          per laptop: reads Claude Code's transcripts, sends usage, account, readings, health
agent/statusline.py       Claude Code status line + Stop hook: account switches, the agent's self-rescue
agent/planusage.py        the Claude desktop app's own record of the account's weekly and 5-hour %
agent/updater.py          installs new agent versions by itself (signed only)
agent/signing.py          checks an update's signature (your release key's public half)
agent/health.py, schedule.py, tls.py, mylink.py, snapshot.py, setup_statusline.py, version.py
release.py                builds, signs and publishes a new agent version
deploy/                   systemd units and a Caddy example (placeholders)
dist/claude-usage-agent/  the installable agent package (install scripts, Update.cmd / update.sh)
tests/                    unit tests, soaks, page checks, update flow, end-to-end (qa_all.py runs them all)
```

## API (short)

| Endpoint | Who | Purpose |
|---|---|---|
| `POST /ingest/usage`, `/ingest/limits`, `/ingest/plan-usage` | agents (`X-Api-Key`) | usage events, status-line readings, the desktop app's % samples |
| `GET /ingest/agent/manifest`, `/ingest/agent/package` | agents | the latest signed agent version and its zip |
| `GET /login`, `POST /api/login`, `/api/logout` | open | sign-in |
| `GET /api/v3/state`, `/api/v3/history?tz=<minutes>` | signed in | everything the app shows; History |
| `POST /api/v3/readings`, `/readings/delete`, `/accounts/update`, `/accounts/remove`, `/accounts/purge`, `/laptops/update`, `/laptops/remove`, `/laptops/purge`, `/laptops/link`, `/settings/budget` | signed in, with `CUM_DASHBOARD_WRITES=1` | edits |
| `POST /api/v3/admin/password`, `/admin/sessions/end-others`, `/admin/prefs`, `/notices`; `GET /api/v3/admin/sessions` | signed in | your password, sessions, Fable setting, notification marks |
| `GET /api/health` | open: "ok"; signed in: row counts | |

## License

[MIT](LICENSE).
