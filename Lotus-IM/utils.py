# utils.py

import json
import csv
import re
import os
import sys
import glob

def bundled_chrome_exe_path() -> str:
    """
    Full path to the Chromium a frozen build uses.

    Not bundled inside this exe's own _internal/ - shared with SkyIM at the
    distribution root (SkyIM/, DAOps/, Hub/, browser/ as sibling folders),
    so the ~400-700MB browser ships once instead of once per exe.

    Playwright's own browser folder is version-named (chromium-<build>/
    chrome-win64/chrome.exe) and that build number changes across Playwright
    upgrades, so this globs for it rather than hardcoding one.
    """
    browser_root = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "browser")
    matches = glob.glob(os.path.join(browser_root, "chromium-*", "chrome-win64", "chrome.exe"))
    if not matches:
        raise RuntimeError(f"Shared Chromium not found under {browser_root}")
    return matches[0]

def write_chart_image(fig, path):
    """
    Renders a Plotly figure to PNG.

    A packaged build can't assume a teammate's machine has Chrome installed,
    or internet for kaleido's own fallback download - so a frozen build
    routes through kaleido directly with an explicit path to the Chromium
    bundled alongside the exe (the same browser Playwright uses for
    scraping - confirmed working as a drop-in for chart rendering too, so
    only one browser needs bundling instead of two). Dev-mode behaviour is
    unchanged: kaleido's own auto-discovery (system Chrome / its own cached
    download) keeps working exactly as before.
    """
    if getattr(sys, "frozen", False):
        import kaleido
        kaleido.write_fig_sync(fig, path=path, kopts={"path": bundled_chrome_exe_path()})
    else:
        fig.write_image(path)

def extract_event_id(user_input):
    """Extracts the numerical Event ID from Lotusbook/Exchange URLs or raw input."""
    user_input = user_input.strip()
    match = re.search(r'(?:4/|4-)?(\d{7,10})', user_input)
    if match:
        return match.group(1)
    elif user_input.isdigit():
        return user_input
    return None

def sanitize_filename(name):
    """Cleans match name to create a valid filename."""
    return re.sub(r'[\\/*?:"<>|]', "_", str(name)).strip()

def save_raw_json(data, filename):
    """Saves raw unparsed API JSON response directly to a file."""
    filepath = sanitize_filename(filename)
    if not filepath.endswith(".json"):
        filepath += ".json"

    with open(filepath, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)

def save_to_match_json(match_name, row_dict):
    """
    Appends structured snapshot entries into a match-named JSON list file.
    Output: [Match Name].json
    """
    filename = f"{sanitize_filename(match_name)}.json"
    
    existing_data = []
    if os.path.exists(filename) and os.path.getsize(filename) > 0:
        try:
            with open(filename, "r", encoding="utf-8") as f:
                existing_data = json.load(f)
                if not isinstance(existing_data, list):
                    existing_data = [existing_data]
        except json.JSONDecodeError:
            existing_data = []

    existing_data.append(row_dict)

    with open(filename, "w", encoding="utf-8") as f:
        json.dump(existing_data, f, indent=4, ensure_ascii=False)

def save_to_match_csv(filename, row_dict):
    """
    Appends one Segment 1+2+3 snapshot row into filename (a full path -
    Full_Match_Summary.csv inside the match's own archive folder, sitting
    outside every market folder). Previously derived a bare relative
    filename from the match name, which wrote into whatever the process's
    working directory happened to be rather than into the match's archive
    folder at all.
    """
    file_exists = os.path.exists(filename) and os.path.getsize(filename) > 0

    if not file_exists:
        headers = list(row_dict.keys())
        with open(filename, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=headers)
            writer.writeheader()
            writer.writerow(row_dict)
    else:
        with open(filename, mode="r", encoding="utf-8") as f:
            reader = csv.reader(f)
            existing_headers = next(reader, [])

        new_columns = [col for col in row_dict.keys() if col not in existing_headers]
        
        if new_columns:
            all_headers = existing_headers + new_columns
            with open(filename, mode="r", encoding="utf-8") as f:
                existing_data = list(csv.DictReader(f))
            
            with open(filename, mode="w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=all_headers)
                writer.writeheader()
                writer.writerows(existing_data)
                writer.writerow(row_dict)
        else:
            with open(filename, mode="a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=existing_headers, extrasaction="ignore")
                writer.writerow(row_dict)