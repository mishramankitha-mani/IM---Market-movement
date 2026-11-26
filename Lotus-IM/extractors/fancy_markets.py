# extractors/fancy_markets.py

import re

EXCLUDE_KEYWORDS = [
    "run bhav", "boundaries", "boundary", "boundry", "fours", "four", "sixes", "six", "4s", "6s",
    "wkt", "wicket", "dismissal", "batter out", "pship", "partnership", "caught out",
    "odd/even", "total odd", "total even", "1st innings", "2nd innings", "delivery", "1x2",
    " adv", "advance", "total match", "total players", "top scoring", "highest",
]

BATSMAN_EXCLUDE_KEYWORDS = [
    "boundry", "boundary", "boundaries", "four", "fours", "six", "sixes", "4s", "6s",
    "ball", "balls", "over", "overs", "adv", "advance", "first", "1st", "2nd",
    "top", "total", "wkt", "wicket", "pship", "partnership", "run bhav", "runs only",
    "odd", "even", "1x2", "dismissal", "highest", "delivery", "caught", "bhav"
]

BIG_OVERS_SET = {6, 10, 15, 20, 50}

_RUNS_TOKEN_RE = re.compile(r"\bruns?\b", re.IGNORECASE)
_RUNS_SUFFIX_RE = re.compile(r"(?i)\s*\bruns?\b.*$")

_PLAYER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z\s\.\'-]{1,40}[A-Za-z\.]$")
_INVALID_NAME_WORDS = frozenset({
    "ball", "balls", "over", "overs", "run", "runs", "wicket", "wickets",
    "wkt", "wkts", "boundary", "boundry", "boundaries", "four", "fours",
    "six", "sixes", "4s", "6s", "adv", "advance", "total", "match", "team",
    "pship", "partnership", "highest", "top", "score", "dismissal",
    "innings", "delivery", "caught", "bhav"
})

def is_valid_batsman_name(name):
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

def should_exclude(text):
    if not text:
        return False
    text_clean = " ".join(str(text).lower().split())
    if any(keyword in text_clean for keyword in EXCLUDE_KEYWORDS):
        return True
    if "total - over" in text_clean or "total - under" in text_clean:
        return True
    return False

def is_valid_batsman_market(market_name):
    if not market_name:
        return False
    name_clean = " ".join(str(market_name).lower().split())
    if not _RUNS_TOKEN_RE.search(name_clean):
        return False
    for kw in BATSMAN_EXCLUDE_KEYWORDS:
        if kw in name_clean:
            return False
    clean_name = _RUNS_SUFFIX_RE.sub("", market_name).strip()
    if clean_name and not is_valid_batsman_name(clean_name):
        return False
    return True

def format_num(val):
    if val in [None, "", "N/A"]:
        return None
    try:
        f = float(val)
        return int(f) if f.is_integer() else f
    except (ValueError, TypeError):
        return None

def extract_over_number(market_name):
    """Extracts leading over number from strings like '4 Over PAKW' or '10 Over PAKW'."""
    match = re.search(r'(\d+)\s*over', market_name, re.IGNORECASE)
    if match:
        return int(match.group(1))
    return None


# Confirmed against a live feed via MID-OVER-DIAG logging: the mid-over
# market is named "{target}.3 Over  {team}" (e.g. "12.3 Over  LKK") - same
# shape as single/big-over's own "12 Over" naming, just with a decimal
# target. Anchored at the start (not a substring search like
# extract_over_number's) so it stays unambiguous even if some other
# unrelated market name happens to contain a matching decimal further in.
_MID_OVER_NAME_RE = re.compile(r"^(\d+)\.3\s+over\b", re.IGNORECASE)


# TEMP DIAGNOSTIC (task: mid-over feed-format discovery) - pure observation,
# no effect on classification/candidates/output. Watches every raw market
# name for a decimal-over shape ("7.3", "16.3", ...) BEFORE any of the
# existing exclude filtering runs, so it still catches the market even if
# that filtering would otherwise silently drop it. Prints the full raw
# market dict once per distinct name (Lotus doesn't use the logging module
# elsewhere, so this matches main.py's print(..., flush=True) convention).
# Remove once the real mid-over market format is confirmed from a live match.
_MID_OVER_DIAG_RE = re.compile(r"\b\d+\.\d\b")
_logged_mid_over_diag_names = set()


