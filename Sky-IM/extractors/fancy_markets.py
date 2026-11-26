# extractors/fancy_markets.py
"""
Turns a raw queryFancyBetMarkets payload into the three things the charts need:
the nearest single-over line, the nearest big-over line, and the currently
priced batsman markets.

This module is deliberately pure - no state, no I/O. Deciding *which* two
batsmen own the two chart slots is a stateful question (batters keep their slot
until they are dismissed) and lives in state.py instead.
"""

import logging
import re

from config import (
    BATSMAN_EXCLUDE_KEYWORDS,
    BATSMAN_PRICE_SIDE,
    BIG_OVERS_SET,
    EXCLUDE_KEYWORDS,
    MARKET_TYPE_OVER_LINE,
    MARKET_TYPE_PLAYER_WKT,
    MARKET_TYPE_RUNS_ONLY,
    MIN_MARKET_NAME_ALNUM,
    OVER_PRICE_SIDE,
    SIDE_LAY,
    SUSPENDED_MARKET_STATUSES,
)

# Matches "29 Over PAK" and "13th Over Runs Only PAK" alike. The old pattern
# was (\d+)\s*over, which silently failed on the ordinal forms.
_OVER_RE = re.compile(r"(\d+)\s*(?:st|nd|rd|th)?\s*over", re.IGNORECASE)

# Confirmed against a live feed via MID-OVER-DIAG logging: the mid-over
# market is named "{target}.3 Over  {team}" (e.g. "12.3 Over  DD") - same
# shape as single/big-over's own "12 Over" naming, just with a decimal
# target. Anchored at the start (not a substring search like _OVER_RE) so it
# never collides with the unrelated per-ball "X.Y Ball Run {team}" markets,
# which share the same decimal-looking prefix but never say "over".
_MID_OVER_NAME_RE = re.compile(r"^(\d+)\.3\s+over\b", re.IGNORECASE)

# Strips everything from the "Runs" token onward, so both "S Masood Runs" and
# "I-ul-Haq  Runs Open Valid" reduce to the player's name.
_RUNS_SUFFIX_RE = re.compile(r"(?i)\s*\bruns?\b.*$")

# A batsman market always carries a standalone "Run"/"Runs" token.
_RUNS_TOKEN_RE = re.compile(r"\bruns?\b", re.IGNORECASE)

# Characters that never occur in a real market name.
_JUNK_CHARS = set("<>{}[]\\^~`")

SUSPENDED = "SUSPENDED"

log = logging.getLogger("skyim.fancy")


def should_exclude(text: str) -> bool:
    if not text:
        return False
    text_clean = " ".join(str(text).lower().split())
    return any(keyword in text_clean for keyword in EXCLUDE_KEYWORDS)


_PLAYER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z\s\.\'-]{1,40}[A-Za-z\.]$")
_INVALID_NAME_WORDS = frozenset({
    "ball", "balls", "over", "overs", "run", "runs", "wicket", "wickets",
    "wkt", "wkts", "boundary", "boundry", "boundaries", "four", "fours",
    "six", "sixes", "4s", "6s", "adv", "advance", "total", "match", "team",
    "pship", "partnership", "highest", "top", "score", "dismissal",
    "innings", "delivery", "caught", "bhav"
})


def is_valid_batsman_name(name: str) -> bool:
    """Ensures the extracted string is genuinely a human cricketer's name."""
    if not name or not isinstance(name, str):
        return False
    clean = " ".join(name.strip().split())
    # 1. Reject if contains any digits (e.g. '0.1 Ball', '1st Ball', '12.3')
    if any(ch.isdigit() for ch in clean):
        return False
    # 2. Reject if does not match valid name pattern (letters, spaces, dots, hyphens)
    if not _PLAYER_NAME_RE.match(clean):
        return False
    # 3. Reject if any token in name is an invalid cricket market word
    words = {w.strip(" .'-").lower() for w in clean.split()}
    if words & _INVALID_NAME_WORDS:
        return False
    return True


def is_valid_batsman_market(market_name: str) -> bool:
    """True only for the main match innings batsman runs market (e.g. 'A Jangoo Runs')."""
    if not market_name:
        return False
    name_clean = " ".join(str(market_name).lower().split())
    if not _RUNS_TOKEN_RE.search(name_clean):
        return False
    for kw in BATSMAN_EXCLUDE_KEYWORDS:
        if kw in name_clean:
            return False
    # Also verify that the name part before Runs is a valid batsman name
    clean_name = _RUNS_SUFFIX_RE.sub("", market_name).strip()
    if clean_name and not is_valid_batsman_name(clean_name):
        return False
    return True


