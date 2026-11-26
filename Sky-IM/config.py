# config.py
"""
Single source of truth for every tunable in the pipeline.

Anything you might want to change between matches lives here, so you never
have to go hunting through the ingestion or chart code.
"""

import os
import re
from datetime import date

# ---------------------------------------------------------------- paths ----
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.path.join(BASE_DIR, "live_match.db")
LOCK_PATH = os.path.join(BASE_DIR, ".skyim.lock")
# Overridable so the Hub can point a running match's CSV archive tree at a
# storage folder the user chose, instead of always writing under this project.
# Dated per day (e.g. "Match 20-08-26") rather than one static "Match date"
# folder - years of matches used to pile up inside a single container;
# now each day starts its own. Hyphens, not slashes: Windows reads "/" as
# a path separator, so a literal "20/08/26" would create three nested
# folders instead of one named folder.
ARCHIVE_ROOT = os.path.join(
    os.getenv("SKYIM_ARCHIVE_ROOT", BASE_DIR), date.today().strftime("Match %d-%m-%y")
)
CURRENT_MATCH_FILE = os.path.join(BASE_DIR, "current_match.json")
STORAGE_STATE_FILE = os.path.join(BASE_DIR, "browser_session.json")

# CSV exports keep their original names so existing spreadsheets keep working.
CSV_BATSMAN = os.path.join(BASE_DIR, "live_batsman.csv")
CSV_SINGLE_OVER = os.path.join(BASE_DIR, "live_single_over.csv")
CSV_BIG_OVER = os.path.join(BASE_DIR, "live_big_over.csv")

# ------------------------------------------------------------- ingestion ----
LOGIN_URL = "https://www.skyexch.art/"
LOGIN_BUTTON_SELECTOR = "button.button-header-login"

# Login form, as read off the live page.
LOGIN_USERNAME_SELECTOR = "#username"
LOGIN_PASSWORD_SELECTOR = "#password"
LOGIN_CAPTCHA_SELECTOR = "#verifyCode"      # you type this; the image is a captcha
LOGIN_CAPTCHA_IMAGE_SELECTOR = "img.verify-code"

# A persistent Chromium profile, not a storage_state JSON file.
#
# storage_state only captures cookies and origin storage at one instant.
# A real profile directory keeps everything the browser knows - cookies,
# localStorage, IndexedDB, service workers - so a logged-in session survives
# restarts far more reliably. That is what makes headless runs possible: if the
# profile is still authenticated there is nothing to type, so no window needs
# to open at all.
BROWSER_PROFILE_DIR = os.path.join(BASE_DIR, "browser_profile")

# Run without a visible window when the saved profile is still logged in.
#
# OFF by default because headless costs the SCORE feed on this site. Measured
# on a live match: queryFancyBetMarkets kept arriving headless, but
# get_scorecard / match_timelinedelta never fired, so every row landed with
# overs_str="N/A" and the charts - which need a real over for their x-axis -
# had nothing to draw. The board looked broken while the scraper reported
# itself healthy.
#
# The scorecard widget is evidently gated on something a headless viewport
# does not satisfy. Set True to try it again if the site changes; watch that
# the score feed still arrives before trusting it.
HEADLESS_WHEN_LOGGED_IN = False

_ENV_PATH = os.path.join(BASE_DIR, ".env")

# Tolerates the shapes people actually paste into a .env - including the shell
# commands they were told to run, which is exactly what lands here in practice:
#     SKYIM_USERNAME=value
#     SKYIM_USERNAME: value
#     export SKYIM_USERNAME=value
#     set SKYIM_USERNAME=value
#     setx SKYIM_USERNAME "value"          <- no separator at all
#     $env:SKYIM_USERNAME = "value"
_ENV_LINE = re.compile(
    r"""^\s*(?:export\s+|setx?\s+|\$env:)?   # optional shell prefix
        ([A-Za-z_][A-Za-z0-9_]*)             # key
        \s*[:=]\s*                           # = or :
        (.*)$""",
    re.VERBOSE,
)