def _log_possible_mid_over(market, market_name):
    if market_name in _logged_mid_over_diag_names:
        return
    _logged_mid_over_diag_names.add(market_name)
    print(f"MID-OVER-DIAG possible mid-over market: {market!r}", flush=True)

def process_fancy_markets(markets, current_runs, completed_overs):
    """
    Processes markets according to structural rules:
    - Single Overs (NOT in [6,10,15,20]): Calculates net session = line - current_runs
    - Big Overs (in [6,10,15,20]): Selects nearest big over >= completed_overs
    - Batsmen: Extracts top 2 batsman NO lines and returns
    """
    single_over_data = {
        "over_market_name": "N/A",
        "over_total_line": "N/A",
        "over_session_runs": "N/A",
        "over_return": "N/A",
        "over_market_id": None,
        "over_runner_id": None
    }

    mid_over_data = {
        "mid_market_name": "N/A",
        "mid_total_line": "N/A",
        "mid_session_runs": "N/A",
        "mid_return": "N/A",
        "mid_market_id": None,
        "mid_runner_id": None
    }

    big_over_data = {
        "big_over_market_name": "N/A",
        "big_over_total_line": "N/A",
        "big_over_session_runs": "N/A",
        "big_over_return": "N/A",
        "big_over_market_id": None,
        "big_over_runner_id": None
    }

    batsmen_list = []

    if not isinstance(markets, list):
        return single_over_data, mid_over_data, big_over_data, batsmen_list

    candidate_big_overs = []
    candidate_single_overs = []
    candidate_mid_overs = []

    for market in markets:
        if not isinstance(market, dict):
            continue

        market_name = str(market.get("name", "")).strip()
        market_name_lower = market_name.lower()

        if _MID_OVER_DIAG_RE.search(market_name):
            _log_possible_mid_over(market, market_name)

        # Mid-over markets are handled entirely separately, BEFORE the normal
        # exclude/classify pipeline: a bare "7.3" name has no "over"/"overs"
        # substring at all, so it would otherwise silently fall through both
        # the over and the batsman-runs branches below and just be dropped.
        mid_match = _MID_OVER_NAME_RE.match(market_name)
        if mid_match:
            mid_runners = market.get("runners", [])
            mid_runner = mid_runners[0] if isinstance(mid_runners, list) and mid_runners else {}
            mid_back = mid_runner.get("back", []) if isinstance(mid_runner, dict) else []
            mid_price = "SUSPENDED"
            mid_raw_line = None
            if isinstance(mid_back, list) and mid_back and isinstance(mid_back[0], dict):
                p = mid_back[0].get("price")
                if p not in [None, "", 0]:
                    mid_price = format_num(p)
                mid_raw_line = mid_back[0].get("line") or mid_runner.get("line") or mid_runner.get("hdp")
            mid_line_val = format_num(mid_raw_line)
            candidate_mid_overs.append({
                "over_num": int(mid_match.group(1)),
                "market_name": market_name,
                "total_line": mid_line_val if mid_line_val is not None else "SUSPENDED",
                "return": mid_price,
                "market_id": market.get("id"),
                "runner_id": mid_runner.get("id") if isinstance(mid_runner, dict) else None,
            })
            continue

        if "bookmaker" in market_name_lower or should_exclude(market_name_lower):
            continue

        runners = market.get("runners", [])
        if not isinstance(runners, list) or not runners:
            continue

        runner = runners[0]
        if not isinstance(runner, dict):
            continue

        runner_name = str(runner.get("name", "")).strip()
        if should_exclude(runner_name.lower()):
            continue

        back_list = runner.get("back", [])
        lay_list = runner.get("lay", [])

        # ---------------------------------------------------------------------
        # A. OVER SESSIONS (SINGLE vs BIG OVER CLASSIFICATION)
        # ---------------------------------------------------------------------
        if any(term in market_name_lower for term in ["over", "overs"]):
            over_num = extract_over_number(market_name)

            back_price = "SUSPENDED"
            raw_line = None

            if isinstance(back_list, list) and back_list and isinstance(back_list[0], dict):
                p = back_list[0].get("price")
                if p not in [None, "", 0]:
                    back_price = format_num(p)
                raw_line = back_list[0].get("line") or runner.get("line") or runner.get("hdp")

            line_val = format_num(raw_line)

            # 1. Big Overs - fixed rule: over_num must be exactly one of
            # BIG_OVERS_SET (6, 10, 15, 20, 50). No name-based ("lambi")
            # matching - that let unrelated markets like "LAMBI TOTAL ODD
            # NOR" (an odd/even side-market) masquerade as a big over,
            # corrupting session_runs (line - current_runs went deeply
            # negative) and the return value.
            if over_num in BIG_OVERS_SET:
                candidate_big_overs.append({
                    "over_num": over_num,
                    "market_name": market_name,
                    "total_line": line_val if line_val is not None else "SUSPENDED",
                    "return": back_price,
                    "market_id": market.get("id"),
                    "runner_id": runner.get("id")
                })

            # 2. Single Over Sessions (Any over NOT in Big Overs)
            elif over_num is not None:
                # Keep active if target over >= integer completed overs
                target_over_completed = int(completed_overs) if completed_overs is not None else 0
                if over_num >= target_over_completed:
                    candidate_single_overs.append({
                        "over_num": over_num,
                        "market_name": market_name,
                        "total_line": line_val if line_val is not None else "SUSPENDED",
                        "return": back_price,
                        "market_id": market.get("id"),
                        "runner_id": runner.get("id")
                    })

        # ---------------------------------------------------------------------
        # B. BATSMAN TOTAL RUNS (NO PART)
        # ---------------------------------------------------------------------
        elif is_valid_batsman_market(market_name):
            clean_name = _RUNS_SUFFIX_RE.sub("", market_name).strip()
            if not is_valid_batsman_name(clean_name):
                continue
            lay_price = "SUSPENDED"
            raw_line = None

            if isinstance(lay_list, list) and lay_list and isinstance(lay_list[0], dict):
                p = lay_list[0].get("price")
                if p not in [None, "", 0]:
                    lay_price = format_num(p)
                raw_line = lay_list[0].get("line") or runner.get("line") or runner.get("hdp")

            line_val = format_num(raw_line)

            batsmen_list.append({
                "name": clean_name,
                "session": line_val if line_val is not None else "SUSPENDED",
                "return": lay_price
            })

    # -------------------------------------------------------------------------
    # PICK NEAREST SINGLE OVER >= COMPLETED OVERS
    # (same nearest-match rule as Big Over, instead of whichever market
    # happened to appear last in the API's list)
    # -------------------------------------------------------------------------
    if candidate_single_overs:
        curr_ov = completed_overs if completed_overs is not None else 0.0
        valid_single = [s for s in candidate_single_overs if s["over_num"] >= curr_ov]
        if not valid_single:
            valid_single = candidate_single_overs

        # A priced candidate always wins a same-over_num tie over a SUSPENDED
        # one - the API can carry two market entries for the same over at
        # once (a live one plus a stale unpriced duplicate), and without this
        # preference the winner depended on whichever the API happened to
        # list first that poll, intermittently blanking the panel to
        # SUSPENDED even while a real price existed for the same over. This
        # is the same fix Sky-IM needed for the identical symptom. Name is
        # still the final tie-break for determinism when priced status ties.
        valid_single.sort(key=lambda x: (x["over_num"], x["return"] == "SUSPENDED", x["market_name"]))
        selected = valid_single[0]

        session_runs = "SUSPENDED"
        if isinstance(selected["total_line"], (int, float)) and current_runs is not None:
            session_runs = selected["total_line"] - current_runs

        single_over_data = {
            "over_market_name": selected["market_name"],
            "over_total_line": selected["total_line"],
            "over_session_runs": session_runs,
            "over_return": selected["return"],
            "over_market_id": selected["market_id"],
            "over_runner_id": selected["runner_id"]
        }

    # -------------------------------------------------------------------------
    # PICK THE MID-OVER TARGET
    # FINDING (which "X.3" market to search the feed for) and SAVING (what
    # actually gets written into mid_over_data) run on two different clocks,
    # on purpose:
    # - Finding uses .5: the target search keeps matching "X.3" through ball
    #   .4, only flipping to the NEXT over's "X.3" once ball .5 (the last
    #   ball of the over) arrives. Differs from Diamond's own .3 flip on
    #   purpose - this is what keeps a late-arriving price for an earlier
    #   ball from being missed.
    # - Saving uses .3: only balls .0/.1/.2 ever get a real saved value.
    #   Once ball .3 arrives, the row goes back to N/A even though the
    #   search above is still correctly tracking the same "X.3" - .3/.4 fall
    #   outside the 3-ball window the chart grid shows (see
    #   chart_builder.py's GRID_SIZE), so nothing from them is kept.
    # -------------------------------------------------------------------------
    if candidate_mid_overs and completed_overs is not None:
        completed_over_int = int(completed_overs)
        over_dec = round(completed_overs - completed_over_int, 1)
        target_mid_over = completed_over_int if over_dec < 0.5 else completed_over_int + 1
        matching_mid = [m for m in candidate_mid_overs if m["over_num"] == target_mid_over]
        if matching_mid and over_dec < 0.3:
            # Same duplicate-market tie-break as single/big-over above.
            matching_mid.sort(key=lambda x: (x["return"] == "SUSPENDED", x["market_name"]))
            selected = matching_mid[0]

            mid_session_runs = "SUSPENDED"
            if isinstance(selected["total_line"], (int, float)) and current_runs is not None:
                mid_session_runs = selected["total_line"] - current_runs

            mid_over_data = {
                "mid_market_name": selected["market_name"],
                "mid_total_line": selected["total_line"],
                "mid_session_runs": mid_session_runs,
                "mid_return": selected["return"],
                "mid_market_id": selected["market_id"],
                "mid_runner_id": selected["runner_id"]
            }

    # -------------------------------------------------------------------------
    # PICK NEAREST BIG OVER >= COMPLETED OVERS
    # -------------------------------------------------------------------------
    if candidate_big_overs:
        curr_ov = completed_overs if completed_overs is not None else 0.0
        # Filter big overs that are >= completed overs
        valid_big = [b for b in candidate_big_overs if b["over_num"] >= curr_ov]
        if not valid_big:
            valid_big = candidate_big_overs  # Fallback to last available if match past 20th over

        # Same priced-beats-SUSPENDED tie-break as the single-over selection
        # above, for the same reason.
        valid_big.sort(key=lambda x: (x["over_num"], x["return"] == "SUSPENDED", x["market_name"]))
        selected = valid_big[0]

        big_session_runs = "SUSPENDED"
        if isinstance(selected["total_line"], (int, float)) and current_runs is not None:
            big_session_runs = selected["total_line"] - current_runs

        big_over_data = {
            "big_over_market_name": selected["market_name"],
            "big_over_total_line": selected["total_line"],
            "big_over_session_runs": big_session_runs,
            "big_over_return": selected["return"],
            "big_over_market_id": selected["market_id"],
            "big_over_runner_id": selected["runner_id"]
        }

    # De-duplicate by player name: keep the main match innings line
    by_name = {}
    for b in batsmen_list:
        existing = by_name.get(b["name"])
        if existing is None:
            by_name[b["name"]] = b
            continue
        existing_valid = isinstance(existing["session"], (int, float))
        new_valid = isinstance(b["session"], (int, float))
        if new_valid and not existing_valid:
            by_name[b["name"]] = b
        elif new_valid and existing_valid:
            if b["session"] > existing["session"]:
                by_name[b["name"]] = b
    batsmen_list = list(by_name.values())

    # Deterministic batsman_1/batsman_2 assignment: the API doesn't
    # guarantee stable market ordering between polls, so without this a
    # transient reorder could swap which player lands in slot 1 vs slot 2,
    # making that column's session/return look like it randomly jumped to a
    # different player's number.
    batsmen_list.sort(key=lambda b: b["name"])

    return single_over_data, mid_over_data, big_over_data, batsmen_list