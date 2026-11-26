# Sky-IM

Live cricket session-market scraper and analytics board.

## Setup

Playwright is **not currently installed** in `C:\Python314`, so `main.py` cannot
run until you do this once:

```
python -m pip install -r requirements.txt
python -m playwright install chromium
```

## Running

One terminal, one command:

```
python run.py                       # scraper + board, opens your browser
python run.py <match-url>           # skip the "paste link" prompt
python run.py --replay              # simulated innings + board (no browser, no match)
python run.py --replay --overs 20 --speed 3
```

`run.py` starts Streamlit as a managed subprocess, waits until it is actually
serving, opens a tab at it, and shuts it down again when the scraper stops.
Ctrl-C stops both. Streamlit is a web server so it needs its own process, but
you never have to manage it yourself.

Useful flags: `--no-board` (data source only), `--no-open` (start the board but
do not open a tab), `--port N` (defaults to 8501, and steps up if it is taken).
Board output goes to `board.log`.

The two components can still be run separately if you prefer:

```
python main.py                         # or: python replay.py --overs 12
python -m streamlit run dashboard.py
```

Order does not matter - the board polls for the database and starts itself once
the scraper begins writing.

Tests (standard library only, no pytest needed):

```
python -m unittest discover -s tests -t .
```

## Architecture

```
  Chromium ── page.on("response") ──┐
                                    │  queryFancyBetMarkets  (delta feed)
                                    │  get_scorecard / match_timelinedelta
                                    ▼
                             MatchState            state.py
                   market cache · score · session hold · batsman slots
                                    │  (callbacks only mutate; no I/O)
                                    ▼
                          Ticker  @ 4 Hz            ticker.py
              one derived row per tick, duplicates suppressed
                                    │
                ┌───────────────────┼────────────────────┐
                ▼                   ▼                    ▼
        SQLite (WAL)          live_*.csv            Archiver
          store.py            csv_writer.py         archiver.py
       live bus, indexed    Excel / archive     PNG+CSV on a worker thread
                │
                ▼
         dashboard.py  ── 4 × st.fragment(run_every), each querying only its own rows
```

**Why the ticker exists.** Both feeds used to drive their own full write path, so
a fancy update and a score update describing the same state wrote two identical
rows. Callbacks now only bump a revision counter; the ticker is the single
writer, at a bounded cadence, and skips ticks where nothing chart-relevant
changed.

**Why SQLite.** CSV was simultaneously the live bus and the archive, so the
dashboard could read a half-written row and had to re-parse a growing file every
refresh. SQLite in WAL mode gives concurrent reads with no torn rows and indexed
per-over / per-batsman queries. The CSV exports are unchanged in format and are
still written for Excel.

**Why batsman slots are stable.** The strike rotates on every odd run. Pairing
charts to striker/non-striker directly would swap the two charts constantly, so
a batter holds their slot until they leave the crease. The scorecard's
striker/non-striker pair is still the authority on *who is at the crease* —
the fancy cache also holds markets for batters who are already out.

## Configuration

Everything tunable lives in `config.py`: tick cadence, the big-over set,
excluded market keywords, chart colours and thresholds, dashboard refresh.

Environment overrides:

| Variable | Effect |
|---|---|
| `SKYIM_LOG_LEVEL` | `DEBUG` / `INFO` / `WARNING` (default `INFO`) |
| `SKYIM_DEBUG_FANCY` | `1` re-enables the raw market dump (throttled, off-thread) |

## Feed notes

Things learned from the captured payload that the code depends on:

- `marketType` is the feed's own classification: `1` = over lines, `2` =
  player/wicket markets, `3` = the "Nth Over Runs Only" series. Far more
  reliable than substring-matching the display name.
- `marketType 2` also covers match novelty markets (`Total Match Extra Adv`,
  `Top Scoring Batsman Runs Adv`), so a standalone "Runs" token is still
  required to treat a market as a batsman market.
- Live markets are frequently tagged `status: 18`, not just `status: 1`.
  `status: 10` means priced but not currently tradeable — the line stays, the
  odds go blank.
- `oddsYes: 0` with `runsYes: 0` is a never-priced placeholder for a far-future
  over, not a real price of zero.
- The feed carries junk rows with names like `<drjy`, `n.`, `k`.
- The same player can appear under two spellings in one payload (`Imam` and
  `I-ul-Haq`), and the scorecard uses a third (`Imam ul Haq`).

## On `scrapling.spiders`

Not applicable here. Scrapling's `Spider` is an HTML crawler — fetch a URL,
parse the DOM with CSS selectors, follow links — and its headline feature is
adaptive selectors that survive HTML changes. This project never parses HTML;
it taps an authenticated live JSON API from inside a logged-in browser session,
so there are no selectors to be adaptive about and no pages to crawl. Adopting
it would mean losing `page.on("response")`, which is what the whole pipeline is
built on.

The genuine next step is a direct `httpx` poller reusing the cookies already
saved to `browser_session.json`, with the browser kept for login and as a
watchdog. `httpx[http2]` is already in `requirements.txt` for that.
