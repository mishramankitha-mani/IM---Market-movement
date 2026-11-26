import pandas as pd
import matplotlib
matplotlib.use("TkAgg")

import matplotlib.pyplot as plt
from matplotlib.animation import FuncAnimation
from matplotlib.ticker import FormatStrFormatter
import os
import threading
import time
import gc

# ================= GLOBAL STATE =================
CURRENT_TEAM = None
CURRENT_INNING = 1
CURRENT_BUCKET = None
CURRENT_MILESTONE = None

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

# ================= BIG OVER MILESTONE =================
def get_milestone(over):
    try:
        o = float(over)
        if o <= 6.0: return 6.0
        elif o <= 10.0: return 10.0
        elif o <= 15.0: return 15.0
        elif o <= 20.0: return 20.0
        elif o <= 25.0: return 25.0
        elif o <= 30.0: return 30.0
        elif o <= 35.0: return 35.0
        elif o <= 40.0: return 40.0
        elif o <= 45.0: return 45.0
        elif o <= 50.0: return 50.0
        return None
    except: return None

# ================= HALF OVER BUCKET =================
def get_bucket(over):
    try:
        o = float(over)
        over_int = int(o)
        ball = int(round((o - over_int) * 10))
        if ball <= 6: return float(over_int)
        return None
    except: return None

# ================= DRAW PLOT =================
def draw_plot(ax, ax2, x, y, limit, team, inning, bucket, milestone=None): # Milestone Big over ke liye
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

    # 👇 COLOR MEMORY LOGIC (UP = RED) 👇
    colors = ["#00E5FF"]
    current_color = "#00E5FF"
    for i in range(1, len(y_vals)):
        if y_vals[i] > y_vals[i-1]:
            current_color = "#FF0000" # Increase hua toh RED
        elif y_vals[i] < y_vals[i-1]:
            current_color = "#00E5FF" # Wapas gira toh BLUE
        # Agar same raha toh pichla color hi rahega
        colors.append(current_color)

    ax.scatter([x_vals[0]], [y_vals[0]], color=colors[0], s=80, edgecolors="#FFFFFF", linewidths=0.8, zorder=5)
    for i in range(1, len(x_vals)):
        ax.plot(x_vals[i-1:i+1], y_vals[i-1:i+1], linewidth=2.5, color=colors[i], zorder=3)
        ax.scatter([x_vals[i]], [y_vals[i]], color=colors[i], s=80, edgecolors="#FFFFFF", linewidths=0.8, zorder=5)

    for i in range(len(x_vals)):
        ax.annotate(str(int(y_vals[i])), (x_vals[i], y_vals[i]), textcoords="offset points", xytext=(0, 8), ha='center', color=TEXT_COLOR, fontweight='bold', fontsize=8, zorder=6)

    if milestone:
        ax.set_ylabel(f"Big Session (Target: {int(milestone)})", fontweight="bold", color=TEXT_COLOR)
    else:
        ax.set_ylabel("Session", fontweight="bold", color=TEXT_COLOR)
        
    if len(y_vals) > 0 and milestone: ax.set_ylim(min(y_vals) - 5, max(y_vals) + 5)
    elif len(y_vals) > 0: ax.set_ylim(1, 15)

    bar_colors = ["#00FA9A"]
    for i in range(1, len(l_vals)):
        bar_colors.append("#FF007F" if l_vals[i] < l_vals[i-1] else "#00FA9A")

    ax2.bar(x_vals, l_vals, width=0.06, color=bar_colors, alpha=0.4, zorder=1)
    ax2.set_ylabel("Limit", fontweight="bold", color=TEXT_COLOR)
    ax2.yaxis.set_label_position("right")
    ax2.yaxis.tick_right()
    ax2.ticklabel_format(style='plain', axis='y')
    ax2.set_ylim(10000, 2000000)

    ax.set_xlim(bucket - 0.05, bucket + 0.55)
    ax.xaxis.set_major_formatter(FormatStrFormatter('%.1f'))
    
    if milestone:
        ax.set_title(f"BIG OVER: {team} | Over {int(bucket)+1} | Target {int(milestone)} | Inn {inning}", fontweight="bold", color="#FFAA00", pad=10)
    else:
        ax.set_title(f"{team} | Over {int(bucket)+1} | Innings {inning}", fontweight="bold", color="#FFAA00", pad=10)
        
    ax.set_xlabel("Overs", color=TEXT_COLOR)
    ax.grid(True, which="both", axis="both", color=GRID_COLOR, linestyle="-", linewidth=0.7, alpha=0.8)
    
# ================= AUTO SAVE HELPER =================
def save_bucket_graph(df, bucket_val, milestone_val, team, inning):
    global SAVE_FOLDER
    if bucket_val is None or milestone_val is None: return
    prev = df[df["bucket"] == bucket_val]
    if not prev.empty:
        fig2, axp = plt.subplots(dpi=100, figsize=(9, 5))
        fig2.patch.set_facecolor(BG_COLOR)
        axp2 = axp.twinx()
        draw_plot(axp, axp2, prev["batting_over"], prev["big_session_original"], prev["limit_num"], team, inning, bucket_val, milestone_val)
        fname = os.path.join(SAVE_FOLDER, f"{team}_inn_{inning}_Over_{int(bucket_val)+1}_Target_{int(milestone_val)}.png")
        fig2.savefig(fname, bbox_inches="tight", facecolor=fig2.get_facecolor())
        
        # MEMORY LEAK PROTECTION
        fig2.clf()
        plt.close(fig2)
        gc.collect()
        print(f"📸 BIG OVER SAVED: {fname}")

