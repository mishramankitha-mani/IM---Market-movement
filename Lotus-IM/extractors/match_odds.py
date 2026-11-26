# extractors/match_odds.py

def extract_match_odds(markets):
    """
    Segment 2: Match Odds Extractor
    Extracts team names as column headers and their Back prices.
    Ignores Bookmaker markets.
    """
    odds_dict = {}

    if not isinstance(markets, list):
        return odds_dict

    for market in markets:
        if not isinstance(market, dict):
            continue

        market_name = str(market.get("name", "")).strip().lower()

        # Target only Match Odds or Winner markets
        if market_name in ["match odds", "winner", "winner (incl. super over)"]:
            runners = market.get("runners", [])
            if isinstance(runners, list):
                for runner in runners:
                    if isinstance(runner, dict):
                        team_name = str(runner.get("name", "")).strip()
                        back_list = runner.get("back", [])
                        back_price = ""
                        if isinstance(back_list, list) and len(back_list) > 0:
                            back_price = back_list[0].get("price", "")
                        
                        if team_name:
                            odds_dict[team_name] = back_price

    return odds_dict