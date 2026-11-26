# main.py

import os
import csv
import json
import requests
import time
import pandas as pd

# Explicit, unambiguous "don't fall back to an interactive prompt" signal,
# set by the Hub when it spawns this headlessly. sys.stdin.isatty() looks
# like the natural check but is NOT reliable on this Windows setup: it
# reports True even when stdin is redirected to DEVNULL, so a prompt guarded
# only by isatty() still got reached with nothing attached to answer it -
# input() then correctly raised EOFError, but only after already failing
# instead of just using the sensible default.
NON_INTERACTIVE = os.getenv("HUB_NON_INTERACTIVE") == "1"
from datetime import datetime

from extractors.scoreboard import extract_scoreboard
from extractors.match_odds import extract_match_odds
from extractors.fancy_markets import process_fancy_markets
from utils import extract_event_id, save_to_match_csv, save_raw_json, sanitize_filename, write_chart_image
from chart_builder import build_dedicated_chart
from store import LiveStore
from auth_session import get_authenticated_session, post_via_browser, close_authenticated_session

# Prevents pandas from silently reading our own "N/A" sentinel string back
# as NaN (it's in pandas' default missing-value list). Left as NaN, it
# poisons downstream float()/max() calls in chart_builder.py during
# archival and breaks "N/A" string comparisons.
CSV_READ_OPTS = dict(keep_default_na=False, na_values=[""])

# Each category (single_over/big_over/batsman) has its own directed folder,
# nested inside a PER-MATCH folder under a dated "Match DD-MM-YY"/ root - e.g.
# "Match 20-08-26"/<match folder>/single_over_sessions/ - so two different
# matches never share a folder, one match's live CSV can't overwrite
# another's, and matches from different days land in their own dated
# container instead of piling up in one folder forever. The match folder
# name is chosen in run() (prompted at startup, defaulting to the match
# name), since it isn't known until then; ARCHIVE_DIRS/MATCH_ROOT_DIR and
# the LIVE_*_CSV paths are placeholders here
# and get filled in by setup_match_dirs() before anything reads/writes them.
# The live, continuously-growing CSV for a category lives directly inside
# that category's folder - not loose in the project root.
#
# Per-over archiving DOES happen live (archive_live_over_snapshot(), fired
# the instant an over rolls over). Per-batsman-dismissal archiving does NOT
# - archive_completed_batsman() only ever runs as a one-time startup safety
# net, if leftover data from a DIFFERENT match is found in live_batsman.csv
# (see the match-marker check in run()). Unlike Sky-IM/Diamond-IM, nothing
# here archives a batsman's chart when they actually get out.
ARCHIVE_DIRS = {}
MATCH_ROOT_DIR = None
LIVE_SINGLE_OVER_CSV = None
LIVE_MID_OVER_CSV = None
LIVE_BIG_OVER_CSV = None
LIVE_BATSMAN_CSV = None
CURRENT_MATCH_MARKER = "current_match.json"

# SQLite live bus for the dashboard, running ALONGSIDE the CSV files above -
# every CSV write above stays exactly as it was, unchanged. dashboard.py now
# reads from here instead of re-parsing the growing CSVs on every refresh.
# See store.py for why (WAL mode = no torn reads, indexed lookups).
STORE = None

def setup_match_dirs(match_folder_name, output_root=None):
    """
    Creates (if needed) and points ARCHIVE_DIRS / LIVE_*_CSV at this
    match's own dedicated folder tree, <output_root>/<match_folder_name>/.
    Must be called once, near the start of run(), before anything else in
    this module touches those paths.
    """
    global ARCHIVE_DIRS, MATCH_ROOT_DIR, LIVE_SINGLE_OVER_CSV, LIVE_MID_OVER_CSV, LIVE_BIG_OVER_CSV, LIVE_BATSMAN_CSV

    dated_folder = datetime.now().strftime("Match %d-%m-%y")
    root = os.path.join(output_root or os.path.dirname(os.path.abspath(__file__)), dated_folder)
    base = os.path.join(root, match_folder_name)
    MATCH_ROOT_DIR = base
    os.makedirs(MATCH_ROOT_DIR, exist_ok=True)
    ARCHIVE_DIRS = {}
    for category, folder in (("single_over", "single_over_sessions"),
                              ("mid_over", "mid_over_sessions"),
                              ("big_over", "big_over_sessions"),
                              ("batsman", "batsman_sessions")):
        category_dir = os.path.join(base, folder)
        ARCHIVE_DIRS[category] = {
            "root": category_dir,
            "graphs": os.path.join(category_dir, "graphs"),
        }
        os.makedirs(ARCHIVE_DIRS[category]["graphs"], exist_ok=True)

    LIVE_SINGLE_OVER_CSV = _category_csv_path("single_over")
    LIVE_MID_OVER_CSV = _category_csv_path("mid_over")
    LIVE_BIG_OVER_CSV = _category_csv_path("big_over")
    LIVE_BATSMAN_CSV = _category_csv_path("batsman")

POLL_INTERVAL = 3  # Refresh interval in seconds

# Persistent Memory & State Tracking
LAST_VALID_SCORE = {
    "batting_team": "N/A",
    "score": "N/A",
    "overs": "N/A",
    "current_runs": None,
    "current_wickets": None,
    "completed_overs": None
}

LAST_LOGGED_OVER_INT = None

# Which innings is currently live (1 or 2), and the row index in each live
# CSV where that innings' own data begins. Used instead of the scoreboard's
# batting-team field to tell the two innings' same-numbered overs apart -
# see _over_base_name() and archive_live_over_snapshot() for why.
CURRENT_INNINGS = 1
INNINGS_START_ROW = {"single_over": 0, "big_over": 0}

# The name currently held in each batsman slot, so a poll where the name
# CHANGES can be recognised as a dismissal (the previous name left the
# crease) and archived - Sky-IM/Diamond-IM get this from a stateful slot
# object; Lotus has no such object, so it's tracked here directly instead.
LAST_B1_NAME = "N/A"
LAST_B2_NAME = "N/A"

# CURRENT_INNINGS/LAST_LOGGED_OVER_INT/INNINGS_START_ROW above are the ONLY
# things standing between "which innings is this over/batsman really from"
# and every archived chart getting labelled Inning1 forever - but until now
# they lived purely in memory, reset to their hardcoded defaults on every
# process start regardless of whether this was a genuinely new match or the
# same one resuming after a restart (crash, a code update, the Hub
# restarting a card). A restart mid-match silently relabelled whatever real
# innings was in progress back to "Inning1", identical to the actual first
# innings' files, and orphaned whatever over was mid-flight (it never got
# the chance to roll over and archive). Persisted here the same way
# SESSION_DUMP is, and restored in run() when resuming the same match.
OVER_PROGRESS_FILE = "over_progress.json"


def save_over_progress():
    try:
        with open(OVER_PROGRESS_FILE, "w", encoding="utf-8") as f:
            json.dump({
                "current_innings": CURRENT_INNINGS,
                "last_logged_over_int": LAST_LOGGED_OVER_INT,
                "innings_start_row": INNINGS_START_ROW,
            }, f, indent=2)
    except Exception as e:
        print(f"⚠️ Error saving {OVER_PROGRESS_FILE}: {e}")


