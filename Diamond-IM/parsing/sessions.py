import re


# =========================================================
# WORDS WHICH MUST NOT BE ACCEPTED AS SESSION TEAM SUFFIX
# =========================================================

BANNED_MARKET_WORDS = {
    "bhav",
    "bhaav",
    "boundary",
    "boundaries",
    "fall",
    "wkt",
    "wkts",
    "wicket",
    "wickets",
}


# =========================================================
# BIG SESSION TARGET
# =========================================================

def get_big_target(over_dec):

    o = float(over_dec)

    if o < 6.0:
        return 6
    if o < 10.0:
        return 10
    if o < 15.0:
        return 15
    if o < 20.0:
        return 20
    if o < 25.0:
        return 25
    if o < 30.0:
        return 30
    if o < 35.0:
        return 35
    if o < 40.0:
        return 40
    if o < 45.0:
        return 45

    return 50


# =========================================================
# BUILD FLEXIBLE TEAM REGEX
# =========================================================

def _build_team_pattern(bat_team):
    """
    Examples:

    bat_team = "IND"
        matches:
            IND
            IND L
            IND C

    bat_team = "IND L"
        matches:
            IND L
            IND

    bat_team = "SOUTH AFRICA W"
        matches:
            SOUTH AFRICA W
            SOUTH AFRICA

    Numeric extra word is NOT included here.
    """

    words = re.findall(
        r"[A-Za-z]+",
        str(bat_team or "")
    )

    if not words:
        return None

    # -----------------------------------------------------
    # If last word is a short alphabetic suffix:
    #
    # IND L
    # BAN C
    # IND W
    # TEAM XI
    #
    # make that final suffix optional.
    # -----------------------------------------------------

    if (
        len(words) >= 2
        and len(words[-1]) <= 2
    ):

        base = r"\s+".join(
            re.escape(word)
            for word in words[:-1]
        )

        suffix = re.escape(
            words[-1]
        )

        return (
            rf"{base}"
            rf"(?:\s+{suffix})?"
        )

    # -----------------------------------------------------
    # Normal team:
    #
    # IND
    # BAN
    # SOUTH AFRICA
    # INDIA LEGENDS
    # -----------------------------------------------------

    return r"\s+".join(
        re.escape(word)
        for word in words
    )


# =========================================================
# EXTRA STRING SUFFIX PATTERN
# =========================================================

def _extra_string_pattern():
    """
    Allows:

        C
        L
        W
        adv
        Book
        Champions

    Rejects banned words through negative lookahead.

    Digits aren't accepted because token is [A-Za-z]+ only.
    """

    banned = "|".join(
        re.escape(word)
        for word in sorted(
            BANNED_MARKET_WORDS,
            key=len,
            reverse=True
        )
    )

    return (
        rf"(?:"
        rf"\s+"
        rf"(?!(?:{banned})\b)"
        rf"[A-Za-z]+"
        rf"){{0,4}}"
    )


# =========================================================
# GENERIC DIAMOND MARKET EXTRACTOR
# =========================================================

