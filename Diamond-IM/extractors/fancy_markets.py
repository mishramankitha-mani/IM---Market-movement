# extractors/fancy_markets.py
"""
Adapts Diamond's regex-based market parsers (parsing/sessions.py,
parsing/batsmen.py, parsing/text_cleaner.py) into the three-market shape
state.py expects: single over, mid over, big over, plus whichever batsmen are
currently priced.

Diamond has THREE over-type sessions, not two:
  - single : the over about to start (target_over = current over + 1)
  - mid    : always the .3 ball of whichever over is in progress
  - big    : the nearest milestone over (6/10/15/20/25/30/35/40/45/50)

And a structural difference from Sky/Lotus worth being explicit about: Diamond
exposes a LINE (the runs target) and a stake LIMIT for each of these, but no
return/odds price - the site's own regex-recovered markup never carries one
for over markets (only batsman markets do). "session" is computed the same
way Sky's is - line minus current score, suppressed when not positive because
that means the market has already settled or the line hasn't caught up - but
there is no return to threshold-colour the bar by, so charts.py treats a
missing return as "default colour", not "no data".
"""

import os
import re

from parsing.batsmen import extract_batsmen
from parsing.sessions import extract_big_session, extract_session_data
from parsing.text_cleaner import clean_raw_text

_BLANK = (None, "NA", "N/A", "")

# The site writes stake limits in Indian shorthand - confirmed live
# (2026-08-17): "Max: 50K", "Max: 5K", "Max: 1L", "Max: 2L" - never a bare
# number. extract_session_data's own regex captures the value as-is (it
# accepts letters: `[0-9A-Za-z]+`), but plain float() on "50K" raises and
# silently became None - which is why every chart's stake-limit bar/caption
# was empty even though the line and session values (always plain digits)
# came through fine. chart_builder.py's format_limit() already goes the
# OTHER direction (number -> "50K" for display); this is its inverse.
_LIMIT_RE = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*([KkLl]?)\s*$")
_LIMIT_MULTIPLIERS = {"": 1, "k": 1_000, "l": 100_000}


def _num(value):
    if value in _BLANK:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _num_limit(value):
    """Like _num(), but understands the site's K (thousand) / L (lakh) stake
    shorthand - "50K" -> 50000.0, "2L" -> 200000.0 - not just plain digits."""
    if value in _BLANK:
        return None
    match = _LIMIT_RE.match(str(value))
    if not match:
        return None
    amount, suffix = match.groups()
    try:
        return float(amount) * _LIMIT_MULTIPLIERS[suffix.lower()]
    except (TypeError, ValueError):
        return None


def _build(name_key, line_key, session_key, max_key, market_name, line_val, limit_val, runs_now):
    entry = {name_key: "N/A", line_key: "N/A", session_key: "N/A", max_key: None}

    line = _num(line_val)
    if line is None:
        return entry

    entry[name_key] = market_name
    entry[line_key] = line

    if runs_now is not None:
        computed = line - runs_now
        # A session is never zero or negative - the line belongs to an over
        # still being bowled, so it always sits above the current score. A
        # non-positive result means this market has already settled, or its
        # line hasn't caught up with a boundary yet; suppressed rather than
        # charted, same rule Sky/Lotus apply to their own line-minus-score.
        if computed > 0:
            entry[session_key] = computed

    limit = _num_limit(limit_val)
    if limit is not None:
        entry[max_key] = limit

    return entry


# TEMP DIAGNOSTIC (task: Diamond batsman-2 missing/regex flakiness) - pure
# observation, no effect on extraction/output. BATSMAN_REGEX in
# parsing/batsmen.py just takes the first two "Name Runs XX-YY" matches it
# finds anywhere in the page text, in document order, with no concept of
# "currently live" - if the second batsman's line doesn't match that exact
# shape (extra text between name and "runs", a line-break the whitespace
# collapse doesn't absorb, digits formatted differently, etc.) it's silently
# dropped rather than reported. Dumps the raw page text once, the first time
# a poll finds fewer than 2 batsmen, so the actual text can be inspected
# instead of guessing at a regex fix blind. Remove once root-caused.
_DIAG_DUMP_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "debug_batsman_text.txt")
_diag_dumped = False


def _diag_missing_second_batsman(page_text: str, b1_name: str, b2_name: str) -> None:
    global _diag_dumped
    if _diag_dumped or b2_name:
        return
    _diag_dumped = True
    try:
        with open(_DIAG_DUMP_PATH, "w", encoding="utf-8") as handle:
            handle.write(f"b1_name={b1_name!r} b2_name={b2_name!r}\n")
            handle.write("=" * 70 + "\n")
            handle.write(page_text)
    except OSError:
        pass


def process_fancy_markets(page_text: str, bat_team: str, bat_over: str, current_runs) -> tuple:
    """Returns (single_over_data, mid_over_data, big_over_data, batsmen_list)."""
    single = {"over_market_name": "N/A", "over_total_line": "N/A", "over_session_runs": "N/A", "over_max": None}
    mid = {"mid_market_name": "N/A", "mid_total_line": "N/A", "mid_session_runs": "N/A", "mid_max": None}
    big = {"big_over_market_name": "N/A", "big_over_total_line": "N/A", "big_over_session_runs": "N/A", "big_over_max": None}
    batsmen: list = []

    if page_text and bat_team not in (None, "NA", "N/A"):
        b1_name, b1_ses, b1_ret, b2_name, b2_ses, b2_ret = extract_batsmen(page_text)
        if b1_name:
            batsmen.append({"name": b1_name, "session": b1_ses, "return": b1_ret})
        if b2_name:
            batsmen.append({"name": b2_name, "session": b2_ses, "return": b2_ret})
        _diag_missing_second_batsman(page_text, b1_name, b2_name)

    if not page_text or bat_team in (None, "NA", "N/A") or bat_over in (None, "NA", "N/A"):
        return single, mid, big, batsmen

    clean_text = clean_raw_text(page_text, bat_team)

    session_yes, session_limit, target_over, frac_yes, frac_limit, target_frac_over = \
        extract_session_data(clean_text, bat_team, bat_over)
    if session_yes == "NA" and frac_yes == "NA":
        # Falls back to the unfiltered page text - text_cleaner's own noise
        # filter (bhav/fall/wkt blocks) occasionally strips the one block that
        # actually had the line in it.
        session_yes, session_limit, target_over, frac_yes, frac_limit, target_frac_over = \
            extract_session_data(page_text, bat_team, bat_over)

    big_yes, big_limit, big_target = extract_big_session(clean_text, bat_team, bat_over)
    if big_yes == "NA":
        big_yes, big_limit, big_target = extract_big_session(page_text, bat_team, bat_over)

    runs_now = _num(current_runs)

    single = _build("over_market_name", "over_total_line", "over_session_runs", "over_max",
                     f"{target_over} Over", session_yes, session_limit, runs_now)
    mid = _build("mid_market_name", "mid_total_line", "mid_session_runs", "mid_max",
                 f"{target_frac_over} Over", frac_yes, frac_limit, runs_now)
    big = _build("big_over_market_name", "big_over_total_line", "big_over_session_runs", "big_over_max",
                 f"{big_target} Over", big_yes, big_limit, runs_now)

    return single, mid, big, batsmen
