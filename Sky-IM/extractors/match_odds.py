# extractors/match_odds.py
"""
Turns a raw queryFullMarkets payload into the two teams' current Back price
for the MATCH_ODDS market - Sky's counterpart to Lotus's extractors/match_odds.py.

availableToBack[0] is the feed's own best/current back price (already sorted
best-first) - the same field Lotus reads. availableToLay is deliberately never
touched here.

queryFullMarkets also answers for other market types (Bookmaker, etc.), so a
response that isn't a MATCH_ODDS market at all says nothing about whether
Match Odds itself is still open - the caller must ignore it and hold whatever
it already has. Returning None (rather than the blank dict) is what signals
"not applicable, don't touch state" apart from "applicable, but currently
blank" - which the caller DOES apply, actively reverting the board to N/A.
"""

_DRAW_NAMES = {"the draw", "draw"}

# From a live sample: the open MATCH_ODDS market carried status 1, a
# suspended/closed Bookmaker market in the same payload carried status 2.
_STATUS_OPEN = 1


def extract_match_odds(data: dict) -> dict | None:
    if not isinstance(data, dict):
        return None

    market = data.get("market", {})
    if market.get("marketType") != "MATCH_ODDS":
        return None

    result = {
        "team1_name": "N/A", "team1_odds": None,
        "team2_name": "N/A", "team2_odds": None,
    }

    if market.get("status") != _STATUS_OPEN:
        return result

    selections = market.get("selections", [])
    if not isinstance(selections, list):
        return result

    teams = []
    for selection in sorted(selections, key=lambda s: s.get("sortPriority", 0)):
        name = selection.get("runnerName")
        if not name or name.strip().lower() in _DRAW_NAMES:
            continue
        back = selection.get("availableToBack") or []
        price = back[0].get("price") if back else None
        teams.append((name, price))
        if len(teams) == 2:
            break

    if len(teams) >= 1:
        result["team1_name"], result["team1_odds"] = teams[0]
    if len(teams) >= 2:
        result["team2_name"], result["team2_odds"] = teams[1]

    return result
