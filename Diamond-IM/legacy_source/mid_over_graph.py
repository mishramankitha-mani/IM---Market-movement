import pandas as pd
import matplotlib
matplotlib.use("TkAgg")

import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
from matplotlib.animation import FuncAnimation 
import os
import threading
import time
import gc

# ================= GLOBAL STATE =================
CURRENT_TEAM = None
CURRENT_INNING = 1
CURRENT_BUCKET = None

CSV_FILE = None
FIRST_TEAM = None
WAITING_FOR_2ND_INNING = False
MAX_OVER = 100 
SAVE_FOLDER = ""

# ================= PREMIUM THEME COLORS =================
BG_COLOR = "#000000"
TEXT_COLOR = "#FFFFFF"
GRID_COLOR = "#2A2A35"

# ================= SAFE CSV READER =================
def safe_read_csv(file_path, retries=3):
    for _ in range(retries):
        try:
            return pd.read_csv(file_path, on_bad_lines='skip', engine='python')
        except Exception:
            time.sleep(0.2)
    return pd.DataFrame()

# ================= LIMIT PARSER =================
def parse_limit(val):
    if pd.isna(val) or val == "NA": return None
    s = str(val).strip().upper()
    try:
        if s.endswith("L"): return float(s[:-1]) * 100000
        if s.endswith("K"): return float(s[:-1]) * 1000
        return float(s)
    except: return None

def get_bucket_info(bucket_id):
    start_ball = 3 + (int(bucket_id) - 1) * 6
    end_ball = start_ball + 5
    def to_over_format(b):
        ov = b // 6
        rm = b % 6
        return f"{ov}.{rm}" if rm != 0 else f"{ov}.0"
    return f"{to_over_format(start_ball)} to {to_over_format(end_ball)}"

def get_bucket(over):
    try:
        o = float(over)
        over_int = int(o)
        ball = int(round((o - over_int) * 10))
        if ball > 5: return None 
        total_balls = (over_int * 6) + ball
        if total_balls < 3: return None 
        bucket_id = ((total_balls - 3) // 6) + 1
        return float(bucket_id)
    except: return None

def format_balls_to_over(val, pos):
    balls = int(round(val))
    ov = balls // 6
    b = balls % 6
    return f"{ov}.{b}" if b != 0 else f"{ov}.0"

# ================= DRAW PLOT =================
def draw_plot(ax, ax2, x, y, limit, team, inning, bucket):
    ax.clear()
    ax2.clear()

    ax.set_facecolor(BG_COLOR)
    ax2.set_facecolor("none")
    ax.figure.patch.set_facecolor(BG_COLOR)
    
    ax.spines['top'].set_visible(False)
    ax2.spines['top'].set_visible(False)
    for spine in ['bottom', 'left', 'right']:
        ax.spines[spine].set_color('#444455')
        ax2.spines[spine].set_color('#444455')

    ax.tick_params(colors=TEXT_COLOR)
    ax2.tick_params(colors=TEXT_COLOR)
    ax.set_zorder(2)
    ax.set_autoscale_on(False) 

    x_vals = x.to_numpy()
    y_vals = y.to_numpy()
    l_vals = limit.to_numpy()
    if len(x_vals) == 0: return

    x_balls = []
    for v in x_vals:
        o = int(v)
        b = int(round((v - o) * 10))
        x_balls.append((o * 6) + b)

    ax.scatter([x_balls[0]], [y_vals[0]], color="#00E5FF", s=100, edgecolors="#FFFFFF", linewidths=1.2, zorder=5)
    for i in range(1, len(x_balls)):
        color = "#FF0000" if y_vals[i] > y_vals[i-1] else "#00E5FF"
        ax.plot(x_balls[i-1:i+1], y_vals[i-1:i+1], linewidth=2.5, color=color, zorder=3)
        ax.scatter([x_balls[i]], [y_vals[i]], color=color, s=100, edgecolors="#FFFFFF", linewidths=1.2, zorder=5)

    ax.set_ylabel("Frac Yes", fontweight="bold", color=TEXT_COLOR)
    ax.set_ylim(1, 15) 

    bar_colors = ["#00FA9A"]
    for i in range(1, len(l_vals)):
        bar_colors.append("#FF007F" if l_vals[i] < l_vals[i-1] else "#00FA9A")

    ax2.bar(x_balls, l_vals, width=0.6, color=bar_colors, alpha=0.4, zorder=1)
    ax2.set_ylabel("Frac Limit", fontweight="bold", color=TEXT_COLOR)
    ax2.yaxis.set_label_position("right")
    ax2.yaxis.tick_right()
    ax2.ticklabel_format(style='plain', axis='y')
    ax2.set_ylim(10000, 2000000) 

    start_ball = 3 + (int(bucket) - 1) * 6
    end_ball = start_ball + 5
    ax.set_xlim(start_ball - 0.5, end_ball + 0.5)
    
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(format_balls_to_over))
    ax.xaxis.set_major_locator(ticker.MultipleLocator(1))

    title_str = get_bucket_info(bucket)
    ax.set_title(f"MID OVER: {team} | Window {title_str} | Innings {inning}", fontweight="bold", color="#FFAA00", pad=10)
    ax.set_xlabel("Overs", color=TEXT_COLOR)
    ax.grid(True, which="both", axis="both", color=GRID_COLOR, linestyle="-", linewidth=0.7, alpha=0.8)

