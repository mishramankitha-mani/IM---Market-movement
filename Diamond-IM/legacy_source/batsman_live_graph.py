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
PREV_BATSMEN = set()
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

# ================= VALUE PARSER =================
def parse_val(val):
    if pd.isna(val) or val == "NA": return 0
    s = str(val).strip().upper()
    try:
        if s.endswith("L"): return float(s[:-1]) * 100000
        if s.endswith("K"): return float(s[:-1]) * 1000
        return float(s)
    except: return 0

# ================= DATA EXTRACTOR FOR SPECIFIC BATSMAN =================
def get_batsman_data(df, target_name):
    rows = []
    for _, row in df.iterrows():
        over = row.get("batting_over")
        n1 = str(row.get("batsman name 1", "")).strip().upper()
        s1 = row.get("batsman session 1")
        r1 = row.get("batsman return 1")
        n2 = str(row.get("batsman name 2", "")).strip().upper()
        s2 = row.get("batsman session 2")
        r2 = row.get("batsman return 2")

        if n1 == target_name and pd.notna(s1):
            rows.append({"over": over, "session": s1, "return": parse_val(r1)})
        elif n2 == target_name and pd.notna(s2):
            rows.append({"over": over, "session": s2, "return": parse_val(r2)})

    df_bat = pd.DataFrame(rows)
    if not df_bat.empty:
        df_bat["over"] = pd.to_numeric(df_bat["over"], errors="coerce")
        df_bat["session"] = pd.to_numeric(df_bat["session"], errors="coerce")
        df_bat = df_bat.dropna(subset=["over", "session"])
    return df_bat

# ================= DRAW BATSMAN GRAPH =================
def draw_batsman(ax, ax_twin, df_bat, name):
    ax.clear()
    ax_twin.clear()
    ax.set_facecolor(BG_COLOR)
    ax_twin.set_facecolor("none")
    ax.figure.patch.set_facecolor(BG_COLOR)
    
    ax.spines['top'].set_visible(False)
    ax_twin.spines['top'].set_visible(False)
    for spine in ['bottom', 'left', 'right']:
        ax.spines[spine].set_color('#444455')
        ax_twin.spines[spine].set_color('#444455')

    ax.tick_params(colors=TEXT_COLOR)
    ax_twin.tick_params(colors=TEXT_COLOR)
    ax.set_zorder(10)
    
    if df_bat.empty:
        ax.set_title(f"Waiting for {name} data...", color=TEXT_COLOR)
        return

    x = df_bat["over"].to_numpy()
    y = df_bat["session"].to_numpy()
    r = df_bat["return"].to_numpy()
    threshold = y[0]

    ax.scatter([x[0]], [y[0]], color="#00FA9A", s=70, edgecolors="#FFFFFF", linewidths=0.8, zorder=5)
    for i in range(1, len(x)):
        color = "#FF0000" if y[i] < y[i-1] else "#00FA9A"
        ax.plot(x[i-1:i+1], y[i-1:i+1], linewidth=2.5, color=color, zorder=3)
        ax.scatter([x[i]], [y[i]], color=color, s=70, edgecolors="#FFFFFF", linewidths=0.8, zorder=5)

    ax.axhline(y=threshold, color='#888899', linestyle='--', alpha=0.6, label=f'Threshold ({int(threshold)})')
    ax.legend(loc="upper left", fontsize=8, facecolor=BG_COLOR, edgecolor='#444455', labelcolor=TEXT_COLOR)
    ax.set_ylabel("Session", fontweight="bold", color=TEXT_COLOR)

    bar_colors = ["#FF007F" if val > 110 else "#00FA9A" for val in r]
    ax_twin.bar(x, r, width=0.06, color=bar_colors, alpha=0.5, zorder=1)
    
    ax_twin.set_ylabel("Return", fontweight="bold", color=TEXT_COLOR)
    ax_twin.yaxis.set_label_position("right")
    ax_twin.yaxis.tick_right()
    ax_twin.set_ylim(80, 150)

    ax.set_title(f"BATSMAN: {name.upper()}", fontweight="bold", fontsize=11, color="#FFAA00", pad=10)
    ax.set_xlim(max(0, x[0]-0.2), x[-1]+0.5)
    
    import matplotlib.ticker as ticker
    def cricket_formatter(val, pos):
        o = int(val)
        b = int(round((val - o) * 10))
        if b >= 6: return f"{o+1}.0"
        return f"{o}.{b}"

    ax.xaxis.set_major_formatter(ticker.FuncFormatter(cricket_formatter))
    ax.xaxis.set_major_locator(ticker.MultipleLocator(0.2)) 
    ax.set_xlabel("Overs", color=TEXT_COLOR)
    ax.grid(True, color=GRID_COLOR, linestyle="-", linewidth=0.7, alpha=0.8)

# ================= SAVE BATSMAN GRAPH =================
def save_batsman_graph(df, team, inning, name):
    global SAVE_FOLDER
    df_bat = get_batsman_data(df, name)
    if df_bat.empty: return
    fig_save, ax_save = plt.subplots(figsize=(7.2, 4), dpi=100)
    fig_save.patch.set_facecolor(BG_COLOR)
    ax_twin_save = ax_save.twinx()
    draw_batsman(ax_save, ax_twin_save, df_bat, name)
    fname = os.path.join(SAVE_FOLDER, f"{team}_inn_{inning}_{name}.png")
    fig_save.tight_layout()
    fig_save.savefig(fname, bbox_inches="tight", facecolor=fig_save.get_facecolor())
    
    # MEMORY LEAK PROTECTION
    fig_save.clf()
    plt.close(fig_save)
    gc.collect()
    
    print(f"📸 Batsman Graph Saved (OUT/END): {fname}")

