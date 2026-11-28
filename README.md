# Trading Journal

A Python CLI and local dashboard for journaling 0DTE options trades. It pulls fills from Robinhood into SQLite, checks each session against written risk rules, and flags repeat behavior (oversizing, chasing, giving back a green day) so the numbers say what went wrong instead of memory.

![Live view](v-live-dark.png)

## What it does

- **Sync**: pulls option fills from Robinhood (`j sync`) and groups them by broker order id, so a day's totals can be checked against the app (`j verify`).
- **Rules**: every session is checked against the risk card in [`docs/RISK_RULES.md`](docs/RISK_RULES.md) (per-trade cap, daily stop, sizing), encoded in `rules.py`.
- **Patterns**: `patterns.py` scans the history for behavioral leaks, such as a losing streak after a big win or blowing through the daily stop.
- **Dashboard**: `j dash` serves preflight, live, calendar and review pages. It binds to `127.0.0.1` only. `--lan` opens it to your phone behind a one-time passcode and QR code, and stopping the dashboard signs every device out.

## Commands

```
j preflight        run before trading: patterns + weekly status
j add -p 35        quick-add a trade (negative = loss)
j log              interactive entry, one trade at a time
j close            close the session: compliance check + pattern scan
j review           post-session breakdown
j stats / history  P&L and compliance over time
j sync / verify    pull fills from Robinhood / check a day by order id
j dash [--lan]     visual dashboard
```

`j` is a shell alias for `python -m journal`.

## Layout

```
cli.py, __main__.py   command entry points
db.py                 SQLite storage (journal.db, location set by JOURNAL_DB_DIR)
ingest.py, rh_auth.py Robinhood sync and login
rules.py              the risk card as code
patterns.py, quant.py behavioral pattern detection and stats
review.py             post-session review
dash/                 local web dashboard (stdlib http.server, no framework)
reports/              edge report and printable risk card builders
tests/                pytest suite
```

## Run it

```bash
python -m journal preflight
python -m pytest
```

Credentials, tokens, the database and the account registry are gitignored and never leave the machine.
