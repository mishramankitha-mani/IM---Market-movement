# utils.py

import glob
import os
import re
import sys

from config import ARCHIVE_ROOT


def bundled_chrome_exe_path() -> str:
    """
    Full path to the Chromium a frozen build uses.

    Not bundled inside this exe's own _internal/ - shared with DAOps at the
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

# A SkyExch match URL carries the event id as a standalone 7-10 digit run.
_EVENT_ID_RE = re.compile(r"(?<!\d)(\d{7,10})(?!\d)")
_UNSAFE_PATH_RE = re.compile(r'[\\/*?:"<>|]')
_NON_ALPHA_RE = re.compile(r"[^a-z ]+")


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
    Extracts the 7-10 digit event id from a match URL or a bare id.

    Returns "" when there is no plausible id. The old version returned the
    entire input string on failure, which then became a directory name - that
    is how charts_archive ended up with a folder named after a full API URL.
    """
    if not user_input:
        return ""

    candidate = user_input.strip()
    if candidate.isdigit() and 7 <= len(candidate) <= 10:
        return candidate

    match = _EVENT_ID_RE.search(candidate)
    return match.group(1) if match else ""


def sanitize_filename(name: str) -> str:
    """Cleans strings for OS path safety."""
    cleaned = _UNSAFE_PATH_RE.sub("_", str(name)).strip()
    # Windows rejects trailing dots and spaces on path components.
    cleaned = cleaned.rstrip(". ")
    return cleaned or "unnamed"


def setup_match_dirs(match_folder_name: str) -> dict:
    """
    Creates the per-match archive tree:
    Match DD-MM-YY/<match_folder>/{single_over,big_over,batsman}_sessions/graphs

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


# ------------------------------------------------------- name matching ----
# The scorecard feed and the fancy feed spell the same player differently
# ("Shan Masood" vs "S Masood"), so slot assignment needs fuzzy comparison.

_MIN_TOKEN = 3  # shorter tokens ("s", "ul", "de") carry no identifying signal

# A leading all-caps cluster is a South Asian scorecard's initials block:
# "DPS de Silva", "LU Igalagamage". Detected on the ORIGINAL string, before
# lowercasing, because the capitalisation is the only thing that marks it.
_INITIALS_RE = re.compile(r"^[A-Z]{2,4}$")


def _name_tokens(name: str):
    if not name or name == "N/A":
        return None
    lowered = _NON_ALPHA_RE.sub(" ", str(name).lower())
    tokens = [t for t in lowered.split() if t]
    return tokens or None


def _initials_block(name: str):
    """Returns the leading initials cluster, lowercased, or None."""
    if not name:
        return None
    parts = str(name).split()
    if parts and _INITIALS_RE.match(parts[0]):
        return parts[0].lower()
    return None


def _is_subsequence(needle: str, haystack: str) -> bool:
    it = iter(haystack)
    return all(ch in it for ch in needle)


def _initials_score(a: str, b: str) -> int:
    """
    Scores the "INITIALS Surname" vs "Initial GivenName" convention.

        scorecard "LU Igalagamage"  <->  book "L Udara"
        scorecard "DPS de Silva"    <->  book "P Sandesh"

    The two spellings share no token at all: the scorecard keeps the surname
    and abbreviates the given names, while the book keeps a given name and
    abbreviates the rest. The only link is that the book's leading initial and
    the initial of its name both appear, in order, inside the scorecard's
    initials cluster - and the name's initial is normally the LAST of them,
    since the call-name comes just before the surname.
    """
    for scorecard, book in ((a, b), (b, a)):
        initials = _initials_block(scorecard)
        if not initials:
            continue

        tokens = _name_tokens(book)
        if not tokens or len(tokens) < 2:
            continue
        # The book form is "<single letter> <name>"; anything else is not it.
        if len(tokens[0]) != 1:
            continue

        sequence = tokens[0] + tokens[-1][0]
        if not _is_subsequence(sequence, initials):
            continue
        return 3 if initials.endswith(tokens[-1][0]) else 1

    return 0


def name_match_score(a: str, b: str) -> int:
    """
    Scores how confidently two spellings refer to the same player.

        4  exact match
        3  one name's tokens are contained in the other  ("Imam" / "Imam ul Haq")
        2  same surname                                  ("S Masood" / "Shan Masood")
        1  some other shared substantial token
        0  no match

    The two feeds disagree constantly: the scorecard gives full names while the
    fancy market names are abbreviated, and not always by the same rule - the
    same player can appear as "Imam" and as "I-ul-Haq" in one payload. Matching
    on surname alone missed the first of those; matching on any token alone
    would confuse players who share one.
    """
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return 0

    if ta == tb:
        return 4

    set_a, set_b = set(ta), set(tb)
    smaller, larger = (set_a, set_b) if len(set_a) <= len(set_b) else (set_b, set_a)
    if smaller <= larger and any(len(t) >= _MIN_TOKEN for t in smaller):
        return 3

    if ta[-1] == tb[-1] and len(ta[-1]) >= _MIN_TOKEN:
        return 2

    if any(len(t) >= _MIN_TOKEN for t in set_a & set_b):
        return 1

    # Last resort: the two feeds may share no token at all and still be the
    # same player, if one side abbreviates the given names and the other the
    # surname. See _initials_score.
    return _initials_score(a, b)


def find_best_name(target: str, candidates, key=lambda c: c, min_score: int = 1):
    """Returns the candidate whose name best matches `target`, or None."""
    best, best_score = None, 0
    for candidate in candidates:
        score = name_match_score(target, key(candidate))
        if score > best_score:
            best, best_score = candidate, score
    return best if best_score >= min_score else None