def is_junk_name(text: str) -> bool:
    """Filters the placeholder rows the feed carries ('<drjy', 'n.', 'k', 'p.')."""
    if not text:
        return True
    text = str(text)
    if _JUNK_CHARS & set(text):
        return True
    return sum(ch.isalnum() for ch in text) < MIN_MARKET_NAME_ALNUM


def format_num(val):
    if val in (None, "", "N/A"):
        return None
    try:
        f = float(val)
        return int(f) if f.is_integer() else f
    except (ValueError, TypeError):
        return None


def extract_over_number(market_name: str):
    match = _OVER_RE.search(market_name or "")
    return int(match.group(1)) if match else None


def _classify(market: dict, market_name: str) -> str:
    """
    Returns 'over' | 'player' | 'ignore'.

    marketType is the feed's own classification: 1 = over lines, 2 = player/wicket
    markets, 3 = the 'Nth Over Runs Only' series we never chart.
    """
    market_type = market.get("marketType")

    if market_type == MARKET_TYPE_RUNS_ONLY:
        return "ignore"
    if market_type == MARKET_TYPE_OVER_LINE:
        return "over"
    if market_type == MARKET_TYPE_PLAYER_WKT:
        return "player" if is_valid_batsman_market(market_name) else "ignore"

    lowered = market_name.lower()
    if "over" in lowered:
        return "over"
    if is_valid_batsman_market(market_name):
        return "player"
    return "ignore"


def _read_price(market: dict, side: str):
    """
    Reads one side of the book: SIDE_BACK ("yes") or SIDE_LAY ("no").

    Over sessions are priced on Back/Yes and batsman sessions on Lay/No, and
    the two sides genuinely differ - the same batsman market reads 41 @ 110 on
    No but 41 @ 90 on Yes, and the lines are not always equal either.

    The odds are null only for markets that were never actually priced (dead
    placeholders); those never show a line. Once priced, the last known line
    keeps showing even while suspended - only the odds go blank when the book
    has explicitly suspended it.

    Status handling is deliberately permissive: the live feed publishes real
    prices under statuses 1, 2, 6, 10 and 18, so anything priced counts as
    tradeable unless its status is in SUSPENDED_MARKET_STATUSES.
    """
    if side == SIDE_LAY:
        odds, runs = market.get("oddsNo"), market.get("runsNo")
    else:
        odds, runs = market.get("oddsYes"), market.get("runsYes")

    status = market.get("status")

    # A real price is never zero return. The live feed carries far-future over
    # markets as runs=0 / odds=0 placeholders; treating those as priced would
    # chart a flat zero line instead of holding the last real reading.
    try:
        has_been_priced = odds is not None and float(odds) > 0
    except (TypeError, ValueError):
        has_been_priced = False

    is_tradeable = has_been_priced and status not in SUSPENDED_MARKET_STATUSES

    line_val = format_num(runs) if has_been_priced else None
    return_odds = odds if is_tradeable else SUSPENDED
    return line_val, return_odds


def _build_selection(selected: dict, current_runs, name_key, line_key, session_key,
                     return_key, min_key, max_key):
    """
    session = market line - current score.

    An over session is never zero or negative: the line belongs to the over
    still being bowled, and runs only go up, so the line always sits above the
    score. A non-positive result means the selected market has already settled
    (or its line has not caught up with a boundary yet), so the value is
    suppressed rather than charted - the caller's hold logic then keeps the
    last good reading instead of drawing a bogus 0 or -7.
    """
    session_runs = SUSPENDED
    if isinstance(selected["total_line"], (int, float)) and current_runs is not None:
        computed = selected["total_line"] - current_runs
        if computed > 0:
            session_runs = computed
        else:
            log.debug(
                "Suppressing non-positive session for %s: line %s - score %s = %s",
                selected["market_name"], selected["total_line"], current_runs, computed,
            )

    return {
        name_key: selected["market_name"],
        line_key: selected["total_line"],
        session_key: session_runs,
        return_key: selected["return"],
        min_key: selected.get("min_stake"),
        max_key: selected.get("max_stake"),
    }


def _newest_update(markets: list) -> int:
    """The book's own clock: the most recent updateDate anywhere in the payload."""
    newest = 0
    for market in markets:
        if isinstance(market, dict):
            stamp = market.get("updateDate")
            if isinstance(stamp, (int, float)) and stamp > newest:
                newest = int(stamp)
    return newest