# ================= AUTO SAVE HELPER =================
def save_bucket_graph(df, bucket_val, team, inning):
    global SAVE_FOLDER
    if bucket_val is None: return
    prev = df[df["bucket"] == bucket_val]
    if not prev.empty:
        fig2, axp = plt.subplots(dpi=100, figsize=(7.2, 4))
        fig2.patch.set_facecolor(BG_COLOR)
        axp2 = axp.twinx()
        draw_plot(axp, axp2, prev["batting_over"], prev["frac_original"], prev["frac_limit_num"], team, inning, bucket_val)
        
        title_str = get_bucket_info(bucket_val)
        safe_title = title_str.replace(" to ", "-")
        fname = os.path.join(SAVE_FOLDER, f"{team}_inn_{inning}_{safe_title}.png")
        fig2.savefig(fname, bbox_inches="tight", facecolor=fig2.get_facecolor())
        
        # MEMORY LEAK PROTECTION
        fig2.clf()
        plt.close(fig2)
        gc.collect()
        
        print(f"📸 MID OVER SAVED: {fname}")

# ================= LIVE GRAPH =================
def start_live_graph(csv_path, target_folder):
    global CSV_FILE, CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, FIRST_TEAM, WAITING_FOR_2ND_INNING, SAVE_FOLDER
    CSV_FILE = csv_path
    SAVE_FOLDER = os.path.abspath(os.path.join(target_folder, "Graph"))
    os.makedirs(SAVE_FOLDER, exist_ok=True)
    
    while True:
        if WAITING_FOR_2ND_INNING:
            while True:
                if os.path.exists(CSV_FILE):
                    df = safe_read_csv(CSV_FILE)
                    if not df.empty:
                        df["batting_team"] = df["batting_team"].astype(str).str.strip().str.upper()
                        last_team = df["batting_team"].iloc[-1]
                        if FIRST_TEAM and last_team != "NAN" and last_team != FIRST_TEAM:
                            CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET = last_team, 2, None
                            WAITING_FOR_2ND_INNING = False
                            break
                time.sleep(2)  

        fig, ax = plt.subplots(dpi=100, figsize=(3.6, 2.5))
        fig.patch.set_facecolor(BG_COLOR)
        ax2 = ax.twinx()
        fig.set_layout_engine(None)

        ax.clear()
        ax.set_facecolor(BG_COLOR)
        ax.set_title("⏳ Waiting for Mid Over Data...", color=TEXT_COLOR)
        fig.canvas.draw_idle()

        def animate(frame):
            global CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, FIRST_TEAM, WAITING_FOR_2ND_INNING
            if not os.path.exists(CSV_FILE): return
            df = safe_read_csv(CSV_FILE)
            if df.empty: return

            df["batting_over"] = pd.to_numeric(df["batting_over"], errors="coerce")
            df["frac_original"] = pd.to_numeric(df["frac_original"], errors="coerce")
            df["frac_limit_num"] = df["frac_limit"].apply(parse_limit)
            df = df.dropna(subset=["batting_over", "frac_original", "frac_limit_num"])
            if df.empty: return

            if FIRST_TEAM is None: FIRST_TEAM = str(df["batting_team"].iloc[0]).strip().upper()
            if CURRENT_TEAM is None: CURRENT_TEAM = FIRST_TEAM

            latest_team = str(df["batting_team"].iloc[-1]).strip().upper()
            if CURRENT_INNING == 1 and latest_team != "NAN" and latest_team != CURRENT_TEAM:
                team_df = df[df["batting_team"].astype(str).str.upper() == CURRENT_TEAM].copy()
                if not team_df.empty:
                    team_df["bucket"] = team_df["batting_over"].apply(get_bucket)
                    valid_team = team_df.dropna(subset=["bucket"])
                    if not valid_team.empty:
                        save_bucket_graph(valid_team, valid_team["bucket"].iloc[-1], CURRENT_TEAM, CURRENT_INNING)
                WAITING_FOR_2ND_INNING = True
                plt.close(fig)
                return

            df = df[df["batting_team"].astype(str).str.upper() == CURRENT_TEAM]
            if df.empty: return

            df = df.sort_values("batting_over").tail(60)
            df["bucket"] = df["batting_over"].apply(get_bucket)
            valid_data = df.dropna(subset=["bucket"])
            if valid_data.empty: return

            bucket_now = valid_data["bucket"].iloc[-1]
            current_over = valid_data["batting_over"].iloc[-1]

            if CURRENT_BUCKET is None: CURRENT_BUCKET = bucket_now
            if current_over > MAX_OVER:
                save_bucket_graph(df, CURRENT_BUCKET, CURRENT_TEAM, CURRENT_INNING)
                WAITING_FOR_2ND_INNING = True if CURRENT_INNING == 1 else False
                plt.close(fig) 
                return

            if bucket_now != CURRENT_BUCKET:
                save_bucket_graph(df, CURRENT_BUCKET, CURRENT_TEAM, CURRENT_INNING)
                CURRENT_BUCKET = bucket_now

            live = valid_data[valid_data["bucket"] == CURRENT_BUCKET]
            draw_plot(ax, ax2, live["batting_over"], live["frac_original"], live["frac_limit_num"], CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET)

        ani = FuncAnimation(fig, animate, interval=1000, cache_frame_data=False)
        plt.show() 
        if not WAITING_FOR_2ND_INNING: break