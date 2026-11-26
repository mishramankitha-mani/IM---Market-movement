import re

def extract_team_and_5th_odd(text):

    try:
        up = text.upper()

        # Cut only MATCH ODDS MAIN BLOCK
        start = up.find("BACK LAY")
        end = up.find("BOOKMAKER")

        if start == -1 or end == -1:
            return "", "", "", ""

        # Remove "Back Lay" label from block
        block = text[start + len("BACK LAY"): end]

        tokens = block.split()

        teams = []
        i = 0

        while i < len(tokens):

            token = tokens[i]

            # Team name must start with Capital letter
            if re.match(r"[A-Z][A-Za-z]+", token):

                # -------- TEAM NAME BUILD --------
                name_parts = [token]
                j = i + 1

                while j < len(tokens) and not re.match(r"\d", tokens[j]):
                    name_parts.append(tokens[j])
                    j += 1

                team_name = " ".join(name_parts).strip()

                # -------- ODD LADDER BUILD --------
                nums = []
                k = j

                while k < len(tokens) and re.match(r"\d", tokens[k]):
                    nums.append(tokens[k])
                    k += 1

                # Must have at least 3 odd pairs
                if len(nums) >= 6:

                    odds_only = nums[::2]   # remove volumes

                    # YOUR REQUIRED "5th SLOT" VALUE
                    # (Diamond UI logic)
                    if len(odds_only) >= 3:
                        odd = odds_only[2]
                    else:
                        odd = odds_only[-1]

                    teams.append((team_name, odd))

                i = k
            else:
                i += 1

            # We need only 2 teams
            if len(teams) == 2:
                break

        if len(teams) < 2:
            return "", "", "", ""

        return teams[0][0], teams[0][1], teams[1][0], teams[1][1]

    except Exception as e:
        print("TEAM ODDS ERROR:", e)
        return "", "", "", ""
