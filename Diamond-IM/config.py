# config.py
"""
Single source of truth for every tunable in the Diamond pipeline - mirrors
Sky-IM/Lotus-IM's config.py layout so the three projects stay easy to compare.

A few things here are still open items rather than confirmed facts, because
they can only be nailed down against a real, live Diamond match - flagged
inline where that's the case.
"""

import os
import re
from datetime import date

# ---------------------------------------------------------------- paths ----
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.path.join(BASE_DIR, "live_match.db")
LOCK_PATH = os.path.join(BASE_DIR, ".diamondim.lock")
# Overridable so the Hub can point a running match's CSV archive tree at a
# storage folder the user chose, instead of always writing under this project.
# Dated per day (e.g. "Match 20-08-26") rather than one static "Match date"
# folder - years of matches used to pile up inside a single container;
# now each day starts its own. Hyphens, not slashes: Windows reads "/" as
# a path separator, so a literal "20/08/26" would create three nested
# folders instead of one named folder.
ARCHIVE_ROOT = os.path.join(
    os.getenv("DIAMONDEXCH_ARCHIVE_ROOT", BASE_DIR), date.today().strftime("Match %d-%m-%y")
)
CURRENT_MATCH_FILE = os.path.join(BASE_DIR, "current_match.json")

CSV_BATSMAN = os.path.join(BASE_DIR, "live_batsman.csv")
CSV_SINGLE_OVER = os.path.join(BASE_DIR, "live_single_over.csv")
CSV_MID_OVER = os.path.join(BASE_DIR, "live_mid_over.csv")
CSV_BIG_OVER = os.path.join(BASE_DIR, "live_big_over.csv")

# ------------------------------------------------------------- ingestion ----
# From legacy_source/config.py (the recovered original app) - confirmed
# correct, that project ran against this URL.
SITE_URL = "https://diamondexch99.com/"

# A persistent Chromium profile - same reasoning as Sky-IM: keeps cookies,
# localStorage etc. across restarts so a logged-in session survives, and a
# headless run has nothing to type if it's already authenticated.
BROWSER_PROFILE_DIR = os.path.join(BASE_DIR, "browser_profile")

# Confirmed live (2026-08-14): headless gets blocked outright by Cloudflare's
# non-interactive bot challenge before the real site ever loads - not a
# parsing issue, the browser never gets past the challenge page at all.
# Headful so a real Chrome window opens: log in and clear the Cloudflare
# check by hand once, and the persistent profile in BROWSER_PROFILE_DIR
# should carry that clearance into future runs (headless or not) until the
# clearance cookie expires. Revisit if it turns out headful alone isn't
# enough to avoid the challenge either.
HEADLESS = False

# How often the page's rendered text is re-read. From legacy_source/config.py
# (SCRAPE_INTERVAL = 5) - the recovered original's own cadence.
SCRAPE_INTERVAL = 5.0

LOGIN_PAGE_TIMEOUT = 45_000       # ms to load the login page
LOGIN_INPUT_TIMEOUT = 20_000      # ms to wait for the username/password fields

# The recovered legacy code used timeout=0 (infinite wait) for the match page
# specifically, with a comment noting the site can take up to ~2 minutes to
# load. Kept generous here for the same reason, but BOUNDED - an infinite
# timeout combined with a swallowed exception upstream is what made a stuck
# navigation look like "nothing happens, no error, no login attempt" with
# zero way to tell what was actually going on.
MATCH_PAGE_TIMEOUT = 120_000      # ms to load the match page

_ENV_PATH = os.path.join(BASE_DIR, ".env")

_ENV_LINE = re.compile(
    r"""^\s*(?:export\s+|setx?\s+|\$env:)?
        ([A-Za-z_][A-Za-z0-9_]*)
        \s*[:=]\s*
        (.*)$""",
    re.VERBOSE,
)
_ENV_SETX = re.compile(r"""^\s*setx\s+([A-Za-z_][A-Za-z0-9_]*)\s+(.+)$""", re.VERBOSE)


def _load_env_file(path: str = _ENV_PATH) -> int:
    if not os.path.exists(path):
        return 0

    loaded = 0
    try:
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

LOGIN_USERNAME = os.getenv("DIAMONDEXCH_USERNAME", "")
LOGIN_PASSWORD = os.getenv("DIAMONDEXCH_PASSWORD", "")

# ---------------------------------------------------------------- ticker ----
TICK_HZ = 4.0
TICK_INTERVAL = 1.0 / TICK_HZ

SKIP_UNCHANGED_TICKS = True

# Diamond only gets a fresh reading every SCRAPE_INTERVAL seconds (unlike
# Sky/Lotus's continuous push feeds), so "stale" has to be measured against
# that cadence, not against Sky's sub-second one.
FEED_STALE_SECONDS = max(60.0, SCRAPE_INTERVAL * 6)
FEED_STALE_REPEAT_SECONDS = 300.0

# A structured "here's exactly what we're seeing right now" log block, on its
# own timer independent of SKIP_UNCHANGED_TICKS - the normal ticker log line
# only fires when something actually changed, which is silent by design but
# looks identical to "the scraper died" when you're trying to eyeball whether
# extraction is working at all. This fires regardless of change.
PREVIEW_INTERVAL_SECONDS = 3.0

# ------------------------------------------------------------- charts ----
RETURN_THRESHOLD_OVER = 100     # unused for over-type bars (Diamond has no
                                 # return/odds for them - see chart_builder.py)
                                 # kept only so the shared _SERIES table shape
                                 # matches Sky/Lotus's.
RETURN_THRESHOLD_BATSMAN = 110

OVER_AXIS_HALF_RANGE = 3
SESSION_BALL_HEIGHTS = (0.60, 0.50, 0.40, 0.35, 0.30, 0.25)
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
DASHBOARD_TITLE = "Diamond Live Session Analytics Board"

# ------------------------------------------------------------------ debug ----
LOG_LEVEL = os.getenv("DIAMONDEXCH_LOG_LEVEL", "INFO").upper()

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
