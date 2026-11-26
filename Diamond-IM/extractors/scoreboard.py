# extractors/scoreboard.py
"""
Adapts Diamond's page-text parsers into the same scoreboard dict shape
Sky-IM/Lotus-IM's extractors use, so state.py can stay the same kind of state
machine as the other two projects.

Unlike Sky/Lotus (two independent JSON feeds), Diamond has ONE feed - the
rendered page - and extracting team/score/over from it (parsing/team_score.py)
carries module-level state across polls (it has to remember the last over/team
to pick the right score out of a page listing both sides). That call happens
exactly once per poll in state.py; this function is handed the result rather
than re-deriving it, so nothing here can accidentally call it a second time
and corrupt that tracking.
"""

from parsing.match_odds import extract_team_and_5th_odd


def extract_scoreboard(page_text: str, bat_team: str, bat_score: str, bat_over: str) -> dict:
    scoreboard_dict = {
        "batting_team": "N/A",
        "match_title": "N/A",
        "score": "N/A",
        "overs": "N/A",
        "current_runs": None,
        "current_wickets": None,
        "completed_overs": None,
        "team1_name": "N/A",
        "team1_odds": None,
        "team2_name": "N/A",
        "team2_odds": None,
    }

    if bat_team != "NA":
        scoreboard_dict["batting_team"] = bat_team
        scoreboard_dict["score"] = bat_score.replace("-", "/")
        try:
            runs, wkts = bat_score.split("-")
            scoreboard_dict["current_runs"] = int(runs)
            scoreboard_dict["current_wickets"] = int(wkts)
        except (ValueError, AttributeError):
            pass

    if bat_over != "NA":
        scoreboard_dict["overs"] = bat_over
        try:
            scoreboard_dict["completed_overs"] = float(bat_over)
        except (ValueError, TypeError):
            pass

    if page_text:
        t1, o1, t2, o2 = extract_team_and_5th_odd(page_text)
        if t1 and t2:
            scoreboard_dict["match_title"] = f"{t1} v {t2}"
            scoreboard_dict["team1_name"] = t1
            scoreboard_dict["team2_name"] = t2
            scoreboard_dict["team1_odds"] = _to_odds(o1)
            scoreboard_dict["team2_odds"] = _to_odds(o2)

    return scoreboard_dict


def _to_odds(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
