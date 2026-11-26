import multiprocessing
import os
import sys
import customtkinter as ctk
from tkinter import filedialog
from pathlib import Path
from PIL import Image

import asyncio
import csv
import traceback
import threading
from datetime import datetime

from scraper import scrape_page
from batting_extractor import extract_live_batting_team
from session_extractor import extract_session_data, extract_big_session
from playwright.async_api import async_playwright
from config import SCRAPE_INTERVAL, RAM_BUFFER_SIZE
from utils import internet_connected, check_expiry
from login import login, ensure_logged_in
from odds_extractor import extract_team_and_5th_odd
from chart_csv_writer import save_to_chart_csv, save_to_batsman_csv
from batsman_extractor import extract_batsmen
from text_cleaner import clean_raw_text

from live_graph import start_live_graph as start_bowler_graph
from batsman_live_graph import start_live_graph as start_batsman_graph
from mid_over_graph import start_live_graph as start_mid_over_graph
from big_over_session_graph import start_live_graph as start_big_over_graph

# ==========================================
# 1. PREMIUM GUI APPLICATION CLASS
# ==========================================
ctk.set_appearance_mode("dark")  
ctk.set_default_color_theme("dark-blue")

class MatchScraperGUI(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("Match Scraper Pro")
        
        # Window size thodi badi aur professional ki hai
        window_width = 500
        window_height = 550
        
        # Screen ke center me open karne ka logic
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        x_cordinate = int((screen_width/2) - (window_width/2))
        y_cordinate = int((screen_height/2) - (window_height/2))
        self.geometry(f"{window_width}x{window_height}+{x_cordinate}+{y_cordinate}")
        self.resizable(False, False)
        
        # TASKBAR ICON SETTING
        icon_path = Path("icon.ico")
        if icon_path.exists():
            self.iconbitmap(str(icon_path))

        self.start_clicked = False
        
        # Data store variables
        self.user_val = ""
        self.pass_val = ""
        self.url_val = ""
        self.loc_val = ""
        self.proj_val = ""

        # Main Background Color (Premium dark)
        self.configure(fg_color="#0D0D12")

        # ================= HEADER SECTION (Logo & Title) =================
        self.header_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.header_frame.pack(pady=(20, 10), fill="x")

        # LOGO SETTING 
        logo_path = Path("logo.png")
        if logo_path.exists():
            logo_img = ctk.CTkImage(Image.open(logo_path), size=(60, 60))
            self.logo_label = ctk.CTkLabel(self.header_frame, image=logo_img, text="")
            self.logo_label.pack(pady=(0, 10))

        self.title_label = ctk.CTkLabel(
            self.header_frame, 
            text="MATCH SCRAPER PRO", 
            font=("Segoe UI Black", 22), 
            text_color="#00E5FF" 
        )
        self.title_label.pack()
        
        self.subtitle_label = ctk.CTkLabel(
            self.header_frame, 
            text="Enterprise Live Data Extractor", 
            font=("Segoe UI", 12), 
            text_color="#888899"
        )
        self.subtitle_label.pack()

        # ================= FORM SECTION (Inputs) =================
        self.form_frame = ctk.CTkFrame(self, fg_color="#15151E", corner_radius=15, border_width=1, border_color="#2A2A35")
        self.form_frame.pack(padx=25, pady=10, fill="both", expand=True)

        font_label = ("Segoe UI", 13, "bold")
        entry_bg = "#1E1E28"

        self.lbl_user = ctk.CTkLabel(self.form_frame, text="Username", font=font_label, text_color="#FFFFFF")
        self.lbl_user.grid(row=0, column=0, pady=(20, 5), padx=(20, 10), sticky="w")
        self.ent_user = ctk.CTkEntry(self.form_frame, width=250, height=35, fg_color=entry_bg, border_color="#333344")
        self.ent_user.grid(row=0, column=1, pady=(20, 5), padx=(0, 20), sticky="w")

        self.lbl_pass = ctk.CTkLabel(self.form_frame, text="Password", font=font_label, text_color="#FFFFFF")
        self.lbl_pass.grid(row=1, column=0, pady=10, padx=(20, 10), sticky="w")
        self.ent_pass = ctk.CTkEntry(self.form_frame, width=250, height=35, show="*", fg_color=entry_bg, border_color="#333344")
        self.ent_pass.grid(row=1, column=1, pady=10, padx=(0, 20), sticky="w")

        self.lbl_url = ctk.CTkLabel(self.form_frame, text="Game URL", font=font_label, text_color="#FFFFFF")
        self.lbl_url.grid(row=2, column=0, pady=10, padx=(20, 10), sticky="w")
        self.ent_url = ctk.CTkEntry(self.form_frame, width=250, height=35, fg_color=entry_bg, border_color="#333344")
        self.ent_url.grid(row=2, column=1, pady=10, padx=(0, 20), sticky="w")

        self.lbl_loc = ctk.CTkLabel(self.form_frame, text="Save Data To", font=font_label, text_color="#FFFFFF")
        self.lbl_loc.grid(row=3, column=0, pady=10, padx=(20, 10), sticky="w")
        
        loc_frame = ctk.CTkFrame(self.form_frame, fg_color="transparent")
        loc_frame.grid(row=3, column=1, pady=10, padx=(0, 20), sticky="w")
        
        self.ent_loc = ctk.CTkEntry(loc_frame, width=155, height=35, fg_color=entry_bg, border_color="#333344")
        self.ent_loc.pack(side="left", padx=(0, 5))
        
        self.btn_browse = ctk.CTkButton(
            loc_frame, 
            text="📂 Browse", 
            width=90, 
            height=35,
            fg_color="#2A2A35", 
            hover_color="#3A3A4A",
            command=self.browse_folder
        )
        self.btn_browse.pack(side="left")

        self.lbl_proj = ctk.CTkLabel(self.form_frame, text="Project Name", font=font_label, text_color="#FFFFFF")
        self.lbl_proj.grid(row=4, column=0, pady=(10, 20), padx=(20, 10), sticky="w")
        self.ent_proj = ctk.CTkEntry(self.form_frame, width=250, height=35, fg_color=entry_bg, border_color="#333344")
        self.ent_proj.grid(row=4, column=1, pady=(10, 20), padx=(0, 20), sticky="w")

        default_dir = str(Path.cwd() / "DATA")
        self.ent_loc.insert(0, default_dir)

        # ================= ACTION SECTION (Button) =================
        self.action_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.action_frame.pack(pady=(5, 20), fill="x")

        self.btn_start = ctk.CTkButton(
            self.action_frame, 
            text="🚀 START SCRAPING ENGINE", 
            font=("Segoe UI Black", 14), 
            height=45,
            width=300,
            fg_color="#00E5FF",      
            text_color="#0D0D12",    
            hover_color="#00C4DB",
            corner_radius=8,
            command=self.start_process
        )
        self.btn_start.pack()
        
        self.error_label = ctk.CTkLabel(self.action_frame, text="", text_color="#FF3366", font=("Segoe UI", 12))
        self.error_label.pack(pady=(5, 0))

    def browse_folder(self):
        folder_selected = filedialog.askdirectory()
        if folder_selected:
            self.ent_loc.delete(0, 'end')
            self.ent_loc.insert(0, folder_selected)

    def start_process(self):
        if not all([self.ent_user.get(), self.ent_pass.get(), self.ent_url.get(), self.ent_loc.get(), self.ent_proj.get()]):
            self.error_label.configure(text="⚠️ Please fill all required fields before starting.")
            return

        self.user_val = self.ent_user.get().strip()
        self.pass_val = self.ent_pass.get().strip()
        self.url_val = self.ent_url.get().strip()
        self.loc_val = self.ent_loc.get().strip()
        self.proj_val = self.ent_proj.get().strip()

        self.start_clicked = True
        self.destroy() 

# ==========================================
# 2. MAIN PROGRAM EXECUTION
# ==========================================
if __name__ == "__main__":
    multiprocessing.freeze_support()

    app = MatchScraperGUI()
    app.mainloop()

    if not app.start_clicked:
        print("Program closed by user.")
        sys.exit(0)

    gui_user = app.user_val
    gui_pass = app.pass_val
    gui_url = app.url_val
    gui_loc = app.loc_val
    gui_proj = app.proj_val

    print("GUI DATA RECEIVED ✅")

    check_expiry()

    TEAM1_COL = ""
    TEAM2_COL = ""
    HEADER_DONE = False

    PREV_B1_DATA = ("", "", "")
    PREV_B2_DATA = ("", "", "")

    RAM_BUFFER = []
    BUFFER_LOCK = threading.Lock()

    bat_team_prev = "NA"
    bat_score_prev = "NA"
    bat_over_prev = "NA"

    PROJECT_DIR = Path(gui_loc) / gui_proj
    PROJECT_DIR.mkdir(parents=True, exist_ok=True)
    
    OUTPUT_FILE = PROJECT_DIR / f"{gui_proj}_full_log.csv"

    bowler_dir = PROJECT_DIR / "bowler"
    bowler_dir.mkdir(parents=True, exist_ok=True)
    CHART_FILE_1 = bowler_dir / f"{gui_proj}_bowler.csv"

    batsman_dir = PROJECT_DIR / "batsman"
    batsman_dir.mkdir(parents=True, exist_ok=True)
    CHART_FILE_BATSMAN = batsman_dir / f"{gui_proj}_batsman.csv"

    mid_over_dir = PROJECT_DIR / "mid_over"
    mid_over_dir.mkdir(parents=True, exist_ok=True)

    async def save_buffer_to_csv():
        global RAM_BUFFER, HEADER_DONE
        with BUFFER_LOCK:
            if not RAM_BUFFER:
                return
            rows = RAM_BUFFER[:]
            RAM_BUFFER.clear()

        file_exists = OUTPUT_FILE.exists()

        with open(OUTPUT_FILE, "a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if not file_exists and not HEADER_DONE:
                writer.writerow([
                    "timestamp", TEAM1_COL, TEAM2_COL, "batting_team", "batting_score",
                    "batting_over", "session_yes", "session_limit", "session_original",
                    "frac_target", "frac_yes", "frac_limit", "frac_original",
                    "big_session_original", "big_limit", 
                    "batsman name 1", "batsman session 1", "batsman return 1",
                    "batsman name 2", "batsman session 2", "batsman return 2"
                ])
                HEADER_DONE = True
            writer.writerows(rows)
        print("RAM BUFFER → CSV SAVED ✅")

    async def scraper_main(username, password):
        global TEAM1_COL, TEAM2_COL
        global PREV_B1_DATA, PREV_B2_DATA
        global bat_team_prev, bat_score_prev, bat_over_prev

        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=False,
                channel="chrome",
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--disable-extensions",
                    "--disable-gpu",
                    "--no-sandbox"
                ]
            )
            context = await browser.new_context(
                viewport={"width": 1366, "height": 768},
                java_script_enabled=True
            )
            page = await context.new_page()

            await login(page, username, password)
            await asyncio.sleep(SCRAPE_INTERVAL)
            
            await page.goto(gui_url, timeout=0, wait_until="domcontentloaded")

            print("LOGIN SUCCESS — SCRAPING STARTED ✅")

            while True:
                try:
                    if not internet_connected():
                        print("Internet lost...")
                        while not internet_connected():
                            await asyncio.sleep(5)
                        print("Internet restored")

                    await ensure_logged_in(page, username, password)
                    text = await scrape_page(page)

                    t1, o1, t2, o2 = extract_team_and_5th_odd(text)
                    if TEAM1_COL == "" and t1 and t2:
                        TEAM1_COL = t1
                        TEAM2_COL = t2

                    bat_team, bat_score, bat_over = extract_live_batting_team(text)
                    if bat_team == "NA":
                        bat_team, bat_score, bat_over = (bat_team_prev, bat_score_prev, bat_over_prev)
                    else:
                        bat_team_prev = bat_team
                        bat_score_prev = bat_score
                        bat_over_prev = bat_over

                    clean_text = clean_raw_text(text, bat_team)
                    
                    session_yes, session_limit, _, frac_yes, frac_limit, frac_target = extract_session_data(clean_text, bat_team, bat_over)

                    if session_yes == "NA" and frac_yes == "NA":
                        session_yes, session_limit, _, frac_yes, frac_limit, frac_target = extract_session_data(text, bat_team, bat_over)

                    session_original = "NA"
                    frac_original = "NA"
                    try:
                        if "-" in bat_score:
                            runs_now = int(bat_score.split("-")[0])
                            if session_yes != "NA":
                                session_original = int(float(session_yes)) - runs_now
                            if frac_yes != "NA":
                                frac_original = int(float(frac_yes)) - runs_now
                    except:
                        pass

                    big_yes, big_limit_val, big_target = extract_big_session(clean_text, bat_team, bat_over)
                    if big_yes == "NA":
                        big_yes, big_limit_val, big_target = extract_big_session(text, bat_team, bat_over)

                    big_original = "NA"
                    try:
                        if "-" in bat_score:
                            runs_now = int(bat_score.split("-")[0])
                            if big_yes != "NA":
                                big_original = int(float(big_yes)) - runs_now
                    except:
                        pass

                    b1 = extract_batsmen(text)
                    b1_name, b1_session, b1_return, b2_name, b2_session, b2_return = b1

                    if not b1_name:
                        b1_name, b1_session, b1_return = PREV_B1_DATA
                    if not b2_name:
                        b2_name, b2_session, b2_return = PREV_B2_DATA

                    PREV_B1_DATA = (b1_name, b1_session, b1_return)
                    PREV_B2_DATA = (b2_name, b2_session, b2_return)

                    # if o1 == "" and o2 == "":
                    #     await asyncio.sleep(SCRAPE_INTERVAL)
                    #     continue

                    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    
                    row = [
                        timestamp, o1, o2, bat_team, bat_score, bat_over,
                        session_yes, session_limit, session_original,
                        frac_target, frac_yes, frac_limit, frac_original,
                        big_original, big_limit_val,  
                        b1_name, b1_session, b1_return, b2_name, b2_session, b2_return
                    ]

                    with BUFFER_LOCK:
                        RAM_BUFFER.append(row)

                    save_to_chart_csv(
                        CHART_FILE_1,
                        [bat_team, bat_score, bat_over, session_yes, session_limit, session_original, frac_target, frac_yes, frac_limit, frac_original, big_original, big_limit_val]
                    )
                    save_to_batsman_csv(
                        CHART_FILE_BATSMAN,
                        [bat_team, bat_score, bat_over, b1_name, b1_session, b1_return, b2_name, b2_session, b2_return]
                    )

                    if len(RAM_BUFFER) >= RAM_BUFFER_SIZE:
                        await save_buffer_to_csv()

                    await asyncio.sleep(SCRAPE_INTERVAL)

                except Exception:
                    traceback.print_exc()
                    await asyncio.sleep(3)

    print("PROGRAM STARTED ✅")

    threading.Thread(
        target=lambda: asyncio.run(scraper_main(gui_user, gui_pass)),
        daemon=True
    ).start()
    print("SCRAPER THREAD STARTED ✅")
    
    batsman_process = multiprocessing.Process(
        target=start_batsman_graph, 
        args=(str(CHART_FILE_BATSMAN),)
    )
    batsman_process.start()
    print("BATSMAN LIVE GRAPH STARTED ✅")

    mid_over_process = multiprocessing.Process(
        target=start_mid_over_graph, 
        args=(str(CHART_FILE_1), str(mid_over_dir))
    )
    mid_over_process.start()
    print("MID OVER LIVE GRAPH STARTED ✅")

    big_over_process = multiprocessing.Process(
        target=start_big_over_graph, 
        args=(str(CHART_FILE_1), str(PROJECT_DIR)) 
    )
    big_over_process.start()
    print("BIG OVER LIVE GRAPH STARTED ✅")

    import atexit
    import gc

    # Ye function software band hone par RAM aur CPU clear karega
    def cleanup_processes():
        print("Cleaning up background processes...")
        try:
            if batsman_process.is_alive(): batsman_process.terminate()
            if mid_over_process.is_alive(): mid_over_process.terminate()
            if big_over_process.is_alive(): big_over_process.terminate()
            gc.collect()
            print("All processes closed cleanly! ✅")
        except Exception as e:
            print("Cleanup Error:", e)

    atexit.register(cleanup_processes)

    print("BOWLER LIVE GRAPH STARTED ✅")
    # Main thread ko rokne aur GUI kill catch karne ke liye SIRF EK BAAR call karein
    start_bowler_graph(str(CHART_FILE_1))