def load_over_progress():
    """Returns the saved dict, or None if there's nothing to resume from."""
    if not os.path.exists(OVER_PROGRESS_FILE):
        return None
    try:
        with open(OVER_PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

# Session Forward-Fill Dump (holds last known-good single/big over/batsman
# reading so a transient blank/SUSPENDED poll doesn't wipe the chart back to
# zero). Reset to empty each script start and each time the bowling over
# rolls over (single_over/big_over), so values never leak across overs or
# separate script runs. Batsman slots (batsman_1/batsman_2) are never
# force-cleared - resolve_batsman() only forward-fills when the held value's
# name matches the fresh row's name, which is enough to stop a new batsman
# from inheriting a previous one's stats.
SESSION_DUMP_FILE = "session_dump.json"
SESSION_DUMP = {"single_over": None, "mid_over": None, "big_over": None, "batsman_1": None, "batsman_2": None}

def save_session_dump():
    """Persists the current forward-fill state to disk for inspection/debugging."""
    try:
        with open(SESSION_DUMP_FILE, "w", encoding="utf-8") as f:
            json.dump(SESSION_DUMP, f, indent=2)
    except Exception as e:
        print(f"⚠️ Error saving {SESSION_DUMP_FILE}: {e}")

def is_blank_session(data, market_key, session_key, return_key):
    """True if this poll's session/return came back empty or SUSPENDED."""
    return (
        data.get(market_key) in [None, "N/A"] or
        data.get(session_key) in [None, "N/A", "SUSPENDED"] or
        data.get(return_key) in [None, "N/A", "SUSPENDED"]
    )

def resolve_session(fresh_data, dump_key, market_key, session_key, return_key, current_ball):
    """
    Forward-fills a blank/suspended session reading with the last known-good
    value, but ONLY while still on the same ball. Bridging a transient
    blank/SUSPENDED poll mid-ball keeps the chart from wiping back to zero;
    but the moment the ball advances, forward-fill must stop - a new ball
    with no genuine reading YET has to render blank on the chart, not
    silently repeat the previous ball's number as if it were this ball's
    own value.
    """
    if is_blank_session(fresh_data, market_key, session_key, return_key):
        held = SESSION_DUMP.get(dump_key)
        if held is not None and held.get("ball") == current_ball:
            return held["data"]
        return fresh_data
    SESSION_DUMP[dump_key] = {"data": fresh_data, "ball": current_ball}
    save_session_dump()
    return fresh_data

def _is_blank_field(value):
    return value in [None, "N/A", "SUSPENDED"]

def _assign_batsman_slots(batsmen):
    """
    Maps up to two currently-priced batsman markets onto the two chart
    slots by NAME - Lotus's extractor has no stable per-player id for these
    markets (unlike its over-type markets), only name/session/return.

    Without this, the caller used to just take batsmen_list[0]/[1] straight
    from the extractor's own alphabetically-sorted list every poll. That's
    fine while the same two names are at the crease, but the INSTANT one
    batsman changes (a wicket, a new batsman whose name happens to sort
    differently), the survivor can silently land in the OTHER slot purely
    because of where their name now falls alphabetically - a real swap,
    exactly what the two slots must never do. A slot is bound to whichever
    name it already holds instead: that name keeps the slot for as long as
    it's still present in the poll's batsmen list, never swapping with the
    other slot. Only when a slot's held name is genuinely absent from the
    whole list does that slot free up for a new name. Mirrors Sky-IM's and
    Diamond-IM's own _assign_slots.
    """
    by_name = {b["name"]: b for b in batsmen if b.get("name")}

    assigned = [None, None]
    for i, prev_name in enumerate((LAST_B1_NAME, LAST_B2_NAME)):
        if prev_name not in (None, "N/A") and prev_name in by_name:
            assigned[i] = by_name[prev_name]

    claimed = {a["name"] for a in assigned if a}
    free_entries = [b for name, b in by_name.items() if name not in claimed]
    for i in (0, 1):
        if assigned[i] is None and free_entries:
            assigned[i] = free_entries.pop(0)

    return assigned[0], assigned[1]


def resolve_batsman(fresh_entry, dump_key):
    """
    Forward-fills session and return INDEPENDENTLY - a genuinely fresh
    value in one field is never discarded just because the OTHER field
    came back blank/SUSPENDED this same poll (e.g. return arrives but
    session is briefly SUSPENDED: keep the fresh return, forward-fill only
    the session from the last known value). Only forward-fills from a held
    value that belongs to the SAME player, so a new batsman never inherits
    a previous one's stats.
    """
    held = SESSION_DUMP.get(dump_key)

    if fresh_entry is None:
        # A blank poll (extraction found nobody in this slot) must not be
        # read as "the batsman left" - forward-fill from whatever was last
        # held, same as a genuinely blank field within an otherwise-fresh
        # reading does below. The old check required fresh_entry to be
        # non-None even to consider the held value "the same player",
        # which meant a single transient extraction miss always returned
        # name="N/A" here - blanking the live chart for one tick, and (once
        # archive_batsman_dismissal() started watching for a name change)
        # would have read as a real dismissal on every such miss.
        return dict(held) if held is not None else {"name": "N/A", "session": "N/A", "return": "N/A"}

    held_same_player = held is not None and held.get("name") == fresh_entry.get("name")

    session = fresh_entry.get("session")
    if _is_blank_field(session) and held_same_player:
        session = held.get("session")

    ret = fresh_entry.get("return")
    if _is_blank_field(ret) and held_same_player:
        ret = held.get("return")

    resolved = {"name": fresh_entry.get("name"), "session": session, "return": ret}
    SESSION_DUMP[dump_key] = resolved
    save_session_dump()
    return resolved

_PREVIEW_BAR = "=" * 70


def log_preview(score_data, odds_data, single_over, mid_over, big_over, b1_resolved, b2_resolved, timestamp):
    """
    A full snapshot of what's currently understood - scoreboard, match odds,
    and every fancy market - printed every poll (this loop already runs at
    POLL_INTERVAL=3s, so no separate timer needed). Unlike "Live Streams
    Updated", which says a poll happened, this shows exactly what it saw -
    so a stuck or wrong value is visible immediately instead of only showing
    up later as a chart that looks off.
    """
    lines = [
        _PREVIEW_BAR,
        f"🔍 [Lotus PREVIEW] Timestamp: {timestamp}",
        _PREVIEW_BAR,
        "",
        "📌 1. SCOREBOARD (Segment 1):",
        f"   Batting Team : {score_data.get('batting_team', 'N/A')}",
        f"   Score        : {score_data.get('score', 'N/A')}",
        f"   Overs        : {score_data.get('overs', 'N/A')}",
        "",
        "📌 2. MATCH ODDS (Segment 2 - Back Prices):",
    ]
    if odds_data:
        for team, price in odds_data.items():
            lines.append(f"   {team:<20} : {price}")
    else:
        lines.append("   (none yet)")

    lines.append("")
    lines.append("📌 3. FANCY / SESSION MARKETS (Segment 3):")
    # A tight, single-line "label : value" pairing - the Advanced logs panel
    # uses a small dedicated codeFontSize (Hub's config.toml) so a line this
    # width still fits one narrow card column without wrapping.
    market_lines = []
    for market, name_key, sess_key, ret_key, max_key in (
        (single_over, "over_market_name", "over_session_runs", "over_return", "over_max_market"),
        (mid_over, "mid_market_name", "mid_session_runs", "mid_return", "mid_max_bet"),
        (big_over, "big_over_market_name", "big_over_session_runs", "big_over_return", "big_over_max_market"),
    ):
        name = market.get(name_key)
        if name and name != "N/A":
            market_lines.append(f"   {name:<20} : {market.get(sess_key, 'N/A')} / {market.get(max_key, 'N/A')} (max limit)")
    for entry in (b1_resolved, b2_resolved):
        # entry["name"] is the market's own raw name, e.g. "S Ranjan Runs" -
        # it already carries "Runs" (unlike Sky/Diamond, which strip it
        # before storing), so appending " Runs" again produced "Runs Runs".
        name = entry.get("name") if entry else None
        if name and name != "N/A":
            market_lines.append(f"   {name:<20} : {entry.get('session', 'N/A')} / {entry.get('return', 'N/A')}")

    lines.extend(market_lines or ["   (none yet)"])
    lines.append(_PREVIEW_BAR)

    print("\n".join(lines), flush=True)


SESSION_EXPIRY_WARNED = set()
_ORDER_SETTINGS_DIAG_LOGGED = False


def _warn_order_settings_status(status, body_text, exc=None):
    """
    Prints once per run - order/settings landing here (not a 200, not a
    401/403) previously returned the N/A default with zero visibility,
    identical in the log to a genuinely empty-but-successful response.
    body_text truncated since a real HTML error page can be large.
    """
    global _ORDER_SETTINGS_DIAG_LOGGED
    if _ORDER_SETTINGS_DIAG_LOGGED:
        return
    _ORDER_SETTINGS_DIAG_LOGGED = True
    if exc is not None:
        print(f"⚠️  order/settings raised {exc!r} - stake-limit fields will read N/A "
              "(this prints once per run).", flush=True)
    else:
        preview = (body_text or "")[:200]
        print(f"⚠️  order/settings returned status={status!r}, body={preview!r} "
              "- stake-limit fields will read N/A (this prints once per run).", flush=True)

def _warn_session_expired(source):
    """Prints the expiry warning once per SOURCE per run (not once per 3s
    poll tick), naming which call actually failed - odds/score are public
    and should never legitimately hit this, so if either does, that alone
    is a stronger signal than order/settings failing (which is expected to
    need a real login)."""
    if source not in SESSION_EXPIRY_WARNED:
        print(f"⚠️  Login session appears to have expired mid-run ({source}) - "
              "stake-limit fields may go stale. Attempting to recover automatically; "
              "restart the script if this message keeps repeating.", flush=True)
        SESSION_EXPIRY_WARNED.add(source)


_LAST_TOKEN_RECOVERY_ATTEMPT = 0.0
TOKEN_RECOVERY_COOLDOWN_SECONDS = 300  # don't reload more than once every 5 minutes


def _attempt_token_recovery(session):
    """
    order/settings rejecting a token that was JUST read fresh from
    localStorage (post_via_browser() never reuses a cached one) means the
    site's own token-refresh JS has stopped running - most likely because
    the live page has sat at the same URL with zero interaction or
    navigation since login, for as long as the match has been running, and
    whatever normally keeps the token current only fires on real page
    activity. Reloading re-runs the site's bootstrap JS, which is what
    acquires a fresh token on a normal login too - post_via_browser()
    reading the token fresh from localStorage on every call means nothing
    else needs to change once the page has a valid one again.

    Rate-limited so a genuinely dead session (a real logout, not just a
    stale token) doesn't reload every few seconds forever.
    """
    global _LAST_TOKEN_RECOVERY_ATTEMPT
    page = getattr(session, "_pw_page", None)
    if page is None:
        return
    now = time.time()
    if now - _LAST_TOKEN_RECOVERY_ATTEMPT < TOKEN_RECOVERY_COOLDOWN_SECONDS:
        return
    _LAST_TOKEN_RECOVERY_ATTEMPT = now
    try:
        page.reload(wait_until="domcontentloaded", timeout=15000)
        print("🔄 order/settings token looked stale - reloaded the live session page to refresh it.", flush=True)
    except Exception as e:
        print(f"⚠️ Token recovery reload failed: {e}", flush=True)

def fetch_snapshot_data(event_id, session):
    odds_api_url = f"https://b2b.max247.co/api/public/exchange/odds/sma-event/events/4/{event_id}"
    score_api_url = f"https://cache.max247.co/api/public/match-center/score/v3/4/{event_id}"

    odds_json = {}
    score_json = None

    try:
        odds_res = session.get(odds_api_url, timeout=5)
        if odds_res.status_code in (401, 403) or "login" in odds_res.url.lower():
            _warn_session_expired("odds")
        elif odds_res.status_code == 200:
            odds_json = odds_res.json()
    except Exception as e:
        print(f"❌ Error fetching odds: {e}", flush=True)

    try:
        score_res = session.get(score_api_url, timeout=5)
        if score_res.status_code == 200:
            score_json = score_res.json()
    except Exception:
        pass

    return odds_json, score_json

ORDER_SETTINGS_URL = "https://b2b.max247.co/api/exchange/order/settings"

# A market's stake limits don't change second-to-second, and this endpoint
# is the one that got flagged for looking automated when hit on every 3s
# poll tick for a whole match (thousands of identical calls/hour to a
# betting-sensitive endpoint). Refetch at most this often per market -
# both lighter load and a far more human-looking request pattern.
ORDER_SETTINGS_REFRESH_SECONDS = 30
_ORDER_SETTINGS_CACHE = {}  # (market_id, runner_id) -> {"data": {...}, "fetched_at": float}

def fetch_order_settings(session, market_id, runner_id):
    """
    Min/max bet-stake limits (min_bet, max_bet, max_market) are not part of
    the odds snapshot at all - the site's UI fetches them separately, per
    market+runner, only once you interact with that market's odds.

    Routed through post_via_browser() (native fetch from inside the live
    logged-in browser page), NOT a plain session.post() - the site's
    order/settings endpoint rejects a fully valid token+cookies when
    replayed through a bare Python HTTP client (server-side client
    fingerprinting on that one endpoint, confirmed by testing the identical
    request both ways). Cached per market+runner for
    ORDER_SETTINGS_REFRESH_SECONDS - see module comment above. Returns
    "N/A" defaults on any failure (no browser attached, unauthenticated
    session, suspended market, network error) so the poll loop never
    breaks; a cached success is kept and reused rather than overwritten by
    a single transient failure.
    """
    defaults = {"min_bet": "N/A", "max_bet": "N/A", "max_market": "N/A"}
    if market_id is None or runner_id is None:
        return defaults

    cache_key = (market_id, runner_id)
    cached = _ORDER_SETTINGS_CACHE.get(cache_key)
    now = time.time()
    if cached is not None and now - cached["fetched_at"] < ORDER_SETTINGS_REFRESH_SECONDS:
        return cached["data"]

    try:
        status, body_text = post_via_browser(
            session, ORDER_SETTINGS_URL, {"marketId": market_id, "runnerId": str(runner_id)}
        )

        # Fallback: if browser fetch fails, check if token can be refreshed or call via requests.Session
        if (status != 200 or not body_text) and getattr(session, "_pw_page", None):
            try:
                page = getattr(session, "_pw_page", None)
                fresh_token = _extract_token(page)
                if fresh_token:
                    session.headers["Authorization"] = fresh_token
                    res = session.post(
                        ORDER_SETTINGS_URL,
                        json={"marketId": market_id, "runnerId": str(runner_id)},
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": fresh_token,
                            "Origin": "https://lotusbook.cricket",
                            "Referer": "https://lotusbook.cricket/",
                        },
                        timeout=4,
                    )
                    if res.status_code == 200 and res.text:
                        status = 200
                        body_text = res.text
            except Exception:
                pass

        if status in (401, 403):
            _warn_session_expired("order/settings")
            _attempt_token_recovery(session)
            return cached["data"] if cached is not None else defaults
        if status != 200 or not body_text:
            _warn_order_settings_status(status, body_text)
            return cached["data"] if cached is not None else defaults
        result = json.loads(body_text).get("result") or {}
        data = {
            "min_bet": result.get("minBet", "N/A"),
            "max_bet": result.get("maxBet", "N/A"),
            "max_market": result.get("maxWinPerMarket", "N/A")
        }
        _ORDER_SETTINGS_CACHE[cache_key] = {"data": data, "fetched_at": now}
        return data
    except Exception as e:
        _warn_order_settings_status(None, None, exc=e)
        return cached["data"] if cached is not None else defaults

