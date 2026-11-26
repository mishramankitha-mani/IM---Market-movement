# extractors/scoreboard.py


def format_overs(value):
    """
    Normalises an overs reading to a single canonical "<over>.<ball>" form.

    The two score feeds spell the same moment differently - get_scorecard sends
    17 or 17.0, match_timelinedelta builds "17.0" - and a category axis treats
    "17" and "17.0" as two separate balls, which split one over across two
    columns on the board. Returns (overs_str, completed_overs) or (None, None).
    """
    if value is None:
        return None, None
    try:
        as_float = float(value)
    except (TypeError, ValueError):
        return None, None
    if as_float < 0:
        return None, None

    over = int(as_float)
    ball = int(round((as_float - over) * 10))
    if ball >= 6:            # 17.6 is not a legal reading; it is 18.0
        over, ball = over + 1, 0
    return f"{over}.{ball}", float(f"{over}.{ball}")


def _set_overs(scoreboard_dict: dict, value) -> None:
    overs_str, completed = format_overs(value)
    if overs_str is not None:
        scoreboard_dict["overs"] = overs_str
        scoreboard_dict["completed_overs"] = completed


def _from_get_scorecard(data: dict, scoreboard_dict: dict) -> dict:
    score = data.get("score", {})
    if not score:
        return scoreboard_dict

    current_inn_num = score.get("currentInningsNumber")
    innings_list = score.get("innings", [])
    inn_data = next((i for i in innings_list if i.get("inningsNumber") == current_inn_num), None)
    if inn_data is None and innings_list:
        inn_data = innings_list[-1]

    if not inn_data:
        return scoreboard_dict

    scoreboard_dict["batting_team"] = inn_data.get("teamName", "N/A")
    scoreboard_dict["match_title"] = score.get("matchTitle", "N/A")
    if current_inn_num:
        try:
            scoreboard_dict["innings"] = int(current_inn_num)
        except (ValueError, TypeError):
            pass
    runs = inn_data.get("runs", 0)
    wickets = inn_data.get("wickets", 0)
    scoreboard_dict["current_runs"] = int(runs)
    scoreboard_dict["current_wickets"] = int(wickets)
    scoreboard_dict["score"] = f"{runs}/{wickets}"

    _set_overs(scoreboard_dict, inn_data.get("overs"))

    batsmen = inn_data.get("batsmen", [])
    active_batsmen = [b for b in batsmen if b.get("active")]
    striker = next((b for b in active_batsmen if b.get("onStrike")), None)
    non_striker = next((b for b in active_batsmen if not b.get("onStrike")), None)
    if striker:
        scoreboard_dict["striker_name"] = striker.get("batsmanName", "N/A")
    if non_striker:
        scoreboard_dict["non_striker_name"] = non_striker.get("batsmanName", "N/A")

    bowlers = inn_data.get("bowlers", [])
    active_bowler = next((b for b in bowlers if b.get("isActiveBowler")), None)
    if active_bowler:
        scoreboard_dict["bowler_name"] = active_bowler.get("bowlerName", "N/A")

    return scoreboard_dict


def _from_match_timelinedelta(data: dict, scoreboard_dict: dict) -> dict:
    match_info = data.get("match", {})
    events = data.get("events", [])
    if not match_info:
        return scoreboard_dict

    res_info = match_info.get("resultinfo", {}).get("innings", {})
    curr_inn_key = str(match_info.get("inning", "1"))
    inn_data = res_info.get(curr_inn_key, {})

    if inn_data:
        team_type = inn_data.get("team")
        teams = match_info.get("teams", {})
        batting_team_obj = teams.get(team_type, {}) if team_type else {}
        scoreboard_dict["batting_team"] = batting_team_obj.get("name", "N/A")
        if curr_inn_key.isdigit():
            scoreboard_dict["innings"] = int(curr_inn_key)

        home_name = teams.get("home", {}).get("name")
        away_name = teams.get("away", {}).get("name")
        if home_name and away_name:
            scoreboard_dict["match_title"] = f"{home_name} v {away_name}"

        runs = inn_data.get("runs", 0)
        wickets = inn_data.get("wickets", 0)
        scoreboard_dict["current_runs"] = int(runs)
        scoreboard_dict["current_wickets"] = int(wickets)
        scoreboard_dict["score"] = f"{runs}/{wickets}"

        if inn_data.get("overs") is not None:
            _set_overs(scoreboard_dict, inn_data.get("overs"))

    if scoreboard_dict.get("completed_overs") is None:
        over_num = match_info.get("over") or 0
        ball_num = match_info.get("ball") or 0
        if over_num > 0 or ball_num > 0:
            _set_overs(scoreboard_dict, f"{over_num}.{ball_num}")

    if events and isinstance(events, list):
        latest_event = events[-1]
        batting = latest_event.get("batting", {})
        bowling = latest_event.get("bowling", {})

        striker = batting.get("striker", {})
        non_striker = batting.get("nonStriker", {})
        bowler = bowling.get("bowler", {})

        if striker.get("name"):
            scoreboard_dict["striker_name"] = striker["name"]
        if non_striker.get("name"):
            scoreboard_dict["non_striker_name"] = non_striker["name"]
        if bowler.get("name"):
            scoreboard_dict["bowler_name"] = bowler["name"]

    return scoreboard_dict


def extract_scoreboard(score_json: dict) -> dict:
    scoreboard_dict = {
        "batting_team": "N/A",
        "match_title": "N/A",
        "score": "N/A",
        "overs": "N/A",
        "current_runs": None,
        "current_wickets": None,
        "completed_overs": None,
        "striker_name": "N/A",
        "non_striker_name": "N/A",
        "bowler_name": "N/A",
        # Which feed produced this reading. The two feeds disagree by a full
        # over on a live match, so the state layer needs to tell them apart
        # instead of letting whichever arrived last win.
        "source": None,
    }

    if not isinstance(score_json, dict):
        return scoreboard_dict

    docs = score_json.get("doc", [])
    if not docs or not isinstance(docs, list):
        return scoreboard_dict

    doc_entry = docs[0]
    event_type = doc_entry.get("event")
    data = doc_entry.get("data", {})

    if event_type == "get_scorecard":
        scoreboard_dict["source"] = "get_scorecard"
        return _from_get_scorecard(data, scoreboard_dict)
    elif event_type == "match_timelinedelta":
        scoreboard_dict["source"] = "match_timelinedelta"
        return _from_match_timelinedelta(data, scoreboard_dict)

    return scoreboard_dict
