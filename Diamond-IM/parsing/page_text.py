# parsing/page_text.py

"""
First-stage Diamond page-text extraction.

Keeps only the blocks required by downstream parsers:
    1. score lines
    2. MATCH_ODDS block
    3. NORMAL / fancy-market block

Important:
Team names are preserved exactly enough for downstream matching.

Examples:
    IND 16-1 (2.2)       -> IND
    IND L 16-1 (2.2)     -> IND L
    BAN C 20-1 (3.1)     -> BAN C
    IND W 50-2 (6.3)     -> IND W
    INDIA LEGENDS ...    -> INDIA LEGENDS

Numeric words are never accepted as part of a team name.
"""

import re


# =========================================================
# WORDS WHICH MUST NEVER BECOME TEAM-NAME PREFIXES
# =========================================================

BANNED_TEAM_WORDS = {
    "over",
    "overs",
    "run",
    "runs",
    "ball",
    "balls",
    "session",
    "score",
    "normal",
    "match",
    "odds",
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
# Supports:
#
# IND 16-1 (2.2)
# IND L 16-1 (2.2)
# AUS L 0-0 (0.0)
# INDIA LEGENDS 120-3 (15.2)
# SOUTH AFRICA W 100-2 (12.4)
#
# Team capture allows letters only.
# Therefore:
#
# IND 2 16-1 (...)       -> won't treat "2" as team suffix
# IND L 2 16-1 (...)     -> won't treat "2" as team suffix
#
# =========================================================

SCORE_PATTERN = re.compile(
    r"\b"
    r"([A-Za-z]{2,}(?:\s+[A-Za-z]+){0,3})"
    r"\s+"
    r"(\d{1,3}[-/]\d{1,2})"
    r"\s*"
    r"\("
    r"(\d+(?:\.\d+)?)"
    r"\)",
    re.IGNORECASE,
)


# =========================================================
# TEAM CLEANER
# =========================================================

def clean_team_name(team_str):

    raw = re.sub(
        r"\s+",
        " ",
        str(team_str or "")
    ).strip()

    if not raw:
        return ""

    # Team area must contain alphabetic tokens only.
    words = re.findall(
        r"[A-Za-z]+",
        raw
    )

    if not words:
        return ""

    # =====================================================
    # REMOVE ACCIDENTAL PREFIX NOISE
    #
    # Example:
    #
    # CRR IND L
    # RRR AUS L
    #
    # becomes:
    #
    # IND L
    # AUS L
    # =====================================================

    last_bad_index = -1

    for index, word in enumerate(words):

        if word.lower() in BANNED_TEAM_WORDS:
            last_bad_index = index

    if last_bad_index >= 0:

        words = words[
            last_bad_index + 1:
        ]

    if not words:
        return ""

    # =====================================================
    # REMOVE MATCH SEPARATOR IF IT ACCIDENTALLY ENTERS
    #
    # INDIA LEGENDS V AUSTRALIA LEGENDS
    #
    # If such text leaks into capture, use right-hand side.
    # =====================================================

    separator_index = -1

    for index, word in enumerate(words):

        if word.upper() in {
            "V",
            "VS",
            "VERSUS",
        }:
            separator_index = index

    if separator_index >= 0:

        words = words[
            separator_index + 1:
        ]

    if not words:
        return ""

    # =====================================================
    # IMPORTANT:
    # Preserve alphabetic suffixes.
    #
    # IND          -> IND
    # IND L        -> IND L
    # BAN C        -> BAN C
    # AUS L        -> AUS L
    # IND W        -> IND W
    # INDIA LEGENDS -> INDIA LEGENDS
    #
    # Nothing is hardcoded to C/L/W.
    # =====================================================

    return " ".join(words)


# =========================================================
# PAGE TEXT EXTRACTION
# =========================================================

def extract_page_text(raw_text: str) -> str:
    """
    Reduce full Diamond page body to only the information required by
    downstream parsers.

    Output contains:

        score lines
        |
        MATCH_ODDS block
        |
        NORMAL fancy-market block
    """

    try:

        if not raw_text or len(raw_text) < 30:
            return ""

        # Normalize all whitespace once.
        text = re.sub(
            r"\s+",
            " ",
            str(raw_text)
        ).strip()

        blocks = []
        parsed_scores = []
        seen_scores = set()

        # =================================================
        # SCORE EXTRACTION
        # =================================================

        for match in SCORE_PATTERN.finditer(text):

            team_raw, score, over = match.groups()

            try:

                ov = float(over)

                if "-" in score:
                    runs, wkts = score.split("-", 1)

                else:
                    runs, wkts = score.split("/", 1)

                runs_int = int(runs)
                wkts_int = int(wkts)

            except (TypeError, ValueError):

                continue

            # Existing Diamond behaviour:
            # untouched 0-0 (0.0) side is not treated as live.
            if (
                ov == 0.0
                and runs_int == 0
                and wkts_int == 0
            ):
                continue

            team_clean = clean_team_name(
                team_raw
            )

            if not team_clean:
                continue

            key = (
                team_clean.upper(),
                score,
                ov,
            )

            if key in seen_scores:
                continue

            seen_scores.add(key)

            parsed_scores.append(
                (
                    team_clean,
                    score,
                    ov,
                )
            )

        # =================================================
        # ADD NORMALIZED SCORE LINES
        # =================================================

        for team, score, ov in parsed_scores:

            blocks.append(
                f"{team} {score} ({ov})"
            )

        # =================================================
        # MATCH ODDS BLOCK
        # =================================================

        odds_block = re.search(
            r"MATCH[_\s]?ODDS.*?Bookmaker",
            text,
            re.IGNORECASE | re.DOTALL
        )

        if odds_block:

            blocks.append(
                odds_block.group(0).strip()
            )

        # =================================================
        # NORMAL / FANCY MARKET BLOCK
        # =================================================

        market_block = ""

        normal_match = re.search(
            r"\bNORMAL\b",
            text,
            re.IGNORECASE
        )

        if normal_match:

            start = normal_match.start()

            end_match = re.search(
                r"("
                r"Over\s*By\s*Over"
                r"|"
                r"Ball\s*By\s*Ball"
                r"|"
                r"oddeven"
                r")",
                text[start:],
                re.IGNORECASE
            )

            if end_match:

                end = (
                    start
                    + end_match.start()
                )

                market_block = (
                    text[start:end]
                )

            else:
                # If Diamond page doesn't contain the usual ending
                # marker, don't throw away the entire NORMAL section.
                market_block = text[start:]

        if market_block:

            blocks.append(
                market_block.strip()
            )

        # =================================================
        # FINAL PARSER INPUT
        # =================================================

        return " | ".join(blocks)

    except Exception:

        return ""