# ================= LIVE GRAPH MANAGER =================
def start_live_graph(csv_path):
    global CSV_FILE, CURRENT_TEAM, CURRENT_INNING, PREV_BATSMEN, FIRST_TEAM, WAITING_FOR_2ND_INNING, SAVE_FOLDER
    CSV_FILE = csv_path
    SAVE_FOLDER = os.path.join(os.path.dirname(CSV_FILE), "Graph")
    os.makedirs(SAVE_FOLDER, exist_ok=True)

    while True:
        if WAITING_FOR_2ND_INNING:
            while True:
                if os.path.exists(CSV_FILE):
                    df = safe_read_csv(CSV_FILE)
                    if not df.empty and "batting_team" in df.columns:
                        df["batting_team"] = df["batting_team"].astype(str).str.strip().str.upper()
                        last_team = df["batting_team"].iloc[-1]
                        if FIRST_TEAM and last_team != "NAN" and last_team != FIRST_TEAM:
                            CURRENT_TEAM, CURRENT_INNING, PREV_BATSMEN, WAITING_FOR_2ND_INNING = last_team, 2, set(), False
                            break
                time.sleep(2)  

        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(7.2, 7), dpi=100)
        fig.patch.set_facecolor(BG_COLOR)
        ax1_twin = ax1.twinx()
        ax2_twin = ax2.twinx()
        fig.tight_layout(pad=3.0)

        for ax in (ax1, ax2):
            ax.clear()
            ax.set_facecolor(BG_COLOR)
            ax.set_title("⏳ Waiting for Batsman Data...", color=TEXT_COLOR)
        fig.canvas.draw_idle()

        def animate(frame):
            global CURRENT_TEAM, CURRENT_INNING, PREV_BATSMEN, FIRST_TEAM, WAITING_FOR_2ND_INNING
            if not os.path.exists(CSV_FILE): return
            df = safe_read_csv(CSV_FILE)

            if df.empty or "batting_over" not in df.columns: return

            if "batting_team" in df.columns:
                df["batting_team"] = df["batting_team"].astype(str).str.strip().str.upper()
                if FIRST_TEAM is None: FIRST_TEAM = str(df["batting_team"].iloc[0]).strip().upper()
                if CURRENT_TEAM is None: CURRENT_TEAM = FIRST_TEAM

                latest_team = str(df["batting_team"].iloc[-1]).strip().upper()
                if CURRENT_INNING == 1 and latest_team != "NAN" and latest_team != CURRENT_TEAM:
                    team_df = df[df["batting_team"] == CURRENT_TEAM]
                    if not team_df.empty:
                        n1 = str(team_df["batsman name 1"].iloc[-1]).strip().upper()
                        n2 = str(team_df["batsman name 2"].iloc[-1]).strip().upper()
                        if n1 and n1 != "NAN": save_batsman_graph(team_df, CURRENT_TEAM, CURRENT_INNING, n1)
                        if n2 and n2 != "NAN": save_batsman_graph(team_df, CURRENT_TEAM, CURRENT_INNING, n2)
                    WAITING_FOR_2ND_INNING = True
                    plt.close(fig)
                    return
                df = df[df["batting_team"] == CURRENT_TEAM]
            if df.empty: return

            df = df.sort_values("batting_over")
            current_over = float(df["batting_over"].iloc[-1])
            n1 = str(df["batsman name 1"].iloc[-1]).strip().upper()
            n2 = str(df["batsman name 2"].iloc[-1]).strip().upper()

            current_batsmen = set()
            if n1 and n1 != "NAN": current_batsmen.add(n1)
            if n2 and n2 != "NAN": current_batsmen.add(n2)

            for b in PREV_BATSMEN:
                if b not in current_batsmen:
                    save_batsman_graph(df, CURRENT_TEAM, CURRENT_INNING, b)

            if current_over > MAX_OVER:
                for b in current_batsmen:
                    save_batsman_graph(df, CURRENT_TEAM, CURRENT_INNING, b)
                WAITING_FOR_2ND_INNING = True if CURRENT_INNING == 1 else False
                plt.close(fig) 
                return

            PREV_BATSMEN = current_batsmen

            if n1 and n1 != "NAN":
                draw_batsman(ax1, ax1_twin, get_batsman_data(df, n1), n1)
            else:
                ax1.clear()
                ax1_twin.clear()
                ax1.set_facecolor(BG_COLOR)
                ax1.set_title("Waiting for Batsman 1...", color=TEXT_COLOR)

            if n2 and n2 != "NAN":
                draw_batsman(ax2, ax2_twin, get_batsman_data(df, n2), n2)
            else:
                ax2.clear()
                ax2_twin.clear()
                ax2.set_facecolor(BG_COLOR)
                ax2.set_title("Waiting for Batsman 2...", color=TEXT_COLOR)

        ani = FuncAnimation(fig, animate, interval=1000, cache_frame_data=False)
        plt.show() 
        if not WAITING_FOR_2ND_INNING: break