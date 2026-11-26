import re

# ============================================================================
# RECOVERED FILE — this source was missing from the Diamond Graph folder and
# the zip (Main2.py imports it, but it wasn't there). Reconstructed by
# disassembling session_extractor.pyc pulled out of dist/Main2.exe (a
# PyInstaller build that still had it bundled). The local Python install is
# the same 3.14.6 that built the exe, so the bytecode loads and disassembles
# cleanly with the stdlib `dis`/`marshal` modules - every regex, string and
# branch below was read directly off that disassembly, not guessed.
# ============================================================================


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


def extract_big_session(text, bat_team, bat_over):
    try:
        ov = float(str(bat_over).strip())
    except:
        return "NA", "NA", "NA"

    target = get_big_target(ov)

    text = re.sub(r"\s+", " ", text)
    team_esc = re.escape(str(bat_team).strip())

    pattern = (
        r"""
            (?<!\d.)
            (?:Match\s*)?
            \b"""
        f"{target}"
        r"""(?:st|nd|rd|th)?
            \s*over\s*
            runs?(?!\s*bhav)\b
            [\s\-]*"""
        f"{team_esc}"
        r"""(?!\s*[\.\-]?\s*[12]\b)
            [^\n]*?
            Min\s*:?\s*\d+
            [^\n]*?
            (?:Max|LIMIT|Limit)\s*:?\s*[0-9A-Za-z]+
            """
    )

    matches = re.findall(pattern, text, flags=re.IGNORECASE | re.DOTALL | re.VERBOSE)

    if not matches:
        return "NA", "NA", target

    filtered = [m for m in matches if "run" in m.lower() and "bhav" not in m.lower()]

    if not filtered:
        return "NA", "NA", target

    block = None
    for m in reversed(filtered):
        if "adv" in m.lower():
            block = m
            break
    if block is None:
        block = filtered[-1]

    m = re.search(r"(\d{1,3})\s+\d+\s+(\d{1,3})\s+\d+(?=\s+Min)", block, re.IGNORECASE)
    if not m:
        return "NA", "NA", target

    session_yes = m.group(2)

    limit_match = re.search(r"(?:Max|LIMIT|Limit)\s*:?\s*([0-9A-Za-z]+)", block, re.IGNORECASE)
    session_limit = limit_match.group(1).strip() if limit_match else "NA"

    return session_yes, session_limit, target


def extract_session_data(text, bat_team, bat_over):
    try:
        ov = float(str(bat_over).strip())
        over = int(ov)
        over_dec = round(ov - over, 1)
    except:
        return "NA", "NA", "NA", "NA", "NA", "NA"

    # The over about to start - the "single over" market this app tracks.
    target_over = over + 1
    if target_over < 1:
        target_over = 1

    # The "mid over" market: always the ball-3 reading of whichever over is
    # currently in progress (rolls to the NEXT over's .3 once this over's own
    # ball 3 has already passed, i.e. over_dec >= 0.3).
    if over_dec < 0.3:
        target_frac_over = f"{over}.3"
    else:
        target_frac_over = f"{over + 1}.3"

    text = re.sub(r"\s+", " ", text)

    frac_yes = "NA"
    frac_limit = "NA"

    target_frac_esc = str(target_frac_over).replace(".", "\\.")

    frac_pattern = (
        r"""
        (?:Match\s*)?
        \b"""
        f"{target_frac_esc}"
        r"""\b
        \s*over\s*
        runs?(?!\s*bhav)\b
        [^\n]*?
        Min\s*:?\s*\d+
        [^\n]*?
        (?:Max|LIMIT|Limit)\s*:?\s*[0-9A-Za-z]+
        """
    )

    f_matches = re.findall(frac_pattern, text, flags=re.IGNORECASE | re.DOTALL | re.VERBOSE)

    if f_matches:
        f_filtered = [m for m in f_matches if "run" in m.lower() and "bhav" not in m.lower()]

        if f_filtered:
            f_block = None
            for m in reversed(f_filtered):
                if "adv" in m.lower():
                    f_block = m
                    break
            if f_block is None:
                f_block = f_filtered[-1]

            f_m_4 = re.search(r"(\d{1,3})\s+\d+\s+(\d{1,3})\s+\d+", f_block)
            if f_m_4:
                frac_yes = f_m_4.group(2)
            else:
                f_m_2 = re.search(r"(\d{1,3})\s+(\d{1,3})", f_block)
                if f_m_2:
                    frac_yes = f_m_2.group(2)

            f_limit_match = re.search(r"(?:Max|LIMIT|Limit)\s*:?\s*([0-9A-Za-z]+)", f_block, re.IGNORECASE)
            if f_limit_match:
                frac_limit = f_limit_match.group(1).strip()

    team_esc = re.escape(str(bat_team).strip())

    pattern = (
        r"""
            (?<!\d.)
            (?:Match\s*)?
            \b"""
        f"{target_over}"
        r"""(?:st|nd|rd|th)?
            \s*over\s*
            runs?(?!\s*bhav)\b
            [\s\-]*"""
        f"{team_esc}"
        r"""(?!\s*[12]\.)   # <--- SIRF YEH LINE ADD HUI HAI
            [^\n]*?
            Min\s*:?\s*\d+
            [^\n]*?
            (?:Max|LIMIT|Limit)\s*:?\s*[0-9A-Za-z]+
            """
    )

    matches = re.findall(pattern, text, flags=re.IGNORECASE | re.DOTALL | re.VERBOSE)

    if not matches:
        return "NA", "NA", target_over, frac_yes, frac_limit, target_frac_over

    filtered = []
    for m in matches:
        low = m.lower()
        if "run" in low and "bhav" in low:
            continue
        if "run" in low:
            filtered.append(m)

    if not filtered:
        return "NA", "NA", target_over, frac_yes, frac_limit, target_frac_over

    block = None
    for m in reversed(filtered):
        if "adv" in m.lower():
            block = m
            break
    if block is None:
        block = filtered[-1]

    m = re.search(r"(\d{1,3})\s+\d+\s+(\d{1,3})\s+\d+(?=\s+Min)", block, re.IGNORECASE)
    if not m:
        return "NA", "NA", target_over, frac_yes, frac_limit, target_frac_over

    session_yes = m.group(2)

    limit_match = re.search(r"(?:Max|LIMIT|Limit)\s*:?\s*([0-9A-Za-z]+)", block, re.IGNORECASE)
    session_limit = limit_match.group(1).strip() if limit_match else "NA"

    return session_yes, session_limit, target_over, frac_yes, frac_limit, target_frac_over
