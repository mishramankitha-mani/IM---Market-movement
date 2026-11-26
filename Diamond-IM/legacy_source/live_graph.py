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

CSV_FILE = None
FIRST_TEAM = None
WAITING_FOR_2ND_INNING = False

MAX_OVER = 100 
SAVE_FOLDER = ""
FILE_LOCK = threading.Lock()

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
    if pd.isna(val): return None
    s = str(val).strip().upper()
    try:
        if s.endswith("L"): return float(s[:-1]) * 100000
        if s.endswith("K"): return float(s[:-1]) * 1000
        return float(s)
    except: return None

# ================= HALF OVER BUCKET =================
def get_bucket(over):
    try:
        o = float(over)
        over_int = int(o)
        ball = int(round((o - over_int) * 10))
        if ball <= 5: return float(over_int)
        return None
    except: return None

# ================= DRAW GRAPH =================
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
    
# ================= SAVE GRAPH HELPER =================
def save_bucket_graph(df, bucket_val, team, inning):
    global SAVE_FOLDER
    if bucket_val is None: return
    prev = df[df["bucket"] == bucket_val]
    if not prev.empty:
        fig2, axp = plt.subplots(dpi=100, figsize=(9, 5))
        fig2.patch.set_facecolor(BG_COLOR)
        axp2 = axp.twinx()
        draw_plot(axp, axp2, prev["batting_over"], prev["session_original"], prev["limit_num"], team, inning, bucket_val)
        fname = os.path.join(SAVE_FOLDER, f"{team}_inn_{inning}_{bucket_val:.1f}-{bucket_val+0.5:.1f}.png")
        fig2.savefig(fname, bbox_inches="tight", facecolor=fig2.get_facecolor())
        
        # MEMORY LEAK PROTECTION
        fig2.clf()
        plt.close(fig2)
        gc.collect()
        
        print(f"📸 Graph Saved: {fname}")

# ================= LIVE GRAPH =================
def start_live_graph(csv_path):
    global CSV_FILE, CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, FIRST_TEAM, WAITING_FOR_2ND_INNING, SAVE_FOLDER
    CSV_FILE = csv_path
    SAVE_FOLDER = os.path.join(os.path.dirname(CSV_FILE), "Graph")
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
                            CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, WAITING_FOR_2ND_INNING = last_team, 2, None, False
                            break
                time.sleep(2)  

        fig, ax = plt.subplots(dpi=100, figsize=(7.2, 4))
        fig.patch.set_facecolor(BG_COLOR)
        ax2 = ax.twinx()
        fig.set_layout_engine(None)

        ax.clear()
        ax.set_facecolor(BG_COLOR)
        ax.set_title("⏳ Waiting for Live Match Data...", color=TEXT_COLOR)
        fig.canvas.draw_idle()

        def animate(frame):
            global CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET, FIRST_TEAM, WAITING_FOR_2ND_INNING
            if not os.path.exists(CSV_FILE): return
            df = safe_read_csv(CSV_FILE)
            if df.empty: return

            df["batting_over"] = pd.to_numeric(df["batting_over"], errors="coerce")
            df["session_original"] = pd.to_numeric(df["session_original"], errors="coerce")
            df["limit_num"] = df["session_limit"].apply(parse_limit)
            df = df.dropna(subset=["batting_over", "session_original", "limit_num"])
            if df.empty: return

            if FIRST_TEAM is None: FIRST_TEAM = str(df["batting_team"].iloc[0]).strip().upper()
            if CURRENT_TEAM is None: CURRENT_TEAM = FIRST_TEAM

            latest_team = str(df["batting_team"].iloc[-1]).strip().upper()
            if CURRENT_INNING == 1 and latest_team != "NAN" and latest_team != CURRENT_TEAM:
                team_df = df[df["batting_team"].astype(str).str.upper() == CURRENT_TEAM].copy()
                if not team_df.empty:
                    team_df["bucket"] = team_df["batting_over"].apply(get_bucket)
                    save_bucket_graph(team_df, team_df["bucket"].iloc[-1], CURRENT_TEAM, CURRENT_INNING)
                WAITING_FOR_2ND_INNING = True
                plt.close(fig)
                return

            df = df[df["batting_team"].astype(str).str.upper() == CURRENT_TEAM]
            if df.empty: return

            df = df.sort_values("batting_over").tail(60)
            df["bucket"] = df["batting_over"].apply(get_bucket)
            bucket_now = df["bucket"].iloc[-1]
            current_over = df["batting_over"].iloc[-1]

            if bucket_now is None: return
            if CURRENT_BUCKET is None: CURRENT_BUCKET = bucket_now

            if current_over > MAX_OVER:
                save_bucket_graph(df, CURRENT_BUCKET, CURRENT_TEAM, CURRENT_INNING)
                WAITING_FOR_2ND_INNING = True if CURRENT_INNING == 1 else False
                plt.close(fig) 
                return

            if bucket_now is not None and bucket_now != CURRENT_BUCKET:
                save_bucket_graph(df, CURRENT_BUCKET, CURRENT_TEAM, CURRENT_INNING)
                CURRENT_BUCKET = bucket_now

            live = df[df["bucket"] == CURRENT_BUCKET]
            draw_plot(ax, ax2, live["batting_over"], live["session_original"], live["limit_num"], CURRENT_TEAM, CURRENT_INNING, CURRENT_BUCKET)

        ani = FuncAnimation(fig, animate, interval=1000, cache_frame_data=False)
        plt.show() 

        if not WAITING_FOR_2ND_INNING: break