def _age_ms(market: dict, newest: int) -> int:
    """
    How far behind the book's own clock this market's last update sits.

    A batter who is out, or who has not come in yet, keeps a cached market
    forever on a delta feed - but its updateDate stops advancing, while a
    genuinely live market keeps attracting bets (and therefore updates) far
    more often. That gap is what separates the two batters at the crease
    from the rest of the lineup - not a fixed cutoff (a stable, unmoving
    price can legitimately go quiet for a while even while still live) and
    not the market's SUSPENDED status (this book leaves a retired batter's
    market priced and un-suspended forever - confirmed live: a full lineup
    of 7 previously-priced batsmen all read as "tradeable" simultaneously,
    with only 2 of them actually still batting).
    """
    stamp = market.get("updateDate")
    if not isinstance(stamp, (int, float)) or not newest:
        return 0   # no timestamp to judge by - treat as freshest, not dropped
    return max(0, newest - int(stamp))


def _dedupe_batsmen(batsmen: list) -> list:
    """
    One entry per player.
    Keeps the main match innings runs market for each unique batsman.
    Priced line is preferred over SUSPENDED.
    """
    by_name: dict = {}
    for entry in batsmen:
        existing = by_name.get(entry["name"])
        if existing is None:
            by_name[entry["name"]] = entry
            continue

        existing_priced = isinstance(existing["session"], (int, float))
        new_priced = isinstance(entry["session"], (int, float))
        if new_priced and not existing_priced:
            by_name[entry["name"]] = entry
        elif new_priced and existing_priced:
            # If multiple lines exist, keep the primary match innings line
            if entry["session"] > existing["session"]:
                by_name[entry["name"]] = entry

    return list(by_name.values())


# TEMP DIAGNOSTIC (task: Sky single-over stuck-SUSPENDED investigation) -
# logs once per distinct marketId so a genuinely-stuck market prints once,
# not every poll for as long as it stays stuck. Remove once root-caused.
_logged_suspended_market_ids: set = set()


def _log_suspended_single_over(winner: dict, all_candidates: list) -> None:
    market_id = winner.get("market_id")
    if market_id in _logged_suspended_market_ids:
        return
    _logged_suspended_market_ids.add(market_id)
    same_over = [c for c in all_candidates if c["over_num"] == winner["over_num"]]
    log.warning(
        "SUSPENDED-DIAG single-over winner is SUSPENDED: %r | %d candidate(s) share over_num=%s: %r",
        winner, len(same_over), winner["over_num"], same_over,
    )


# TEMP DIAGNOSTIC (task: mid-over feed-format discovery) - pure observation,
# no effect on classification/candidates/output. Watches every raw market
# name for a decimal-over shape ("7.3", "16.3", ...) BEFORE any of the
# existing junk/exclude/classify filtering runs, so it still catches the
# market even if those filters would otherwise silently drop it. Logs the
# full raw market dict once per distinct name. Remove once the real mid-over
# market format is confirmed from a live match.
_MID_OVER_DIAG_RE = re.compile(r"\b\d+\.\d\b")
_logged_mid_over_diag_names: set = set()


def _log_possible_mid_over(market: dict, market_name: str) -> None:
    if market_name in _logged_mid_over_diag_names:
        return
    _logged_mid_over_diag_names.add(market_name)
    log.warning("MID-OVER-DIAG possible mid-over market: %r", market)