# `setx KEY "value"` separates with a space rather than "=" or ":".
_ENV_SETX = re.compile(r"""^\s*setx\s+([A-Za-z_][A-Za-z0-9_]*)\s+(.+)$""", re.VERBOSE)


def _load_env_file(path: str = _ENV_PATH) -> int:
    """
    Reads credentials from .env into the environment.

    Never overwrites a variable already set, so a real environment variable
    always wins. Returns how many keys were loaded, which lets the caller say
    something when a .env is present but unreadable - failing silently there is
    exactly how a login ends up looking "not automated".
    """
    if not os.path.exists(path):
        return 0

    loaded = 0
    try:
        # utf-8-sig: Notepad writes a BOM, which would otherwise become part of
        # the first key name and make it unmatchable.
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            for line in handle:
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                stripped = line.rstrip("\n")
                match = _ENV_SETX.match(stripped) or _ENV_LINE.match(stripped)
                if not match:
                    continue
                key, value = match.group(1), match.group(2).strip().strip("\"'")
                if value:
                    os.environ.setdefault(key, value)
                    loaded += 1
    except OSError:
        return 0
    return loaded


ENV_PATH = _ENV_PATH
ENV_KEYS_LOADED = _load_env_file()

# Leave unset to type both by hand. The captcha is deliberately NOT automated:
# it exists to require a person at login.
LOGIN_USERNAME = os.getenv("SKYIM_USERNAME", "")
LOGIN_PASSWORD = os.getenv("SKYIM_PASSWORD", "")
LOGIN_TIMEOUT_SECONDS = 300

# Loading the site to check whether the saved profile is still authenticated.
# Generous on purpose: a slow load must not be mistaken for a live session.
LOGIN_PAGE_TIMEOUT = 45_000        # ms to load the page at all
LOGIN_CHECK_TIMEOUT = 15_000       # ms to wait for the header to render

# URL fragments that identify the two feeds we care about.
FANCY_URL_MARKER = "queryFancyBetMarkets"
SCORE_URL_MARKERS = ("get_scorecard", "match_timelinedelta")
MATCH_ODDS_URL_MARKER = "queryFullMarkets"

# Both score feeds run continuously and disagree by a full over on a live
# match. get_scorecard wins because it reports `overs` straight from the
# scorecard; match_timelinedelta derives it from over/ball counters and is
# where the off-by-one comes from. Swap this if the site's behaviour changes.
PRIMARY_SCORE_SOURCE = "get_scorecard"

# Seconds of silence from the primary feed before the secondary is trusted.
PRIMARY_SCORE_TIMEOUT = 20.0

# ---------------------------------------------------------------- ticker ----
# The site pushes updates faster than they carry information. The ticker
# collapses every burst into exactly one write at this cadence, which is what
# removes the duplicate rows the old double-callback design produced.
TICK_HZ = 4.0
TICK_INTERVAL = 1.0 / TICK_HZ

# Skip writing a tick when nothing that matters actually changed. Set False to
# record a continuous heartbeat regardless of change.
SKIP_UNCHANGED_TICKS = True

# A live match should never go this long without a feed update. Without this
# the page can go stale and the scraper keeps running silently - one session
# sat for 42 minutes with no market data and said nothing.
FEED_STALE_SECONDS = 90.0

# How often to repeat the warning while the feed stays silent.
FEED_STALE_REPEAT_SECONDS = 300.0

# A structured "here's exactly what we're seeing right now" log block, on its
# own timer independent of SKIP_UNCHANGED_TICKS - the normal ticker log line
# only fires when something actually changed, which goes silent for as long
# as nothing does and looks identical to "the scraper died". This fires
# regardless of change.
PREVIEW_INTERVAL_SECONDS = 3.0

# ------------------------------------------------------------- selection ----
# Overs the book prices as "big over" aggregates. Tuned for T20: the powerplay
# and the 10/15/20 milestones. 50 is kept as the tail fallback - once the 20th
# over has gone, any further over sessions the book opens are tracked by the
# single-over panel and only "50 Over" remains as a big over.
BIG_OVERS_SET = frozenset({6, 10, 15, 20, 50})

