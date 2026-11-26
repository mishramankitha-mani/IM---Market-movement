import csv
from pathlib import Path


# =========================================================
# ================= BOWLER CHART CSV =======================
# =========================================================

HEADER = [
    "batting_team",
    "batting_score",
    "batting_over",
    "session_yes",
    "session_limit",
    "session_original",
    "frac_target",       
    "frac_yes",          
    "frac_limit",        
    "frac_original",     
    "big_session_original",  
    "big_limit",             
    "run",
]


def get_last_csv_row(file_path):
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            rows = list(csv.reader(f))
            if len(rows) > 1:
                return rows[-1]
    except:
        pass
    return None


def extract_runs(score):
    try:
        return int(str(score).split("-")[0])
    except:
        return None


def save_to_chart_csv(file_path, row_data):

    file_path = Path(file_path)
    file_exists = file_path.exists()
    last_row = get_last_csv_row(file_path) if file_exists else None

    IDX_SCORE = HEADER.index("batting_score")
    IDX_OVER = HEADER.index("batting_over")

    new_score = str(row_data[IDX_SCORE])
    new_over  = str(row_data[IDX_OVER])

    # Agar over galat format mein aaye toh ignore karein
    try:
        float(new_over)
    except:
        return

    # ⭐ FIX: EXACT MATCH CHECK
    # Agar nayi row aur pichli row ke saare columns 100% same hain, tabhi return (ignore) karega.
    # Agar ek bhi value change hui (jaise NA se number, ya Big over limit change hui), toh save kar dega!
    if last_row:
        if [x.strip() for x in last_row[:-1]] == [str(x).strip() for x in row_data]:
            return

    run_value = ""
    if last_row:
        prev_runs = extract_runs(last_row[IDX_SCORE])
        curr_runs = extract_runs(new_score)
        if prev_runs is not None and curr_runs is not None:
            run_value = curr_runs - prev_runs

    row_to_write = list(row_data) + [run_value]

    with open(file_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        if not file_exists:
            writer.writerow(HEADER)
        writer.writerow(row_to_write)

    print("Saved:", row_to_write)


# =========================================================
# ================= BATSMAN CSV ============================
# =========================================================

BATSMAN_HEADER = [
    "batting_team",
    "batting_score",   
    "batting_over",
    "batsman name 1",
    "batsman session 1",
    "batsman return 1",
    "batsman name 2",
    "batsman session 2",
    "batsman return 2",
]


def get_last_batsman_row(file_path):
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            rows = list(csv.reader(f))
            if len(rows) > 1:
                return rows[-1]
    except:
        pass
    return None


def save_to_batsman_csv(file_path, row_data):

    file_path = Path(file_path)
    file_exists = file_path.exists()
    last_row = get_last_batsman_row(file_path) if file_exists else None

    TEAM = 0
    SCORE = 1
    OVER = 2

    if row_data[TEAM] == "NA" or row_data[OVER] == "NA":
        return

    try:
        float(row_data[OVER])
    except:
        return

    row_data = [str(x).strip() for x in row_data]

    # ===== Swap correction =====
    if last_row:
        prev1 = last_row[3].strip()
        prev2 = last_row[6].strip()

        curr1 = row_data[3]
        curr2 = row_data[6]

        if curr1 == prev2:
            row_data[3], row_data[6] = row_data[6], row_data[3]
            row_data[4], row_data[7] = row_data[7], row_data[4]
            row_data[5], row_data[8] = row_data[8], row_data[5]

        elif curr2 == prev1:
            row_data[3], row_data[6] = row_data[6], row_data[3]
            row_data[4], row_data[7] = row_data[7], row_data[4]
            row_data[5], row_data[8] = row_data[8], row_data[5]

    # ===== Duplicate recovery =====
    if last_row:

        curr1 = row_data[3]
        curr2 = row_data[6]

        prev1 = last_row[3].strip()
        prev2 = last_row[6].strip()

        if curr1 and curr1 == curr2:

            if curr1 == prev1:
                row_data[6] = prev2
                row_data[7] = last_row[7]
                row_data[8] = last_row[8]

            elif curr1 == prev2:
                row_data[3] = prev1
                row_data[4] = last_row[4]
                row_data[5] = last_row[5]

            else:
                row_data[3] = prev1
                row_data[4] = last_row[4]
                row_data[5] = last_row[5]
                row_data[6] = prev2
                row_data[7] = last_row[7]
                row_data[8] = last_row[8]

            print("Recovered duplicate batsman columns")

    # ===== Duplicate row protection =====
    if last_row:
        if [x.strip() for x in last_row] == row_data:
            return

    with open(file_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)

        if not file_exists:
            writer.writerow(BATSMAN_HEADER)

        writer.writerow(row_data)

    print("BATSMAN SAVED:", row_data)