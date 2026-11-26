# parsing/team_score.py

"""
Batting team / score / over extraction.

Supports:
    IND 16-1 (2.2)
    IND L 16-1 (2.2)
    AUS L 0-0 (0.0)
    IND W 100-2 (10.3)
    SOUTH AFRICA 50-1 (8.2)
    SOUTH AFRICA W 50-1 (8.2)

LAST_OVER / LAST_TEAM intentionally remain module state because
the innings-aware selector needs the previous live score.
"""

import re


LAST_OVER = None
LAST_TEAM = None


# =========================================================
# WORDS WHICH MUST NEVER BECOME PART OF TEAM NAME
# =========================================================

BANNED_TEAM_WORDS = {
    "over",
    "overs",
    "run",
    "runs",
    "ball",
    "balls",
    "score",
    "session",
    "normal",
    "back",
    "lay",
    "no",
    "yes",
    "min",
    "max",
    "crr",
    "rrr",
}


# =========================================================
# SCORE PATTERN
# =========================================================
#
# Examples:
#
# IND 16-1 (2.2)
# IND L 16-1 (2.2)
# AUS L 0-0 (0.0)
# INDIA LEGENDS 120-4 (15.2)
# SOUTH AFRICA W 100-3 (12.4)
#
# Team side allows alphabetic words only.
# Therefore numeric suffix cannot become part of team name.
# =========================================================

SCORE_PATTERN = re.compile(
    r"\b"
    r"([A-Za-z]{2,}(?:\s+[A-Za-z]+){0,3})"
    r"\s+"
    r"(\d{1,3})"
    r"[-/]"
    r"(\d{1,2})"
    r"\s*"
    r"\("
    r"(\d+(?:\.\d+)?)"
    r"\)",
    re.IGNORECASE,
)


# =========================================================
# TEAM NAME CLEANER
# =========================================================

def clean_team_name(team_str):

    team_str = re.sub(
        r"\s+",
        " ",
        str(team_str or "")
    ).strip()

    if not team_str:
        return ""

    # Alphabetic tokens only.
    words = re.findall(
        r"[A-Za-z]+",
        team_str
    )

    if not words:
        return ""

    # -----------------------------------------------------
    # Remove unwanted words if somehow included before team.
    #
    # Example:
    # CRR IND L
    #
    # becomes:
    # IND L
    # -----------------------------------------------------

    last_bad_index = -1

    for i, word in enumerate(words):

        if word.lower() in BANNED_TEAM_WORDS:
            last_bad_index = i

    if last_bad_index >= 0:

        words = words[
            last_bad_index + 1:
        ]

    if not words:
        return ""

    # -----------------------------------------------------
    # Never allow V / VS separator to become team name.
    #
    # If:
    # INDIA LEGENDS V AUSTRALIA LEGENDS
    #
    # somehow reaches this function, use only right side.
    # -----------------------------------------------------

    separator_index = -1

    for i, word in enumerate(words):

        if word.upper() in {
            "V",
            "VS",
            "VERSUS",
        }:

            separator_index = i

    if separator_index >= 0:

        words = words[
            separator_index + 1:
        ]

    if not words:
        return ""

    # -----------------------------------------------------
    # IMPORTANT:
    #
    # Do NOT throw away alphabetic suffix.
    #
    # IND       -> IND
    # IND L     -> IND L
    # AUS L     -> AUS L
    # IND W     -> IND W
    #
    # Numeric values never reach here because SCORE_PATTERN
    # doesn't allow digits inside team capture.
    # -----------------------------------------------------

    return " ".join(words)


# =========================================================
# LIVE BATTING TEAM EXTRACTOR
# =========================================================

def extract_live_batting_team(text):

    global LAST_OVER
    global LAST_TEAM

    text = re.sub(
        r"\s+",
        " ",
        str(text or "")
    )

    matches = list(
        SCORE_PATTERN.finditer(text)
    )

    if not matches:

        return (
            "NA",
            "NA",
            "NA"
        )

    scores = []
    seen = set()

    # =====================================================
    # BUILD SCORE LIST
    # =====================================================

    for match in matches:

        team, runs, wkts, over = match.groups()

        try:

            ov = float(over)
            wk = int(wkts)

        except (TypeError, ValueError):

            continue

        # -------------------------------------------------
        # Ignore completely untouched/non-live score.
        #
        # Example:
        # AUS L 0-0 (0.0)
        #
        # It can remain present on page, but shouldn't
        # become live batting team while IND L is 2.2.
        # -------------------------------------------------

        if ov == 0 and wk == 0:
            continue

        clean_team = clean_team_name(team)

        if not clean_team:
            continue

        score_key = (
            clean_team.upper(),
            str(runs),
            wk,
            ov,
        )

        if score_key in seen:
            continue

        seen.add(score_key)

        scores.append({
            "team": clean_team,
            "runs": str(runs),
            "wkts": wk,
            "over": ov,
        })

    if not scores:

        return (
            "NA",
            "NA",
            "NA"
        )

    # =====================================================
    # INNINGS-AWARE LIVE TEAM SELECTOR
    # =====================================================

    live = None

    if LAST_OVER is not None:

        # Previous batting team if still visible.
        prev_team_data = [
            s
            for s in scores
            if s["team"].upper()
            ==
            str(LAST_TEAM or "").upper()
        ]

        # -------------------------------------------------
        # Previous innings all out -> find new innings.
        # -------------------------------------------------

        if prev_team_data:

            prev_wkts = (
                prev_team_data[0]["wkts"]
            )

            if prev_wkts >= 10:

                new = [
                    s
                    for s in scores
                    if s["over"] <= 2.0
                ]

                if new:

                    live = min(
                        new,
                        key=lambda x: x["over"]
                    )

        # -------------------------------------------------
        # If old innings had progressed and a new low-over
        # score appears, this can be second innings.
        # -------------------------------------------------

        if (
            live is None
            and LAST_OVER > 5.0
        ):

            new = [
                s
                for s in scores
                if s["over"] <= 2.0
            ]

            if new:

                live = min(
                    new,
                    key=lambda x: x["over"]
                )

        # -------------------------------------------------
        # Detect over reset.
        # -------------------------------------------------

        if live is None:

            new = [
                s
                for s in scores
                if s["over"] < LAST_OVER
            ]

            if new:

                live = min(
                    new,
                    key=lambda x: x["over"]
                )

    # =====================================================
    # DEFAULT
    # =====================================================

    if live is None:

        live = min(
            scores,
            key=lambda x: x["over"]
        )

    LAST_OVER = live["over"]
    LAST_TEAM = live["team"]

    score_str = (
        f"{live['runs']}-"
        f"{live['wkts']}"
    )

    return (
        live["team"],
        score_str,
        str(live["over"])
    )