# An over session is line - score for the over still being bowled, so it is
# always positive. A non-positive result means the market has settled or its
# line has not caught up, and the value is suppressed rather than charted.
MIN_VALID_OVER_SESSION = 1

# marketType values observed on the live queryFancyBetMarkets feed.
MARKET_TYPE_OVER_LINE = 1     # "29 Over PAK"          -> single / big over lines
MARKET_TYPE_PLAYER_WKT = 2    # "S Masood Runs", wickets, partnerships, boundaries
MARKET_TYPE_RUNS_ONLY = 3     # "13th Over Runs Only PAK" -> deliberately ignored

# A priced market is a live market - status is NOT used to gate tradeability.
#
# The feed publishes real prices under statuses 1, 2, 6, 10 and 18, and the
# batsman markets in particular sit at status 2 while the site shows them open
# and trading. Gating on status threw their odds away on every single row of a
# live match (0 of 39, while the Back-side over odds came through 26 of 39).
# The reference implementation gates on price alone, and so does this now.
#
# Left configurable in case the book ever publishes a status that genuinely
# means suspended; empty is the correct default.
SUSPENDED_MARKET_STATUSES = frozenset()

# Which side of the book each series is priced from. The feed carries both:
# runsYes/oddsYes is the Back (Yes) side, runsNo/oddsNo is the Lay (No) side.
#
# Over sessions are read on Back/Yes, batsman sessions on Lay/No - the same
# split the reference implementation uses. The capture confirms it: "5 Over"
# is 23 @ 250 on Yes (which is what the recorded CSV holds) while
# "S Masood Runs" is 41 @ 110 on No versus 41 @ 90 on Yes, and 110 is exactly
# RETURN_THRESHOLD_BATSMAN below. Reading batsmen off the wrong side put every
# return under the threshold, so no bar could ever flag.
SIDE_BACK = "yes"
SIDE_LAY = "no"

OVER_PRICE_SIDE = SIDE_BACK
BATSMAN_PRICE_SIDE = SIDE_LAY

# Market names containing any of these are never charted.
EXCLUDE_KEYWORDS = (
    "run bhav", "boundaries", "boundary", "boundry", "fours", "four", "sixes", "six", "4s", "6s",
    "wkt", "wicket", "dismissal", "batter out", "pship", "partnership", "caught out",
    "odd/even", "total odd", "total even", "1st innings", "2nd innings",
    "delivery", "1x2", "runs only",
    # Match-level novelty markets. The live feed tags these marketType 2, the
    # same as real batsman markets, so the name is the only thing separating
    # "Top Scoring Batsman Runs Adv" from "S Masood Runs".
    " adv", "advance", "total match", "total players", "top scoring", "highest",
)

# Batsman-specific exclusions to ignore partial sub-markets (boundaries, sub-overs, ball limits)
BATSMAN_EXCLUDE_KEYWORDS = (
    "boundry", "boundary", "boundaries", "four", "fours", "six", "sixes", "4s", "6s",
    "ball", "balls", "over", "overs", "adv", "advance", "first", "1st", "2nd",
    "top", "total", "wkt", "wicket", "pship", "partnership", "run bhav", "runs only",
    "odd", "even", "1x2", "dismissal", "highest", "delivery", "caught", "bhav"
)

# The live feed carries placeholder rows with junk names ('<drjy', 'n.', 'k').
# A real market name always has at least this many alphanumeric characters.
MIN_MARKET_NAME_ALNUM = 3

# How recently a player market must have been updated to count as live.
#
# This is the signal that says who is actually at the crease. queryFancyBetMarkets
# is a DELTA feed merged into a permanent cache, so markets for batters who are
# out - or who have not batted yet - never disappear on their own. Their
# updateDate simply stops moving, and the separation is unmistakable: on a real
# payload the two batters in were 0.8s and 7.4s old while everyone else sat at
# 4884s.
#
# Price is NOT a substitute: "I-ul-Haq Runs" was 4884s stale and still carried
# odds of 90, so a priced-market test calls a settled market live.
#
# Ages are measured against the newest updateDate in the payload, not the local
# clock, because these are the book's own server timestamps.
MARKET_STALE_SECONDS = 100.0