def _extract_market(
    text,
    target,
    bat_team
):
    """
    Supports Diamond formats like:

        6 over run BAN C adv 48 100 50 100 Min:100 Max:25K

        6 over run BAN adv 48 100 50 100 Min:100 Max:25K

        6 over run IND L adv 93 100 95 100 Min:100 Max:25K

    Also supports fallback two-value format:

        6 over run BAN C adv 48 50 Min:100 Max:25K
    """

    text = re.sub(
        r"\s+",
        " ",
        str(text or "")
    ).strip()

    team_pattern = _build_team_pattern(
        bat_team
    )

    if not team_pattern:
        return None

    extra_pattern = _extra_string_pattern()

    target_pattern = re.escape(
        str(target)
    )

    # =====================================================
    # STANDARD DIAMOND FORMAT
    #
    # NO   RET   YES   RET
    #
    # 48   100   50    100
    # =====================================================

    pattern_4 = re.compile(
        rf"""
        (?<![\d.])

        (?:Match\s*)?

        \b
        {target_pattern}
        (?:st|nd|rd|th)?

        \s*
        over
        \s*
        runs?

        (?!\s*bhav)
        \b

        \s*
        {team_pattern}

        (?P<extra>
            {extra_pattern}
        )

        \s+

        (?P<no>
            \d{{1,3}}
        )

        \s+

        (?P<no_return>
            \d+(?:\.\d+)?[KkLl]?
        )

        \s+

        (?P<yes>
            \d{{1,3}}
        )

        \s+

        (?P<yes_return>
            \d+(?:\.\d+)?[KkLl]?
        )

        \s+

        Min
        \s*:?\s*
        \d+

        \s+

        (?:Max|LIMIT|Limit)
        \s*:?\s*

        (?P<limit>
            [0-9A-Za-z.]+
        )
        """,
        re.IGNORECASE | re.VERBOSE
    )

    matches = list(
        pattern_4.finditer(text)
    )

    # =====================================================
    # FALLBACK TWO-VALUE FORMAT
    # =====================================================

    if not matches:

        pattern_2 = re.compile(
            rf"""
            (?<![\d.])

            (?:Match\s*)?

            \b
            {target_pattern}
            (?:st|nd|rd|th)?

            \s*
            over
            \s*
            runs?

            (?!\s*bhav)
            \b

            \s*
            {team_pattern}

            (?P<extra>
                {extra_pattern}
            )

            \s+

            (?P<no>
                \d{{1,3}}
            )

            \s+

            (?P<yes>
                \d{{1,3}}
            )

            \s+

            Min
            \s*:?\s*
            \d+

            \s+

            (?:Max|LIMIT|Limit)
            \s*:?\s*

            (?P<limit>
                [0-9A-Za-z.]+
            )
            """,
            re.IGNORECASE | re.VERBOSE
        )

        matches = list(
            pattern_2.finditer(text)
        )

    if not matches:
        return None

    # =====================================================
    # FINAL SAFETY FILTER
    # =====================================================

    valid_matches = []

    for match in matches:

        block = match.group(0)

        block_words = {
            word.lower()
            for word in re.findall(
                r"[A-Za-z]+",
                block
            )
        }

        if block_words.intersection(
            BANNED_MARKET_WORDS
        ):
            continue

        valid_matches.append(
            match
        )

    if not valid_matches:
        return None

    # =====================================================
    # PREFER ADV MARKET
    # =====================================================

    selected = None

    for match in reversed(
        valid_matches
    ):

        extra = (
            match.groupdict()
            .get("extra", "")
            .lower()
        )

        if re.search(
            r"\badv\b",
            extra
        ):
            selected = match
            break

    if selected is None:
        selected = valid_matches[-1]

    return {
        "yes": selected.group("yes"),
        "limit": selected.group("limit"),
        "block": selected.group(0),
    }


# =========================================================
# BIG SESSION
# =========================================================

def extract_big_session(
    text,
    bat_team,
    bat_over
):

    try:

        ov = float(
            str(bat_over).strip()
        )

    except (TypeError, ValueError):

        return (
            "NA",
            "NA",
            "NA"
        )

    target = get_big_target(
        ov
    )

    result = _extract_market(
        text=text,
        target=target,
        bat_team=bat_team
    )

    if not result:

        return (
            "NA",
            "NA",
            target
        )

    return (
        result["yes"],
        result["limit"],
        target
    )


# =========================================================
# NORMAL + MID OVER SESSION
# =========================================================

def extract_session_data(
    text,
    bat_team,
    bat_over
):

    try:

        ov = float(
            str(bat_over).strip()
        )

        over = int(ov)

        over_dec = round(
            ov - over,
            1
        )

    except (TypeError, ValueError):

        return (
            "NA",
            "NA",
            "NA",
            "NA",
            "NA",
            "NA"
        )

    # =====================================================
    # NORMAL NEXT OVER TARGET
    # =====================================================

    target_over = over + 1

    if target_over < 1:
        target_over = 1

    # =====================================================
    # MID OVER TARGET
    # =====================================================

    if over_dec < 0.3:

        target_frac_over = (
            f"{over}.3"
        )

    else:

        target_frac_over = (
            f"{over + 1}.3"
        )

    # =====================================================
    # MID OVER SESSION
    # =====================================================

    frac_yes = "NA"
    frac_limit = "NA"

    frac_result = _extract_market(
        text=text,
        target=target_frac_over,
        bat_team=bat_team
    )

    if frac_result:

        frac_yes = (
            frac_result["yes"]
        )

        frac_limit = (
            frac_result["limit"]
        )

    # =====================================================
    # NORMAL OVER SESSION
    # =====================================================

    session_yes = "NA"
    session_limit = "NA"

    session_result = _extract_market(
        text=text,
        target=target_over,
        bat_team=bat_team
    )

    if session_result:

        session_yes = (
            session_result["yes"]
        )

        session_limit = (
            session_result["limit"]
        )

    # =====================================================
    # RESULT
    # =====================================================

    return (
        session_yes,
        session_limit,
        target_over,
        frac_yes,
        frac_limit,
        target_frac_over
    )