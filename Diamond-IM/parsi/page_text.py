# parsing/page_text.py
"""
First-stage text extraction, ported from legacy_source/scraper.py.

Diamond has no JSON API to intercept (unlike Sky/Lotus) - the only feed is the
match page's own rendered text. This step is NOT optional filtering: every
downstream parser (team/score/over, sessions, batsmen) reads the joined
"blocks" string this produces, not the raw page body. Preserved verbatim from
the recovered original, including its regexes - only the always-on debug CSV
dump (which wrote every scrape to disk) was dropped, since this app uses the
same SQLite-backed logging every other tick already goes through.
"""

import re

SCORE_PATTERNS = [
    re.compile(r"([A-Z]{2,}(?:\s[A-Z]{2,})*)\s+(\d{1,3}[-/]\d{1,2})\s*\((\d+(?:\.\d+)?)\)", re.IGNORECASE),
    re.compile(r"([A-Z\s]{2,})\s+(\d{1,3}[-/]\d{1,2})\s*\((\d+(?:\.\d+)?)\)", re.IGNORECASE),
]


def clean_team_name(team_str):
    words = team_str.strip().split()
    if len(words) >= 2:
        if words[-1].upper() == "W":
            if len(words) >= 3 and words[-2].upper() in ["AFRICA", "ZEALAND", "LANKA"]:
                return f"{words[-3]} {words[-2]} {words[-1]}"
            else:
                return f"{words[-2]} {words[-1]}"
        else:
            if len(words) >= 2 and words[-1].upper() in ["AFRICA", "ZEALAND", "LANKA"]:
                return f"{words[-2]} {words[-1]}"
            else:
                return words[-1]
    return team_str.strip()


def extract_page_text(raw_text: str) -> str:
    """
    Reduces the full page body down to the blocks every parser actually reads:
    score lines, the Match Odds block, and the fancy-market ("NORMAL...") block.
    """
    try:
        if not raw_text or len(raw_text) < 30:
            return ""

        text = re.sub(r"\s+", " ", raw_text)

        blocks = []
        parsed = []
        seen = set()

        for pattern in SCORE_PATTERNS:
            score_matches = pattern.findall(text)
            for team, score, over in score_matches:
                try:
                    ov = float(over)
                    if "-" in score:
                        runs, wkts = score.split("-")
                    else:
                        runs, wkts = score.split("/")
                    wk = int(wkts)
                except Exception:
                    continue

                if ov == 0 and wk == 0:
                    continue

                team_clean = clean_team_name(team)

                key = (team_clean, score, ov)
                if key in seen:
                    continue
                seen.add(key)
                parsed.append((team_clean, score, ov))

        for team, score, ov in parsed:
            blocks.append(f"{team} {score} ({ov})")

        odds_block = re.search(r"MATCH[_\s]?ODDS.*?Bookmaker", text, re.IGNORECASE | re.DOTALL)
        if odds_block:
            blocks.append(odds_block.group(0).strip())

        market_block = ""
        normal_match = re.search(r"\bNORMAL\b", text, re.IGNORECASE)
        if normal_match:
            start = normal_match.start()
            end_match = re.search(r"(Over\s*By\s*Over|Ball\s*By\s*Ball|oddeven)", text[start:], re.IGNORECASE)
            if end_match:
                end = start + end_match.start()
                market_block = text[start:end]

        if market_block:
            blocks.append(market_block.strip())

        return " | ".join(blocks)

    except Exception:
        return ""