# ---------------------------------------------------------------- charts ----
RETURN_THRESHOLD_OVER = 100     # bar turns magenta above this return
RETURN_THRESHOLD_BATSMAN = 110

# Over and big-over charts centre their left axis on the value the session
# OPENED at, showing this many runs either side of it. A session that opens at
# 9 gives an axis of 6..12, so a one-run move is immediately readable instead
# of being a flat line near the bottom of a 0-40 scale.
#
# The window widens automatically if the session travels further than this, so
# a point is never clipped - the opening value simply stays at the midpoint.
OVER_AXIS_HALF_RANGE = 3

# Where the session sits within its window on each ball of the over, as a
# fraction of the panel height - ball .0 first, ball .5 last.
#
# The height is scheduled by BALL NUMBER, not by the session value. As the over
# runs, the newest reading marches down these rungs, so how far through the over
# you are is readable from vertical position alone: a point at 60% means the
# over just opened, a point at 25% means it is the last ball - whether the
# session is 7 or 57.
#
# The consequence worth knowing: a dot ball leaves the session unchanged and
# still steps down a rung, because the axis slides underneath it. That is
# deliberate - it is what makes the over's progress legible.
#
# The axis is re-derived every ball to put the newest reading on its rung, and
# the span stretches as far as needed to keep every earlier ball on screen, so
# nothing is ever clipped in the process.
#
# Batsman charts do NOT use this. A batsman's session climbs across the whole
# innings with no six-ball cycle to pace against, so it keeps a window sized to
# its own data - see OVER_AXIS_HALF_RANGE.
SESSION_BALL_HEIGHTS = (0.60, 0.50, 0.40, 0.35, 0.30, 0.25)

# Where the opening stake limit sits on the right axis, as a fraction of its
# height. At 0.43 the first bar starts a little under half, so a rise to 1.5x
# reads around 65% and a doubling around 86% - both still on the chart without
# the axis having to rescale. Raise it to sit higher at the cost of headroom.
LIMIT_OPEN_HEIGHT = 0.43

COLOR_DOT_DEFAULT = "#00FFFF"
COLOR_DOT_ALERT = "#FF3333"
COLOR_BAR_HIGH = "#99004C"
COLOR_BAR_NORMAL = "#00A86B"
COLOR_BG = "#050811"
COLOR_GRID = "#1E2638"
COLOR_TITLE = "#FFB000"

# ------------------------------------------------------------- dashboard ----
DASHBOARD_REFRESH_SECONDS = 1.0
DASHBOARD_TITLE = "Live Match Session Analytics Board"

# ------------------------------------------------------------------ debug ----
# The old code dumped the full ~106 KB market cache to disk on every single
# tick, inside the event loop. It is off by default now; when enabled it is
# throttled and written from a worker thread.
DEBUG_DUMP_FANCY = os.getenv("SKYIM_DEBUG_FANCY", "0") == "1"
DEBUG_DUMP_PATH = os.path.join(BASE_DIR, "debug_latest_fancy.json")
DEBUG_DUMP_MIN_INTERVAL = 10.0  # seconds between dumps when enabled

LOG_LEVEL = os.getenv("SKYIM_LOG_LEVEL", "INFO").upper()

# Libraries that log a wall of noise at INFO. kaleido/choreographer narrate
# every browser tab they open to render a PNG, which would bury the match feed.
QUIET_LOGGERS = ("kaleido", "choreographer", "logistro", "asyncio", "urllib3")


def configure_logging(stream=None) -> None:
    import logging
    import sys

    logging.basicConfig(
        level=getattr(logging, LOG_LEVEL, logging.INFO),
        format="%(asctime)s  %(levelname)-7s %(name)-16s %(message)s",
        datefmt="%H:%M:%S",
        stream=stream or sys.stdout,
    )
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
