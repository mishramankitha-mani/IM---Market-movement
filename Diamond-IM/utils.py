# utils.py

import glob
import hashlib
import os
import re
import sys

from config import ARCHIVE_ROOT


def bundled_chrome_exe_path() -> str:
    """Full path to the Chromium a frozen build uses - shared with the other
    packaged bookmakers at the distribution root, same layout as Sky-IM."""
    browser_root = os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "browser")
    matches = glob.glob(os.path.join(browser_root, "chromium-*", "chrome-win64", "chrome.exe"))
    if not matches:
        raise RuntimeError(f"Shared Chromium not found under {browser_root}")
    return matches[0]


def write_chart_image(fig, path):
    if getattr(sys, "frozen", False):
        import kaleido
        kaleido.write_fig_sync(fig, path=path, kopts={"path": bundled_chrome_exe_path()})
    else:
        fig.write_image(path)


_EVENT_ID_RE = re.compile(r"(?<!\d)(\d{7,10})(?!\d)")
_ANY_DIGITS_RE = re.compile(r"(\d{4,})")
_UNSAFE_PATH_RE = re.compile(r'[\\/*?:"<>|]')


def normalize_url(url: str) -> str:
    """Repairs common copy-paste damage (dropped leading chars, stray whitespace)."""
    url = (url or "").strip()
    if url.startswith("ttps://") or url.startswith("ttp://"):
        url = "h" + url
    elif url and not url.lower().startswith("http"):
        url = "https://" + url.lstrip("/")
    return url


def extract_event_id(user_input: str) -> str:
    """
    Extracts a stable identity for the match from its URL.

    Sky-IM's version is strict - a 7-10 digit run or nothing - because its
    site's URLs are known to always carry one. Diamond's URL shape hasn't
    been confirmed against a live link yet, so this degrades instead of
    refusing to scrape: try the same 7-10 digit convention first (these
    exchange sites usually share it), fall back to any run of digits, and as
    a last resort hash the URL - always returning something rather than
    aborting the run over an unfamiliar link shape.
    """
    if not user_input:
        return ""

    candidate = user_input.strip()
    if candidate.isdigit() and 7 <= len(candidate) <= 10:
        return candidate

    match = _EVENT_ID_RE.search(candidate)
    if match:
        return match.group(1)

    match = _ANY_DIGITS_RE.search(candidate)
    if match:
        return match.group(1)

    return hashlib.sha1(candidate.encode("utf-8")).hexdigest()[:10]


def sanitize_filename(name: str) -> str:
    cleaned = _UNSAFE_PATH_RE.sub("_", str(name)).strip()
    cleaned = cleaned.rstrip(". ")
    return cleaned or "unnamed"


def setup_match_dirs(match_folder_name: str) -> dict:
    """
    Creates the per-match archive tree:
    Match DD-MM-YY/<match_folder>/{single_over,mid_over,big_over,batsman}_sessions/graphs

    "match_root" is the match folder itself (parent of every *_sessions dir),
    for the one thing that lives outside all of them: Full_Match_Summary.csv.
    """
    base_archive = os.path.join(ARCHIVE_ROOT, sanitize_filename(match_folder_name))

    dirs = {
        "match_root": base_archive,
        "single_over": os.path.join(base_archive, "single_over_sessions"),
        "mid_over": os.path.join(base_archive, "mid_over_sessions"),
        "big_over": os.path.join(base_archive, "big_over_sessions"),
        "batsman": os.path.join(base_archive, "batsman_sessions"),
    }

    for key, d in dirs.items():
        if key == "match_root":
            os.makedirs(d, exist_ok=True)
        else:
            os.makedirs(os.path.join(d, "graphs"), exist_ok=True)

    return dirs
