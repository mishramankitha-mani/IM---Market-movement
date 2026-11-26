# extractors/scoreboard.py

def extract_scoreboard(score_json):
    """
    Segment 1: Scoreboard Extractor
    Extracts raw batting_team, score, overs, current_runs (int), and completed_overs (float).
    """
    scoreboard_dict = {
        "batting_team": "N/A",
        "score": "N/A",
        "overs": "N/A",
        "current_runs": None,
        "current_wickets": None,
        "completed_overs": None
    }

    if not isinstance(score_json, dict) or not score_json.get("success"):
        return scoreboard_dict

    res = score_json.get("result", {})
    if not isinstance(res, dict):
        return scoreboard_dict

    stats = res.get("stats", {})
    if not isinstance(stats, dict):
        return scoreboard_dict

    batting_info = stats.get("battingTeam", {})
    if isinstance(batting_info, dict):
        scoreboard_dict["batting_team"] = batting_info.get("name") or "N/A"

        runs = batting_info.get("score")
        wickets = batting_info.get("wickets", "0")
        if runs not in [None, ""]:
            scoreboard_dict["score"] = f"{runs}/{wickets}"
            try:
                scoreboard_dict["current_runs"] = int(runs)
                scoreboard_dict["current_wickets"] = int(wickets)
            except ValueError:
                pass

        raw_overs = str(batting_info.get("overs", ""))
        if raw_overs:
            clean_overs = raw_overs.replace(",", ".")
            scoreboard_dict["overs"] = clean_overs
            try:
                scoreboard_dict["completed_overs"] = float(clean_overs)
            except ValueError:
                pass

    return scoreboard_dict