def reset_csv_file(filename, headers):
    """Flushes a dedicated CSV file clean and writes fresh headers on a new over."""
    try:
        with open(filename, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
    except Exception as e:
        print(f"⚠️ Error resetting {filename}: {e}")

def csv_header_matches(filename, expected_headers):
    """
    True if the file doesn't exist / is empty (nothing to mismatch), or its
    first line matches expected_headers exactly. False means a code update
    added/removed columns since this file's header was written - resuming
    the same match folder would otherwise append rows with a different
    column count than the header row promises, corrupting the file for any
    later pandas/Excel read.
    """
    if not os.path.exists(filename) or os.path.getsize(filename) == 0:
        return True
    try:
        with open(filename, "r", encoding="utf-8") as f:
            first_line = f.readline().strip()
        return first_line == ",".join(expected_headers)
    except Exception:
        return True

def append_to_dedicated_csv(filename, headers, row_dict):
    """Appends snapshot rows to dedicated stream files."""
    file_exists = os.path.exists(filename)
    try:
        with open(filename, mode="a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            if not file_exists:
                writer.writeheader()
            writer.writerow(row_dict)
    except Exception as e:
        print(f"⚠️ Dedicated stream write error ({filename}): {e}")

def _over_base_name(innings_no, over_int, timestamp):
    """
    Filename stem for an archived over snapshot: innings- and over-numbered,
    zero-padded, e.g. "Inning1_Over_06_2026-08-03 19_45_20".

    Both matter: a two-innings match legitimately has an "Over 6" in EACH
    innings (a T20 has overs 0-19 in innings 1, then 0-19 again in innings
    2 - 40 overs total, not 20), and the bare unpadded "Over_10" used to
    sort alphabetically BEFORE "Over_2" in a plain file listing, making a
    complete archive look jumbled/incomplete at a glance.

    An explicit innings counter - not the batting-team name - disambiguates
    the two innings' same-numbered overs. Team name looked like a reasonable
    disambiguator but depends on the scoreboard feed reporting the batting
    team correctly at exactly the innings-boundary tick - which is exactly
    the moment that field is least reliable, and it doesn't stop the two
    innings' same-numbered overs from sharing one market-name string either
    (see archive_live_over_snapshot). An innings counter this module
    maintains itself, from the over-count rollover, can't drift out of sync.
    """
    inning_label = f"Inning{innings_no}" if isinstance(innings_no, int) and innings_no >= 1 else "InningUnknown"
    over_label = f"{over_int:02d}" if isinstance(over_int, int) else sanitize_filename(str(over_int))
    return f"{inning_label}_Over_{over_label}_{sanitize_filename(timestamp)}"

def _category_csv_path(session_type: str) -> str:
    category_dir = ARCHIVE_DIRS[session_type]["root"]
    return os.path.join(category_dir, os.path.basename(category_dir) + ".csv")


def _leftover_csv_path(session_type: str, timestamp: str) -> str:
    """
    A stale file's contents get preserved under their OWN name before the
    live file at the same path is reset for the new match - now that the
    live file and the consolidated archive are the same path (no separate
    csv/ folder to hold a distinct copy), appending the leftover data back
    into the path that's about to be wiped would just lose it anyway.
    """
    category_dir = ARCHIVE_DIRS[session_type]["root"]
    stamp = sanitize_filename(timestamp)
    return os.path.join(category_dir, f"{os.path.basename(category_dir)}_leftover_{stamp}.csv")


def archive_completed_over(over_int, timestamp):
    """
    Only called at startup when a DIFFERENT match's leftover data is found
    in live_single_over.csv / live_big_over.csv (see the match-marker check
    in run()) - appends a copy of that CSV data plus a PNG snapshot into
    <single_over|big_over>_sessions/ before those files get reset for the
    new match. live_single_over.csv / live_big_over.csv are NOT reset
    per-over anymore - they're one continuous file for the whole match, and
    dashboard.py isolates the current over by filtering on market name.
    """
    for session_type, csv_file, market_col in (
        ("single_over", LIVE_SINGLE_OVER_CSV, "over_market_name"),
        ("mid_over", LIVE_MID_OVER_CSV, "mid_market_name"),
        ("big_over", LIVE_BIG_OVER_CSV, "big_over_market_name"),
    ):
        if not os.path.exists(csv_file) or os.path.getsize(csv_file) == 0:
            continue
        try:
            df = pd.read_csv(csv_file, **CSV_READ_OPTS)
            if df.empty:
                continue

            # Leftover data from a PREVIOUS run, flushed before this one
            # starts - there's no live innings count for it, just a
            # one-time safety net so nothing gets silently overwritten.
            base_name = _over_base_name(None, over_int, timestamp)
            graphs_dir = ARCHIVE_DIRS[session_type]["graphs"]
            csv_path = _leftover_csv_path(session_type, timestamp)

            df.to_csv(csv_path, index=False)

            fig, _ = build_dedicated_chart(df, session_type, {})
            write_chart_image(fig, os.path.join(graphs_dir, f"{base_name}.png"))

            print(f"📁 Archived completed over {over_int} -> {graphs_dir}/{base_name}.png (+{csv_path})")
        except Exception as e:
            print(f"⚠️ Error archiving {session_type} for over {over_int}: {e}")

def archive_completed_batsman(timestamp):
    """
    Only called at startup when a DIFFERENT match's leftover data is found
    in live_batsman.csv (see the match-marker check in run()) - appends
    that CSV data (once - both slots' raw source is the same live file)
    plus a PNG snapshot per player into batsman_sessions/ before the file
    gets reset for the new match. live_batsman.csv is NOT reset when the
    batting pair changes anymore - it's one continuous file for the whole
    match, and dashboard.py isolates each player's session by filtering on
    name.
    """
    csv_file = LIVE_BATSMAN_CSV
    if not os.path.exists(csv_file) or os.path.getsize(csv_file) == 0:
        return
    try:
        df = pd.read_csv(csv_file, **CSV_READ_OPTS)
        if df.empty:
            return
    except Exception as e:
        print(f"⚠️ Error reading {csv_file} for archiving: {e}")
        return

    stamp = sanitize_filename(timestamp)
    graphs_dir = ARCHIVE_DIRS["batsman"]["graphs"]
    leftover_csv_path = _leftover_csv_path("batsman", timestamp)
    df.to_csv(leftover_csv_path, index=False)

    for session_type, name_col in (("batsman_1", "batsman_1_name"), ("batsman_2", "batsman_2_name")):
        try:
            names = df[name_col].dropna() if name_col in df else None
            player_name = str(names.iloc[-1]) if names is not None and not names.empty else "Unknown"
            if player_name in ("N/A", "Unknown", ""):
                continue

            base_name = f"{sanitize_filename(player_name)}_{stamp}"

            fig, _ = build_dedicated_chart(df, session_type, {})
            write_chart_image(fig, os.path.join(graphs_dir, f"{base_name}.png"))

            print(f"📁 Archived batsman session ({player_name}) -> {graphs_dir}/{base_name}.png (+{leftover_csv_path})")
        except Exception as e:
            print(f"⚠️ Error archiving {session_type} batsman session: {e}")

def archive_live_over_snapshot(session_type, csv_file, market_col, over_int, innings_no, timestamp, innings_start_row=0):
    """
    Fired the instant a new over is detected (completed_overs rolls over),
    BEFORE this poll's fresh row is appended to csv_file - so csv_file on
    disk still ends with the just-COMPLETED over's own rows only. Filters
    those rows out by market name (same technique dashboard.py uses to
    isolate the current over from the one continuous live file) and saves
    a PNG into <session_type>_sessions/graphs/. csv_file IS this match's
    single_over_sessions.csv/big_over_sessions.csv - already has these rows
    (with an innings column) from the per-tick append in run(), so there's
    nothing left to write here beyond the chart.

    innings_no/innings_start_row identify the over BEING archived, not
    necessarily this tick's innings - the caller passes the innings as of
    the over that just completed (see the CURRENT_INNINGS/INNINGS_START_ROW
    globals in run()), since at an innings boundary this tick has already
    moved on to the new one.

    Rows are scoped to innings_start_row: onward BEFORE filtering by market
    name, not just filtered by market name across the whole continuous file.
    Both innings can legitimately produce the exact same market-name string
    for the same over number (e.g. both call over 6 "6 Over"), so a filter
    with no innings boundary would silently pull innings 1's rows into
    innings 2's "over 6" chart - which is what made the second innings'
    archived overs come out wrong (or fail outright on the mismatched data)
    while the first innings looked fine.
    """
    if not os.path.exists(csv_file) or os.path.getsize(csv_file) == 0:
        return
    try:
        df = pd.read_csv(csv_file, **CSV_READ_OPTS)
        if df.empty or market_col not in df:
            return

        innings_df = df.iloc[innings_start_row:]
        if innings_df.empty:
            return

        market_name = innings_df[market_col].iloc[-1]
        if market_name in (None, "N/A"):
            return

        subset = innings_df[innings_df[market_col] == market_name]
        if subset.empty:
            return

        base_name = _over_base_name(innings_no, over_int, timestamp)
        graphs_dir = ARCHIVE_DIRS[session_type]["graphs"]

        fig, _ = build_dedicated_chart(subset, session_type, {})
        write_chart_image(fig, os.path.join(graphs_dir, f"{base_name}.png"))

        print(f"📁 Archived completed over {over_int} (Inning {innings_no}) -> {graphs_dir}/{base_name}.png")
    except Exception as e:
        print(f"⚠️ Error archiving {session_type} for over {over_int}: {e}")

def archive_batsman_dismissal(player_name, slot, timestamp, innings_no):
    """
    Fired the instant a batsman's name disappears from their slot (a
    different name resolved there instead) - archives their full session as
    a PNG snapshot. The rows behind it are already sitting in
    batsman_sessions.csv (with an innings column) from the per-tick append
    in run(), so this only needs to filter them for the chart, not write
    them anywhere.

    Sky-IM/Diamond-IM fire this from a stateful slot object on an explicit
    dismissal event; Lotus has no such object, so the caller (run()'s poll
    loop) detects it by comparing this tick's resolved name against the
    last one held in that slot (LAST_B1_NAME/LAST_B2_NAME) - this is what
    was missing before, which is why batsman_sessions/ never got anything
    written to it during live play.
    """
    if not player_name or player_name in ("N/A", "Unknown", ""):
        return
    if not os.path.exists(LIVE_BATSMAN_CSV) or os.path.getsize(LIVE_BATSMAN_CSV) == 0:
        return
    try:
        df = pd.read_csv(LIVE_BATSMAN_CSV, **CSV_READ_OPTS)
        if df.empty:
            return
        name_col = f"batsman_{slot}_name"
        if name_col not in df:
            return
        subset = df[df[name_col] == player_name]
        if subset.empty:
            return

        session_type = f"batsman_{slot}"
        stamp = sanitize_filename(timestamp)
        base_name = f"{sanitize_filename(player_name)}_{stamp}"
        graphs_dir = ARCHIVE_DIRS["batsman"]["graphs"]

        fig, _ = build_dedicated_chart(subset, session_type, {})
        write_chart_image(fig, os.path.join(graphs_dir, f"{base_name}.png"))

        print(f"📁 Archived batsman session ({player_name}, slot {slot}, Inning {innings_no}) "
              f"-> {graphs_dir}/{base_name}.png")
    except Exception as e:
        print(f"⚠️ Error archiving batsman dismissal for {player_name}: {e}")

def run(url=None, folder_name=None, output_root=None):
    """
    url/folder_name/output_root let a caller (the Hub) drive this headlessly;
    left blank, this falls back to the original interactive prompts so
    `python main.py` by itself still works exactly as before.
    """
    global LAST_VALID_SCORE, LAST_LOGGED_OVER_INT, CURRENT_INNINGS, INNINGS_START_ROW, STORE
    global LAST_B1_NAME, LAST_B2_NAME

    print("==================================================")
    print("     🏏 LOTUSBOOK SCRAPER - CLEAN STREAM FLOW     ")
    print("==================================================")

    # Clear the "current match" marker immediately, before login or the link
    # prompt - dashboard.py treats a missing marker as "no active match" and
    # shows a blank waiting state instead of whatever match this file (and
    # the DB it points at) last referred to. run.py already does this before
    # the board even starts; this is the same safety net for main.py run
    # standalone (e.g. alongside `streamlit run dashboard.py` by hand).
    try:
        if os.path.exists(CURRENT_MATCH_MARKER):
            os.remove(CURRENT_MATCH_MARKER)
    except OSError:
        pass

    if url:
        user_link = url.strip()
    elif NON_INTERACTIVE:
        print("\n❌ No match link provided and running headlessly - nothing to prompt. Exiting.")
        return
    else:
        user_link = input("\nPaste Lotusbook Match Link or Event ID: ").strip()
    event_id = extract_event_id(user_link)

    if not event_id:
        print("\n❌ Invalid Link or Event ID entered. Exiting.")
        return

    session = get_authenticated_session(match_url=user_link)

    print(f"\n📡 Extracted Event ID: {event_id}")
    print("Fetching initial snapshot...\n")

    odds_json, score_json = fetch_snapshot_data(event_id, session)
    markets = odds_json.get("result", []) if isinstance(odds_json, dict) else (odds_json if isinstance(odds_json, list) else [])

    match_name = "cricket_match_log"
    if markets and isinstance(markets[0], dict):
        event_info = markets[0].get("event", {})
        if isinstance(event_info, dict):
            match_name = event_info.get("name", "cricket_match_log")

    print(f"🚀 Live Logger active for '{match_name}'!")

    # Ask for a folder name so this match's data lands in its own folder
    # under "Match date"/ - never shared with another match, so nothing
    # can overwrite it. Optional: blank just uses the match name.
    default_folder_name = sanitize_filename(match_name)
    if folder_name:
        match_folder_name = sanitize_filename(folder_name)
    elif NON_INTERACTIVE:
        # Headless caller (the Hub) left the folder name blank, meaning
        # "just use the default" - NOT "prompt for one". This is what
        # silently hung every Lotus start from the Hub: an empty field
        # reached this same input() with no terminal behind it, so the
        # process sat waiting forever with no error and no graph.
        match_folder_name = default_folder_name
    else:
        folder_input = input(f"Folder name for this match's saved data [default: '{default_folder_name}']: ").strip()
        match_folder_name = sanitize_filename(folder_input) if folder_input else default_folder_name
    setup_match_dirs(match_folder_name, output_root=output_root)
    STORE = LiveStore()

    # Reads MATCH_ROOT_DIR rather than reconstructing the path a second time
    # - a hardcoded second copy of this path is what drifted out of sync
    # with setup_match_dirs() and kept printing "charts_archive" here after
    # the actual folder had already been renamed to "Match date".
    print(f"📁 Saving this match's data under {MATCH_ROOT_DIR}/")
    print(f"Updating dedicated streams every {POLL_INTERVAL}s. Press Ctrl+C to stop.\n")

    # Dedicated CSV Schema Headers
    # "innings" appended (not woven into the middle) so a file written by
    # the previous version of this code still fails csv_header_matches()
    # cleanly rather than silently misaligning columns.
    batsman_headers = [
        "timestamp", "batting_score", "completed_overs",
        "batsman_1_name", "batsman_1_session", "batsman_1_return",
        "batsman_2_name", "batsman_2_session", "batsman_2_return", "innings"
    ]
    single_over_headers = [
        "timestamp", "current_score", "completed_overs",
        "over_market_name", "over_session_runs", "over_return",
        "over_min_bet", "over_max_bet", "over_max_market", "innings"
    ]
    mid_over_headers = [
        "timestamp", "current_score", "completed_overs",
        "mid_market_name", "mid_session_runs", "mid_return",
        "mid_min_bet", "mid_max_bet", "innings"
    ]
    big_over_headers = [
        "timestamp", "current_score", "completed_overs",
        "big_over_market_name", "big_over_session_runs", "big_over_return",
        "big_over_min_bet", "big_over_max_bet", "big_over_max_market", "innings"
    ]

    # live_single_over.csv / live_mid_over.csv / live_big_over.csv / live_batsman.csv are fixed,
    # well-known filenames WITHIN this match's own folder, so they're never
    # reset just because the script restarted. A marker file remembers
    # which folder is the "current" one: same folder name -> keep
    # appending (resume, e.g. after a crash); different folder (or no
    # marker) -> archive whatever leftover data is actually sitting in
    # this folder already, then start clean. dashboard.py reads this same
    # marker to know which folder to read from.
    previous_folder_name = None
    if os.path.exists(CURRENT_MATCH_MARKER):
        try:
            with open(CURRENT_MATCH_MARKER, "r", encoding="utf-8") as f:
                previous_folder_name = json.load(f).get("folder_name")
        except Exception:
            previous_folder_name = None

    new_match = previous_folder_name != match_folder_name

    # Resuming the same match (folder name unchanged) - restore where the
    # over/innings tracking actually left off instead of starting back at
    # Inning 1, over None. STORE isn't reset in this branch either (see the
    # `if new_match:` guard below), so the live CSVs/DB and this progress
    # marker agree with each other.
    if not new_match:
        progress = load_over_progress()
        if progress:
            CURRENT_INNINGS = progress.get("current_innings", 1)
            LAST_LOGGED_OVER_INT = progress.get("last_logged_over_int")
            INNINGS_START_ROW = progress.get(
                "innings_start_row", {"single_over": 0, "mid_over": 0, "big_over": 0}
            )
            print(
                f"🔄 Resuming '{match_folder_name}': Inning {CURRENT_INNINGS}, "
                f"last logged over {LAST_LOGGED_OVER_INT}"
            )

    # A code update that changes the CSV columns (e.g. adding bet-limit
    # fields) needs the same archive-then-reset treatment as a new match,
    # even when resuming the SAME folder - otherwise newly-appended rows
    # wouldn't match the old header line still sitting at the top of the file.
    schema_changed = (
        not csv_header_matches(LIVE_SINGLE_OVER_CSV, single_over_headers) or
        not csv_header_matches(LIVE_MID_OVER_CSV, mid_over_headers) or
        not csv_header_matches(LIVE_BIG_OVER_CSV, big_over_headers)
    )

    if new_match or schema_changed:
        stream_files = [LIVE_SINGLE_OVER_CSV, LIVE_MID_OVER_CSV, LIVE_BIG_OVER_CSV, LIVE_BATSMAN_CSV]
        if any(os.path.exists(f) and os.path.getsize(f) > 0 for f in stream_files):
            startup_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            reason = "NEW MATCH FOLDER" if new_match else "CSV SCHEMA UPGRADED"
            print(f"🔄 {reason} ('{match_folder_name}')! Archiving leftover data already sitting in it before starting fresh.")
            archive_completed_over("PrevMatch", startup_timestamp)
            archive_completed_batsman(startup_timestamp)
        reset_csv_file(LIVE_SINGLE_OVER_CSV, single_over_headers)
        reset_csv_file(LIVE_MID_OVER_CSV, mid_over_headers)
        reset_csv_file(LIVE_BIG_OVER_CSV, big_over_headers)
        reset_csv_file(LIVE_BATSMAN_CSV, batsman_headers)
        # SQLite self-migrates its columns (see store.py) and isn't corrupted
        # by a schema change the way a flat CSV header is, so it's only
        # cleared on an actual match switch, not a mid-match code upgrade.
        if new_match:
            STORE.reset()

    try:
        with open(CURRENT_MATCH_MARKER, "w", encoding="utf-8") as f:
            json.dump({
                "match_name": match_name,
                "folder_name": match_folder_name,
                "dirs": ARCHIVE_DIRS
            }, f, indent=2)
    except Exception as e:
        print(f"⚠️ Error saving {CURRENT_MATCH_MARKER}: {e}")

    while True:
        try:
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            odds_json, score_json = fetch_snapshot_data(event_id, session)

            markets = odds_json.get("result", []) if isinstance(odds_json, dict) else (odds_json if isinstance(odds_json, list) else [])

            if odds_json:
                save_raw_json(odds_json, "raw_odds.json")
            if score_json:
                save_raw_json(score_json, "raw_score.json")

            # Score persistence
            fresh_score = extract_scoreboard(score_json)
            if fresh_score["score"] != "N/A":
                LAST_VALID_SCORE = fresh_score

            score_data = LAST_VALID_SCORE
            odds_data = extract_match_odds(markets)
            single_over, mid_over, big_over, batsmen_list = process_fancy_markets(
                markets,
                current_runs=score_data["current_runs"],
                completed_overs=score_data["completed_overs"]
            )

            # Forward-fill blank/SUSPENDED single & big over readings with the
            # last known-good value, but only within the same ball (see
            # SESSION_DUMP above and resolve_session()'s docstring).
            single_over = resolve_session(single_over, "single_over", "over_market_name", "over_session_runs", "over_return", score_data["completed_overs"])
            mid_over = resolve_session(mid_over, "mid_over", "mid_market_name", "mid_session_runs", "mid_return", score_data["completed_overs"])
            big_over = resolve_session(big_over, "big_over", "big_over_market_name", "big_over_session_runs", "big_over_return", score_data["completed_overs"])

            # Min/max bet-stake limits: a separate authenticated call per
            # market+runner (see fetch_order_settings docstring) - falls
            # back to "N/A" on any failure (unauthenticated session,
            # suspended market, network error), same sentinel as everything
            # else here, so it never breaks the poll loop.
            single_settings = fetch_order_settings(session, single_over.get("over_market_id"), single_over.get("over_runner_id"))
            mid_settings = fetch_order_settings(session, mid_over.get("mid_market_id"), mid_over.get("mid_runner_id"))
            big_settings = fetch_order_settings(session, big_over.get("big_over_market_id"), big_over.get("big_over_runner_id"))

            # Forward-fill blank/SUSPENDED batsman readings with the last
            # known-good value for that same player (see SESSION_DUMP
            # above). live_batsman.csv is one continuous file for the whole
            # match - it does NOT reset when the batting pair changes;
            # dashboard.py isolates each player's own session by filtering
            # on their name, and resolve_batsman() only forward-fills when
            # the held value belongs to the same player, so a new batsman
            # never inherits a previous one's stats.
            b1_fresh, b2_fresh = _assign_batsman_slots(batsmen_list)
            b1_resolved = resolve_batsman(b1_fresh, "batsman_1")
            b2_resolved = resolve_batsman(b2_fresh, "batsman_2")

            # A slot's resolved name changing to a genuinely different real
            # name (not blank - resolve_batsman() forward-fills through
            # transient extraction misses now, so "N/A" here means truly
            # nobody resolved, not a dismissal) means whoever held it before
            # has left the crease - archive their finished session.
            new_b1_name = b1_resolved["name"] if b1_resolved else "N/A"
            new_b2_name = b2_resolved["name"] if b2_resolved else "N/A"
            if LAST_B1_NAME not in (None, "N/A") and new_b1_name not in (None, "N/A") and new_b1_name != LAST_B1_NAME:
                archive_batsman_dismissal(LAST_B1_NAME, 1, timestamp, CURRENT_INNINGS)
            if LAST_B2_NAME not in (None, "N/A") and new_b2_name not in (None, "N/A") and new_b2_name != LAST_B2_NAME:
                archive_batsman_dismissal(LAST_B2_NAME, 2, timestamp, CURRENT_INNINGS)
            LAST_B1_NAME = new_b1_name
            LAST_B2_NAME = new_b2_name

            current_runs_str = str(score_data["current_runs"]) if score_data["current_runs"] is not None else "0"
            current_wkts_str = str(score_data["current_wickets"]) if score_data["current_wickets"] is not None else "0"
            batting_score_concat = f"{current_runs_str}/{current_wkts_str}"

            # Detect Over Boundary Transition (e.g., 3.5 -> 4.0), just for the
            # log line. live_single_over.csv / live_big_over.csv are one
            # continuous file for the whole match (not reset per over) -
            # dashboard.py isolates the current over's rows by filtering on
            # over_market_name, which changes with each new over. No explicit
            # forward-fill clear needed here either: resolve_session()'s
            # per-ball check above already stops forward-fill the instant the
            # ball advances, which over boundaries always do.
            curr_ov_float = score_data["completed_overs"]
            if curr_ov_float is not None:
                curr_ov_int = int(curr_ov_float)
                if LAST_LOGGED_OVER_INT is not None and curr_ov_int != LAST_LOGGED_OVER_INT:
                    print(f"🔄 NEW OVER DETECTED ({curr_ov_int}.0)")
                    # CURRENT_INNINGS, not "whoever score_data says is batting
                    # now": at an innings boundary this tick's own team has
                    # already flipped to the NEW one, but the over being
                    # archived here belongs to whichever innings just ended.
                    archive_live_over_snapshot(
                        "single_over", LIVE_SINGLE_OVER_CSV, "over_market_name",
                        LAST_LOGGED_OVER_INT, CURRENT_INNINGS, timestamp,
                        INNINGS_START_ROW.get("single_over", 0),
                    )
                    archive_live_over_snapshot(
                        "mid_over", LIVE_MID_OVER_CSV, "mid_market_name",
                        LAST_LOGGED_OVER_INT, CURRENT_INNINGS, timestamp,
                        INNINGS_START_ROW.get("mid_over", 0),
                    )
                    archive_live_over_snapshot(
                        "big_over", LIVE_BIG_OVER_CSV, "big_over_market_name",
                        LAST_LOGGED_OVER_INT, CURRENT_INNINGS, timestamp,
                        INNINGS_START_ROW.get("big_over", 0),
                    )

                    # An innings always restarts at over 0 - a genuine drop
                    # this large can't be a flaky single-tick misread of the
                    # over count (those land one or two overs off, not back
                    # near zero from the teens), so this is the reliable
                    # signal that innings 2 just began. Record where its data
                    # starts in each live CSV so the NEXT archive call scopes
                    # to only this new innings' rows, not the whole file.
                    if curr_ov_int < LAST_LOGGED_OVER_INT and curr_ov_int <= 2 and LAST_LOGGED_OVER_INT >= 5:
                        for _session_type, _csv_file in (
                            ("single_over", LIVE_SINGLE_OVER_CSV),
                            ("mid_over", LIVE_MID_OVER_CSV),
                            ("big_over", LIVE_BIG_OVER_CSV),
                        ):
                            try:
                                _existing = pd.read_csv(_csv_file, **CSV_READ_OPTS)
                                INNINGS_START_ROW[_session_type] = len(_existing)
                            except Exception:
                                INNINGS_START_ROW[_session_type] = 0
                        CURRENT_INNINGS += 1
                        print(f"🏏 INNINGS BOUNDARY DETECTED - now tracking Inning {CURRENT_INNINGS}")
                LAST_LOGGED_OVER_INT = curr_ov_int
                save_over_progress()

            # 1. Append Batsman Stream
            batsman_row = {
                "timestamp": timestamp,
                "batting_score": batting_score_concat,
                "completed_overs": score_data["overs"],
                "batsman_1_name": b1_resolved["name"] if b1_resolved else "N/A",
                "batsman_1_session": b1_resolved["session"] if b1_resolved else "N/A",
                "batsman_1_return": b1_resolved["return"] if b1_resolved else "N/A",
                "batsman_2_name": b2_resolved["name"] if b2_resolved else "N/A",
                "batsman_2_session": b2_resolved["session"] if b2_resolved else "N/A",
                "batsman_2_return": b2_resolved["return"] if b2_resolved else "N/A",
                "innings": CURRENT_INNINGS,
            }
            append_to_dedicated_csv(LIVE_BATSMAN_CSV, batsman_headers, batsman_row)

            # 2. Append Single Over Stream
            single_row = {
                "timestamp": timestamp,
                "current_score": current_runs_str,
                "completed_overs": score_data["overs"],
                "over_market_name": single_over["over_market_name"],
                "over_session_runs": single_over["over_session_runs"],
                "over_return": single_over["over_return"],
                "over_min_bet": single_settings["min_bet"],
                "over_max_bet": single_settings["max_bet"],
                "over_max_market": single_settings["max_market"],
                "innings": CURRENT_INNINGS,
            }
            append_to_dedicated_csv(LIVE_SINGLE_OVER_CSV, single_over_headers, single_row)

            # 2b. Append Mid Over Stream
            mid_row = {
                "timestamp": timestamp,
                "current_score": current_runs_str,
                "completed_overs": score_data["overs"],
                "mid_market_name": mid_over["mid_market_name"],
                "mid_session_runs": mid_over["mid_session_runs"],
                "mid_return": mid_over["mid_return"],
                "mid_min_bet": mid_settings["min_bet"],
                "mid_max_bet": mid_settings["max_bet"],
                "innings": CURRENT_INNINGS,
            }
            append_to_dedicated_csv(LIVE_MID_OVER_CSV, mid_over_headers, mid_row)

            # 3. Append Big Over Stream
            big_row = {
                "timestamp": timestamp,
                "current_score": current_runs_str,
                "completed_overs": score_data["overs"],
                "big_over_market_name": big_over["big_over_market_name"],
                "big_over_session_runs": big_over["big_over_session_runs"],
                "big_over_return": big_over["big_over_return"],
                "big_over_min_bet": big_settings["min_bet"],
                "big_over_max_bet": big_settings["max_bet"],
                "big_over_max_market": big_settings["max_market"],
                "innings": CURRENT_INNINGS,
            }
            append_to_dedicated_csv(LIVE_BIG_OVER_CSV, big_over_headers, big_row)

            # 4. Mirror the same tick into SQLite - the dashboard's fast read
            # source. Purely additive: every CSV above is unaffected.
            STORE.insert_tick(
                timestamp=timestamp,
                batting_team=score_data["batting_team"],
                current_score=batting_score_concat,
                completed_overs=score_data["overs"],
                over_int=(int(curr_ov_float) if curr_ov_float is not None else None),
                over_market_name=single_row["over_market_name"],
                over_session_runs=single_row["over_session_runs"],
                over_return=single_row["over_return"],
                over_min_bet=single_row["over_min_bet"],
                over_max_bet=single_row["over_max_bet"],
                over_max_market=single_row["over_max_market"],
                mid_market_name=mid_row["mid_market_name"],
                mid_session_runs=mid_row["mid_session_runs"],
                mid_return=mid_row["mid_return"],
                mid_min_bet=mid_row["mid_min_bet"],
                mid_max_bet=mid_row["mid_max_bet"],
                big_over_market_name=big_row["big_over_market_name"],
                big_over_session_runs=big_row["big_over_session_runs"],
                big_over_return=big_row["big_over_return"],
                big_over_min_bet=big_row["big_over_min_bet"],
                big_over_max_bet=big_row["big_over_max_bet"],
                big_over_max_market=big_row["big_over_max_market"],
                batsman_1_name=batsman_row["batsman_1_name"],
                batsman_1_session=batsman_row["batsman_1_session"],
                batsman_1_return=batsman_row["batsman_1_return"],
                batsman_2_name=batsman_row["batsman_2_name"],
                batsman_2_session=batsman_row["batsman_2_session"],
                batsman_2_return=batsman_row["batsman_2_return"],
                innings=CURRENT_INNINGS,
            )

            # Master Log
            master_row = {"timestamp": timestamp}
            master_row.update(score_data)
            master_row.update(odds_data)
            # single_row/big_row, not single_over/big_over - the latter come
            # straight from process_fancy_markets() and never carry
            # over_max_bet/over_min_bet/over_max_market at all (those are
            # merged in separately, below, from fetch_order_settings()).
            # Using the pre-merge dicts here is why the stake-limit fields
            # always read N/A in this file and in the log preview, even
            # when order/settings succeeded and the graph showed the real
            # value (chart_builder.py reads single_row's CSV export, not
            # this dict).
            master_row.update(single_row)
            master_row.update(big_row)
            save_to_match_csv(os.path.join(MATCH_ROOT_DIR, "Full_Match_Summary.csv"), master_row)

            log_preview(score_data, odds_data, single_row, mid_row, big_row, b1_resolved, b2_resolved, timestamp)
            print(f"⚡ [{timestamp}] Live Streams Updated.", flush=True)

            time.sleep(POLL_INTERVAL)

        except KeyboardInterrupt:
            print("\n\n🛑 Live scraper stopped cleanly by user. Goodbye!")
            break
        except Exception as e:
            print(f"❌ Error during scrape loop: {e}")
            time.sleep(POLL_INTERVAL)

    # The over in progress when the script stops never triggers the "new
    # over detected" archive above (there's no later poll to notice the
    # rollover) - without this, the LAST over of every innings, including
    # whichever over the match itself ends on, would never get archived at
    # all. Safe to call unconditionally: both functions no-op quietly if
    # there's nothing to archive yet (LAST_LOGGED_OVER_INT is None) or the
    # live CSVs are empty.
    if LAST_LOGGED_OVER_INT is not None:
        final_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        archive_live_over_snapshot(
            "single_over", LIVE_SINGLE_OVER_CSV, "over_market_name",
            LAST_LOGGED_OVER_INT, CURRENT_INNINGS, final_timestamp,
            INNINGS_START_ROW["single_over"],
        )
        archive_live_over_snapshot(
            "big_over", LIVE_BIG_OVER_CSV, "big_over_market_name",
            LAST_LOGGED_OVER_INT, CURRENT_INNINGS, final_timestamp,
            INNINGS_START_ROW["big_over"],
        )

    # Whoever is still at the crease when the script stops never triggers
    # the name-change detection above either (there's no later poll to
    # notice they've gone) - without this, not-out batsmen at the end of
    # every innings/match would never get archived.
    final_timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    archive_batsman_dismissal(LAST_B1_NAME, 1, final_timestamp, CURRENT_INNINGS)
    archive_batsman_dismissal(LAST_B2_NAME, 2, final_timestamp, CURRENT_INNINGS)

    if STORE is not None:
        STORE.close()
    close_authenticated_session(session)

if __name__ == "__main__":
    run()