# ================= LIVE GRAPH =================
def start_live_graph(csv_path, target_folder):
    global CSV_FILE, CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, CURRENT_MILESTONE, FIRST_TEAM, WAITING_FOR_2ND_INNING, SAVE_FOLDER
    CSV_FILE = csv_path
    SAVE_FOLDER = os.path.abspath(os.path.join(target_folder, "big_over"))
    os.makedirs(SAVE_FOLDER, exist_ok=True)

    while True:
        if WAITING_FOR_2ND_INNING:
            while True:
                if os.path.exists(CSV_FILE):
                    df = safe_read_csv(CSV_FILE)
                    if not df.empty:
                        df["batting_team"] = df["batting_team"].astype(str).str.strip().str.upper()
                        df["batting_team"] = df["batting_team"].str.replace(r'\.\d+$', '', regex=True).str.strip()
                        last_team = df["batting_team"].iloc[-1]
                        if FIRST_TEAM and last_team != "NAN" and last_team != FIRST_TEAM:
                            CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, CURRENT_MILESTONE, WAITING_FOR_2ND_INNING = last_team, 2, None, None, False
                            break
                time.sleep(2)  

        fig, ax = plt.subplots(dpi=100, figsize=(7.2, 4))
        fig.patch.set_facecolor(BG_COLOR)
        ax2 = ax.twinx()
        fig.set_layout_engine(None)

        ax.clear()
        ax.set_facecolor(BG_COLOR)
        ax.set_title("⏳ Waiting for Big Over Data...", color=TEXT_COLOR)
        fig.canvas.draw_idle()

        def animate(frame):
            global CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, CURRENT_MILESTONE, FIRST_TEAM, WAITING_FOR_2ND_INNING
            if not os.path.exists(CSV_FILE): return
            df = safe_read_csv(CSV_FILE)
            if df.empty: return

            if "batting_team" in df.columns:
                df["batting_team"] = df["batting_team"].astype(str).str.strip().str.upper()
                df["batting_team"] = df["batting_team"].str.replace(r'\.\d+$', '', regex=True).str.strip()

            df["batting_over"] = pd.to_numeric(df["batting_over"], errors="coerce")
            if "big_session_original" in df.columns:
                df["big_session_original"] = pd.to_numeric(df["big_session_original"], errors="coerce")
                df["limit_num"] = df["big_limit"].apply(parse_limit)
            else: return 

            df = df.dropna(subset=["batting_over", "big_session_original", "limit_num"])
            if df.empty: return

            if FIRST_TEAM is None: FIRST_TEAM = df["batting_team"].iloc[0]
            if CURRENT_TEAM is None: CURRENT_TEAM = FIRST_TEAM

            latest_team = df["batting_team"].iloc[-1]
            if CURRENT_INNING == 1 and latest_team != "NAN" and latest_team != CURRENT_TEAM:
                team_df = df[df["batting_team"] == CURRENT_TEAM].copy()
                if not team_df.empty:
                    team_df["bucket"] = team_df["batting_over"].apply(get_bucket)
                    team_df["milestone"] = team_df["batting_over"].apply(get_milestone)
                    valid = team_df.dropna(subset=["bucket", "milestone"])
                    if not valid.empty:
                        save_bucket_graph(valid, valid["bucket"].iloc[-1], valid["milestone"].iloc[-1], CURRENT_TEAM, CURRENT_INNING)
                WAITING_FOR_2ND_INNING = True
                plt.close(fig)
                return

            df = df[df["batting_team"] == CURRENT_TEAM]
            if df.empty: return

            df = df.sort_values("batting_over").tail(60)
            df["bucket"] = df["batting_over"].apply(get_bucket)
            df["milestone"] = df["batting_over"].apply(get_milestone)
            
            valid_data = df.dropna(subset=["bucket", "milestone"])
            if valid_data.empty: return
            df = valid_data 

            bucket_now = valid_data["bucket"].iloc[-1]
            milestone_now = valid_data["milestone"].iloc[-1]
            current_over = df["batting_over"].iloc[-1]

            if CURRENT_BUCKET is None:
                CURRENT_BUCKET = bucket_now
                CURRENT_MILESTONE = milestone_now

            if current_over > MAX_OVER:
                save_bucket_graph(df, CURRENT_BUCKET, CURRENT_MILESTONE, CURRENT_TEAM, CURRENT_INNING)
                WAITING_FOR_2ND_INNING = True if CURRENT_INNING == 1 else False
                plt.close(fig) 
                return

            if bucket_now != CURRENT_BUCKET or milestone_now != CURRENT_MILESTONE:
                save_bucket_graph(df, CURRENT_BUCKET, CURRENT_MILESTONE, CURRENT_TEAM, CURRENT_INNING)
                CURRENT_BUCKET = bucket_now
                CURRENT_MILESTONE = milestone_now

            live = df[df["bucket"] == CURRENT_BUCKET]
            draw_plot(ax, ax2, live["batting_over"], live["big_session_original"], live["limit_num"], CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, CURRENT_MILESTONE)

        ani = FuncAnimation(fig, animate, interval=1000, cache_frame_data=False)
        plt.show() 
        if not WAITING_FOR_2ND_INNING: break