def process_fancy_markets(fancy_payload: dict, current_runs, completed_overs):
    """
    Returns (single_over_data, mid_over_data, big_over_data, batsmen_list).

    batsmen_list is at most the two most-recently-updated priced batsman
    markets - a stand-in for "currently at the crease" (see _age_ms). It is
    NOT ordered by strike - callers pair it to chart slots themselves.
    """
    single_over_data = {
        "over_market_name": "N/A", "over_total_line": "N/A",
        "over_session_runs": "N/A", "over_return": "N/A",
        "over_min": None, "over_max": None,
    }
    mid_over_data = {
        "mid_market_name": "N/A", "mid_total_line": "N/A",
        "mid_session_runs": "N/A", "mid_return": "N/A",
        "mid_min": None, "mid_max": None,
    }
    big_over_data = {
        "big_over_market_name": "N/A", "big_over_total_line": "N/A",
        "big_over_session_runs": "N/A", "big_over_return": "N/A",
        "big_over_min": None, "big_over_max": None,
    }
    batsmen_list = []

    markets = fancy_payload.get("fancyBetMarkets", []) if isinstance(fancy_payload, dict) else []
    if not isinstance(markets, list):
        return single_over_data, mid_over_data, big_over_data, batsmen_list

    candidate_big_overs = []
    candidate_single_overs = []
    candidate_mid_overs = []
    fallback_big_overs = []   # settled milestones, used only if none are live

    # Staleness is applied to player markets only. Over markets already have a
    # stronger filter - the over number against the overs bowled - and a future
    # over legitimately sits quiet until the book starts pricing it.
    newest_update = _newest_update(markets)

    # `completed_overs` counts overs already bowled, so at 22.2 the 23rd over is
    # in progress and the "22 Over" market has ALREADY settled. The live market
    # is the first one strictly beyond the completed count.
    #
    # Using >= here selected the finished over on every single ball of a real
    # match: at 22.2 it chose "22 Over" (line 113) against a score of 116,
    # producing meaningless small negatives instead of the true session for the
    # over being bowled.
    completed_over_int = int(completed_overs) if completed_overs is not None else -1

    for market in markets:
        if not isinstance(market, dict):
            continue

        market_name = str(market.get("marketName", "")).strip()
        if _MID_OVER_DIAG_RE.search(market_name):
            _log_possible_mid_over(market, market_name)

        # Mid-over markets are handled entirely separately, BEFORE the normal
        # junk/exclude/classify pipeline: a bare "7.3" is only 2 alphanumeric
        # characters, under MIN_MARKET_NAME_ALNUM, so is_junk_name() would
        # silently drop it before it ever reached the "over" classification.
        mid_match = _MID_OVER_NAME_RE.match(market_name)
        if mid_match:
            mid_line, mid_return = _read_price(market, OVER_PRICE_SIDE)
            candidate_mid_overs.append({
                "over_num": int(mid_match.group(1)),
                "market_name": market_name,
                "total_line": mid_line if mid_line is not None else SUSPENDED,
                "return": mid_return if mid_return is not None else SUSPENDED,
                "min_stake": format_num(market.get("min")),
                "max_stake": format_num(market.get("max")),
                "market_id": market.get("marketId"),
                "status": market.get("status"),
            })
            continue

        if is_junk_name(market_name) or should_exclude(market_name):
            continue

        kind = _classify(market, market_name)
        if kind == "ignore":
            continue

        # Over sessions come off the Back/Yes side, batsmen off Lay/No.
        side = BATSMAN_PRICE_SIDE if kind == "player" else OVER_PRICE_SIDE
        line_val, return_odds = _read_price(market, side)
        entry_line = line_val if line_val is not None else SUSPENDED
        entry_return = return_odds if return_odds is not None else SUSPENDED

        if kind == "over":
            over_num = extract_over_number(market_name)
            if over_num is None:
                continue

            # Both series are filtered against the live over. The old code
            # applied this only to single overs, so the cached "6 Over" market
            # stayed selected as the big over for the entire innings.
            if over_num <= completed_over_int:
                if over_num in BIG_OVERS_SET:
                    fallback_big_overs.append({
                        "over_num": over_num,
                        "market_name": f"{over_num} Over",
                        "total_line": entry_line,
                        "return": entry_return,
                        "min_stake": format_num(market.get("min")),
                        "max_stake": format_num(market.get("max")),
                    })
                continue

            entry = {
                "over_num": over_num,
                "market_name": f"{over_num} Over",
                "total_line": entry_line,
                "return": entry_return,
                # Stake limits the book publishes for this market.
                "min_stake": format_num(market.get("min")),
                "max_stake": format_num(market.get("max")),
                # Diagnostic only (not consumed downstream) - lets a stuck
                # SUSPENDED reading be told apart from "genuinely suspended
                # on the book" vs "two markets share this over number and
                # we keep picking the closed one" without guessing.
                "market_id": market.get("marketId"),
                "status": market.get("status"),
            }
            # The single-over panel always tracks the over being bowled, even
            # when that over is also a big-over milestone - previously over 6
            # was diverted to the big panel only, so the single panel skipped
            # ahead to over 7 while the 6th was still in progress.
            candidate_single_overs.append(entry)
            if over_num in BIG_OVERS_SET:
                candidate_big_overs.append(entry)

        elif kind == "player":
            # A never-priced placeholder - not a real batsman market.
            if entry_return == SUSPENDED:
                continue

            clean_name = _RUNS_SUFFIX_RE.sub("", market_name).strip()
            if is_junk_name(clean_name) or not is_valid_batsman_name(clean_name):
                continue
            batsmen_list.append({
                # marketId is the stable identity a chart slot binds to - names
                # are only cosmetic and the two feeds spell them differently.
                "market_id": market.get("marketId"),
                "name": clean_name,
                "session": entry_line,
                "return": entry_return,
                "_age_ms": _age_ms(market, newest_update),
            })

    if candidate_single_overs:
        # The feed sometimes carries TWO market entries for the same over
        # number at once (different marketId - a fresh one alongside a stale
        # unpriced duplicate). Sorting on (over_num, market_name) alone can't
        # break that tie since both fields are identical for the pair, so the
        # winner used to depend on whatever order the feed happened to list
        # them in that poll - sometimes the priced one, sometimes the dead
        # duplicate, which is what caused the panel to blank out on
        # SUSPENDED even while a perfectly good price existed for the same
        # over. A priced candidate now always wins the tie, same preference
        # _dedupe_batsmen already applies to duplicate batsman markets.
        candidate_single_overs.sort(key=lambda x: (x["over_num"], x["return"] == SUSPENDED, x["market_name"]))
        winner = candidate_single_overs[0]
        if winner["return"] == SUSPENDED:
            _log_suspended_single_over(winner, candidate_single_overs)
        single_over_data = _build_selection(
            winner, current_runs,
            "over_market_name", "over_total_line", "over_session_runs", "over_return",
            "over_min", "over_max",
        )

    if candidate_mid_overs and completed_overs is not None:
        # FINDING (which "X.3" market to search the feed for) and SAVING
        # (what actually gets written into mid_over_data) run on two
        # different clocks, on purpose:
        # - Finding uses .5: the target search keeps matching "X.3" through
        #   ball .4, only flipping to the NEXT over's "X.3" once ball .5
        #   (the last ball of the over) arrives. Differs from Diamond's own
        #   .3 flip on purpose - this is what keeps a late-arriving price
        #   for an earlier ball from being missed.
        # - Saving uses .3: only balls .0/.1/.2 ever get a real saved value.
        #   Once ball .3 arrives, the row goes back to N/A even though the
        #   search above is still correctly tracking the same "X.3" - .3/.4
        #   fall outside the 3-ball window the chart grid shows (see
        #   chart_builder.py's _GRID_SIZE), so nothing from them is kept.
        over_dec = round(completed_overs - completed_over_int, 1)
        target_mid_over = completed_over_int if over_dec < 0.5 else completed_over_int + 1
        matching_mid = [c for c in candidate_mid_overs if c["over_num"] == target_mid_over]
        if matching_mid and over_dec < 0.3:
            # Same duplicate-market tie-break as single/big-over above.
            matching_mid.sort(key=lambda x: (x["return"] == SUSPENDED, x["market_name"]))
            mid_over_data = _build_selection(
                matching_mid[0], current_runs,
                "mid_market_name", "mid_total_line", "mid_session_runs", "mid_return",
                "mid_min", "mid_max",
            )

    if candidate_big_overs:
        # Same duplicate-market tie-break as the single-over selection above -
        # a priced candidate wins over a same-over-number SUSPENDED one,
        # then the name as a last resort for determinism.
        candidate_big_overs.sort(key=lambda x: (x["over_num"], x["return"] == SUSPENDED, x["market_name"]))
        big_over_data = _build_selection(
            candidate_big_overs[0], current_runs,
            "big_over_market_name", "big_over_total_line", "big_over_session_runs",
            "big_over_return", "big_over_min", "big_over_max",
        )
    elif fallback_big_overs:
        # Every milestone has gone (past the last big over of the format).
        # Keep showing the most recent one rather than blanking the panel.
        fallback_big_overs.sort(key=lambda x: (x["over_num"], x["market_name"]))
        big_over_data = _build_selection(
            fallback_big_overs[-1], current_runs,
            "big_over_market_name", "big_over_total_line", "big_over_session_runs",
            "big_over_return", "big_over_min", "big_over_max",
        )

    # Rank by recency and keep only the freshest two - a real batting player's
    # market draws bets continuously, so the two currently at the crease are
    # always among the least stale, no matter how many other lineup members
    # still carry an old, never-suspended price (see _age_ms).
    live_batsmen = sorted(_dedupe_batsmen(batsmen_list), key=lambda b: b["_age_ms"])[:2]
    for entry in live_batsmen:
        del entry["_age_ms"]

    return single_over_data, mid_over_data, big_over_data, live_batsmen
