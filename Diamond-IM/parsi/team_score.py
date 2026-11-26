# parsing/team_score.py
"""
Batting team / score / over extraction, ported verbatim from
legacy_source/batting_extractor.py.

Keeps LAST_OVER/LAST_TEAM as module state on purpose - the innings-aware
selector below needs to remember which side and over it saw last to pick the
right score out of a page that lists both teams. A fresh process (one per
match run, same as Sky/Lotus) starts this clean each time.
"""

import re

LAST_OVER = None
LAST_TEAM = None

SCORE_PATTERNS = [
    re.compile(
        r"([A-Za-z]{2,}(?:\s[A-Za-z]{2,})*)\s+"
        r"(\d{1,3})[-/](\d{1,2})\s*"
        r"\((\d+(?:\.\d+)?)\)",
        re.IGNORECASE,
    ),
    re.compile(
        r"([A-Za-z]+(?:\s[A-Za-z]+)*)\s+"
        r"(\d{1,3})[-/](\d{1,2})\s*"
        r"\((\d+(?:\.\d+)?)\)",
        re.IGNORECASE,
    ),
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


def extract_live_batting_team(text):
    global LAST_OVER, LAST_TEAM

    text = re.sub(r"\s+", " ", text)
    matches = []

    for pattern in SCORE_PATTERNS:
        matches.extend(list(pattern.finditer(text)))

    if not matches:
        return ("NA", "NA", "NA")

    scores = []
    seen = set()

    for m in matches:
        team, runs, wkts, over = m.groups()

        try:
            ov = float(over)
            wk = int(wkts)
        except Exception:
            continue

        if ov == 0 and wk == 0:
            continue

        clean_team = clean_team_name(team)

        score_key = (clean_team, runs, wkts, ov)
        if score_key in seen:
            continue
        seen.add(score_key)

        scores.append({
            "team": clean_team,
            "runs": runs,
            "wkts": wk,
            "over": ov,
        })

    if not scores:
        return ("NA", "NA", "NA")

    live = None
    if LAST_OVER is not None:
        prev_team_data = [s for s in scores if s["team"] == LAST_TEAM]
        if prev_team_data:
            prev_wkts = prev_team_data[0]["wkts"]
            if prev_wkts >= 10:
                new = [s for s in scores if s["over"] <= 2.0]
                if new:
                    live = min(new, key=lambda x: x["over"])

        if live is None and LAST_OVER > 5.0:
            new = [s for s in scores if s["over"] <= 2.0]
            if new:
                live = min(new, key=lambda x: x["over"])

        if live is None:
            new = [s for s in scores if s["over"] < LAST_OVER]
            if new:
                live = min(new, key=lambda x: x["over"])

    if live is None:
        live = min(scores, key=lambda x: x["over"])

    LAST_OVER = live["over"]
    LAST_TEAM = live["team"]
    score_str = f"{live['runs']}-{live['wkts']}"

    return live["team"], score_str, str(live["over"])
