import re
import csv
import os
from datetime import datetime

# ================= MULTI-PATTERN SETUP =================
SCORE_PATTERNS = [
    re.compile(r"([A-Z]{2,}(?:\s[A-Z]{2,})*)\s+(\d{1,3}[-/]\d{1,2})\s*\((\d+(?:\.\d+)?)\)", re.IGNORECASE),
    re.compile(r"([A-Z\s]{2,})\s+(\d{1,3}[-/]\d{1,2})\s*\((\d+(?:\.\d+)?)\)", re.IGNORECASE)
]

# ================= CSV SETUP =================
CSV_PATH = r"DATA\scrape\scrape_full_log.csv"

if not os.path.exists(CSV_PATH):
    os.makedirs(os.path.dirname(CSV_PATH), exist_ok=True)
    with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(["timestamp", "raw_text", "final_text"])

# ⭐ SMART CLEANER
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

# ================= SCRAPER =================
async def scrape_page(page):
    try:
        raw_text = await page.inner_text("body")

# # 👇 YEH 3 LINES ADD KAREIN 👇
        # print("\n================ FULL SCRAPED TEXT ================\n")
        # print(raw_text)
        # print("\n====================================================\n")

        if not raw_text or len(raw_text) < 30:
            return ""

        text = re.sub(r"\s+", " ", raw_text)
        # print(text)

        blocks = []
        parsed = []
        seen = set()

        # Score Extraction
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
                except:
                    continue

                if ov == 0 and wk == 0:
                    continue

                # Naya Smart Cleaner Call
                team_clean = clean_team_name(team)
                
                key = (team_clean, score, ov)
                if key in seen:
                    continue
                seen.add(key)
                parsed.append((team_clean, score, ov))

        for team, score, ov in parsed:
            blocks.append(f"{team} {score} ({ov})")

        # Odds Block
        odds_block = re.search(r"MATCH[_\s]?ODDS.*?Bookmaker", text, re.IGNORECASE | re.DOTALL)
        if odds_block:
            blocks.append(odds_block.group(0).strip())

        # Market Block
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

        final_text = " | ".join(blocks)
        print(final_text)


        try:
            if datetime.now().second % 5 == 0:
                with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
                    csv.writer(f).writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text, final_text])
        except Exception as e:
            print("CSV write error:", e)

        return final_text

    except Exception as e:
        print("Scrape error:", e)
        return ""