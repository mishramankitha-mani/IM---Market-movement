from pathlib import Path

# ================= CONFIGURATION =================

SITE_URL = "https://diamondexch99.com/"

SCRAPE_INTERVAL = 5
RAM_BUFFER_SIZE = 1

DATA_DIR = Path("DATA")
DATA_DIR.mkdir(exist_ok=True)