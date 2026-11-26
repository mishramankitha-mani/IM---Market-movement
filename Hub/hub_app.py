# hub_app.py
"""
Live Betting Control Hub - one window to start/stop the Sky and Lotus
trackers, paste each match link once, and manage credentials. Each card
just shells out to that project's own run.py; none of the scraper or
chart code lives here.

Run with:  streamlit run hub_app.py
"""

from __future__ import annotations

import json
import os
import time

import streamlit as st

import credentials
import process_manager
from config import BOOKMAKERS, DEFAULT_RECORDINGS_FOLDER, HUB_DIR
from migrate_env import migrate_all

STATE_FILE = os.path.join(HUB_DIR, "hub_state.json")

st.set_page_config(page_title="Live Market Movement Home", layout="wide")


# ------------------------------------------------------------- styling ----
def _inject_theme_css() -> None:
    """
    Colours that config.toml's single global theme can't express: Start and
    Stop need OPPOSITE colours on every card (impossible with one
    primaryColor), and each card needs its OWN accent (impossible with a
    single global theme at all). Selectors are built from BOOKMAKERS, not
    hardcoded, so a new card picks up the same rules automatically - same
    "add one entry, nothing else needs to know" principle as the rest of
    config.py.
    """
    start_keys = [f".st-key-{key}_start" for key in BOOKMAKERS] + [".st-key-start_all"]
    stop_keys = [f".st-key-{key}_stop" for key in BOOKMAKERS] + [".st-key-stop_all"]

    def _rule(selector_roots: list[str], suffix: str) -> str:
        # Each root needs the pseudo-class suffix applied INDIVIDUALLY, not
        # tacked onto a pre-joined comma list - "`.a, .b`:disabled" only
        # binds :disabled to .b, leaving .a permanently matching (and, with
        # !important on both, winning the cascade by source order regardless
        # of its real disabled state). That bug shipped once already: every
        # Stop button rendered in the disabled colour even when enabled.
        return ", ".join(f"{root} button{suffix}" for root in selector_roots)

    card_rules = "\n".join(
        # Border-top in the card's accent PLUS a matching soft glow shadow -
        # a flat border alone read the same as everything else on a dark
        # page; the glow is what makes each card look like its own coloured
        # object instead of a grey box with a coloured line on top.
        f'.st-key-card_{key} {{ border-top: 4px solid {bookmaker["accent_color"]} !important; '
        f'box-shadow: 0 0 28px {bookmaker["accent_color"]}26, 0 10px 30px rgba(0,0,0,0.45) !important; }}\n'
        # The site name is an st.subheader (h3), not bold text - colour it in
        # its own accent and size it above the rest of the card so it reads
        # as the card's identity at a glance, not just another line of text.
        f'.st-key-card_{key} h3 {{ color: {bookmaker["accent_color"]} !important; font-size: 2rem !important; }}\n'
        # The chart-link button beside the name picks up that same accent,
        # so it reads as "this card's own button" rather than a generic grey
        # control dropped next to the title. st.link_button renders an <a>
        # tag (styled as a button), not a real <button> - "button" selectors
        # like the ones above silently no-op on it.
        # Sized up to match the site name's visual weight instead of
        # rendering as Streamlit's default small button next to a 2rem h3.
        f'.st-key-{key}_chart_link a {{ background-color: {bookmaker["accent_color"]} !important; '
        f'border-color: {bookmaker["accent_color"]} !important; color: white !important; '
        f'font-size: 1.15rem !important; font-weight: 600 !important; padding: 14px 10px !important; '
        f'border-radius: 10px !important; }}\n'
        f'.st-key-{key}_chart_link a:hover {{ filter: brightness(1.15); }}'
        for key, bookmaker in BOOKMAKERS.items()
        if bookmaker.get("accent_color")
    )

    st.html(f"""
    <style>
    /* Flat black-on-black default replaced with a dark navy base plus faint
    colour-matched glows (blue/pink/orange, echoing the three card accents)
    so the page behind the cards looks designed instead of an empty void. */
    .stApp {{
        background:
            radial-gradient(1100px circle at 8% -10%, rgba(56,189,248,0.14), transparent 42%),
            radial-gradient(1000px circle at 92% 0%, rgba(236,72,153,0.11), transparent 42%),
            radial-gradient(900px circle at 50% 105%, rgba(251,146,60,0.08), transparent 45%),
            linear-gradient(180deg, #0D1220 0%, #131A2C 100%) !important;
        background-attachment: fixed !important;
    }}

    /* Settings and Help are the only header controls left theme-default grey
    - giving them their own colours matches Start all/Stop all instead of
    looking unfinished next to them. */
    .st-key-settings_btn button {{
        background-color: #6366F1 !important;
        border-color: #6366F1 !important;
        color: white !important;
    }}
    .st-key-settings_btn button:hover {{
        background-color: #4F46E5 !important;
        border-color: #4F46E5 !important;
    }}
    .st-key-help_btn button {{
        background-color: #A855F7 !important;
        border-color: #A855F7 !important;
        color: white !important;
    }}
    .st-key-help_btn button:hover {{
        background-color: #9333EA !important;
        border-color: #9333EA !important;
    }}

    {_rule(start_keys, "")} {{
        background-color: #16A34A !important;
        border-color: #16A34A !important;
        color: white !important;
    }}
    {_rule(start_keys, ":hover:not(:disabled)")} {{
        background-color: #15803D !important;
        border-color: #15803D !important;
    }}
    {_rule(start_keys, ":disabled")} {{
        background-color: #14532D !important;
        border-color: #14532D !important;
        color: #9CA3AF !important;
        opacity: 0.55;
    }}
    {_rule(stop_keys, "")} {{
        background-color: #DC2626 !important;
        border-color: #DC2626 !important;
        color: white !important;
    }}
    {_rule(stop_keys, ":hover:not(:disabled)")} {{
        background-color: #B91C1C !important;
        border-color: #B91C1C !important;
    }}
    {_rule(stop_keys, ":disabled")} {{
        background-color: #4C1D24 !important;
        border-color: #4C1D24 !important;
        color: #9CA3AF !important;
        opacity: 0.55;
    }}
    {card_rules}

    /* config.toml's baseFontSize scales text but not widget padding, so
    inputs/buttons/cards stayed cramped even after the font bump - buttons in
    particular had 0px vertical padding, ~10px shorter than a text input right
    next to them. Sized up directly since there's no theme token for this. */
    .stTextInput input, .stSelectbox [data-baseweb="select"] {{
        font-size: 1.1rem !important;
        padding-top: 18px !important;
        padding-bottom: 18px !important;
    }}
    .stButton button {{
        font-size: 1.1rem !important;
        padding-top: 18px !important;
        padding-bottom: 18px !important;
    }}
    [data-testid="stWidgetLabel"] p {{
        font-size: 1.1rem !important;
    }}
    [class*="st-key-card_"] {{
        padding: 34px !important;
    }}
    </style>
    """)


_inject_theme_css()


# --------------------------------------------------------------- state ----
def _load_saved_inputs() -> dict:
    if not os.path.exists(STATE_FILE):
        return {}
    try:
        with open(STATE_FILE, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}


def _save_inputs() -> None:
    data = {
        "recordings_folder": st.session_state.recordings_folder,
        "cards": {
            key: {
                "output_folder": st.session_state.get(f"{key}_output_folder", ""),
                "folder_name": st.session_state.get(f"{key}_folder_name", ""),
            }
            for key in BOOKMAKERS
        },
    }
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
    except OSError:
        pass


saved = _load_saved_inputs()
st.session_state.setdefault("processes", {})
st.session_state.setdefault("recordings_folder", saved.get("recordings_folder") or DEFAULT_RECORDINGS_FOLDER)
for _key in BOOKMAKERS:
    _card_saved = saved.get("cards", {}).get(_key, {})
    st.session_state.setdefault(f"{_key}_link", "")
    st.session_state.setdefault(
        f"{_key}_output_folder",
        _card_saved.get("output_folder") or st.session_state.recordings_folder,
    )
    st.session_state.setdefault(f"{_key}_folder_name", _card_saved.get("folder_name", ""))


@st.cache_data(ttl=3, show_spinner=False)
def _cached_is_running_externally(key: str) -> bool:
    # Sky's check is a plain local file-lock probe (cheap); Lotus's fallback
    # spawns a real powershell.exe to search running processes, which costs
    # noticeably more - and Streamlit reruns this whole script on most
    # clicks, so caching for a few seconds avoids paying that cost on every
    # single rerun while still catching a card that started elsewhere.
    return process_manager.is_running_externally(BOOKMAKERS[key])


def browse_folder(current: str) -> str | None:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(initialdir=current or os.path.expanduser("~"))
    root.destroy()
    return folder or None


def _browse_into(session_key: str) -> None:
    """
    Runs as a widget on_click callback, not inside `if st.button(...):`.
    Callbacks run BEFORE the script body redraws, so this mutation lands
    before session_key's own text_input gets a chance to render this pass.
    Setting st.session_state[session_key] AFTER that widget has already
    rendered in the same run raises StreamlitAPIException - which is
    exactly what happened putting this inline in the button block instead.
    """
    chosen = browse_folder(st.session_state.get(session_key, ""))
    if chosen:
        st.session_state[session_key] = chosen


# ------------------------------------------------------------ settings ----
@st.dialog("Settings")
def open_settings() -> None:
    st.caption("Credentials are stored in Windows Credential Manager - never saved as plain text.")

    field_values = {}
    for key, bookmaker in BOOKMAKERS.items():
        if not bookmaker["enabled"]:
            continue
        st.markdown(f"**{bookmaker['label']} login**")
        username = st.text_input(
            f"{bookmaker['label']} username", value=credentials.get_username(key), key=f"settings_{key}_user",
        )
        password_placeholder = "(saved — unchanged)" if credentials.has_password(key) else ""
        password = st.text_input(
            f"{bookmaker['label']} password", value="", type="password",
            placeholder=password_placeholder, key=f"settings_{key}_pass",
        )
        field_values[key] = (username, password)

    st.divider()
    st.markdown("**Recordings folder**")
    col1, col2 = st.columns([3, 1])
    with col1:
        recordings_folder = st.text_input(
            "Default storage folder", value=st.session_state.recordings_folder,
            key="settings_recordings_folder", label_visibility="collapsed",
        )
    with col2:
        st.button(
            "Browse...", key="settings_browse",
            on_click=_browse_into, args=("settings_recordings_folder",),
        )
    st.caption("Used as the default storage folder for new cards. Each card can still override it.")

    with st.expander("Import credentials from the old .env files"):
        st.caption("One-time pull of SKYIM_*/LOTUSBOOK_* values already sitting in each project's .env into keyring.")
        if st.button("Import now"):
            for line in migrate_all():
                st.write(line)

    st.divider()
    col_cancel, col_save = st.columns(2)
    with col_cancel:
        if st.button("Cancel", width="stretch"):
            st.rerun()
    with col_save:
        if st.button("Save", type="primary", width="stretch"):
            for key, (username, password) in field_values.items():
                credentials.set_credentials(key, username, password or None)
            st.session_state.recordings_folder = recordings_folder
            _save_inputs()
            st.rerun()


@st.fragment(run_every="3s")
def _render_advanced_logs(key: str) -> None:
    """
    Own fragment so the log tail refreshes on a timer, independent of the
    rest of the card - previously this only updated on a full-page rerun
    (a button click elsewhere), which is why it looked frozen. wrap_lines
    keeps long log lines (the multi-segment preview blocks) inside the box
    instead of needing a horizontal scrollbar to read the tail of each line.
    """
    log_text = process_manager.tail_log(key, lines=200)
    st.code(log_text or "No output yet.", language=None, height=450, wrap_lines=True)


@st.fragment(run_every="3s")
def _render_user_log(key: str) -> None:
    """
    Plain-English lifecycle history (started/stopped/failed-and-why) - what
    to screenshot or paste when reporting a problem, instead of the full
    Advanced logs (verbose, technical, meant for debugging not reporting).
    """
    log_text = process_manager.tail_friendly_log(key, lines=20)
    st.code(log_text or "Nothing has happened yet.", language=None, height=180, wrap_lines=True)


# ----------------------------------------------------------------- card ----
def render_card(key: str, bookmaker: dict) -> None:
    with st.container(border=True, key=f"card_{key}"):
        if not bookmaker["enabled"]:
            # Same 3-column shape as the enabled cards below (name / chart /
            # status), even though the chart slot stays empty here - keeps
            # the status badge landing at the exact same x-position on
            # every card regardless of state, instead of jumping around.
            name_col, _chart_col, status_col = st.columns([3, 2, 1], vertical_alignment="center")
            with name_col:
                st.subheader(bookmaker["label"])
            with status_col:
                with st.container(key=f"{key}_status_wrap", horizontal_alignment="right"):
                    st.badge("Idle", color="gray")
            st.caption(f":material/link: {bookmaker['hint']}")
            st.caption("Not wired up yet - coming soon.")
            return

        process = st.session_state.processes.get(key)
        local_running = process_manager.is_running(process)
        # Catches the case where the Hub itself restarted (page reload, server
        # restart) and lost the Popen handle for a card that's still actually
        # running - without this, the card would show Idle, Start would launch
        # a SECOND instance, and the two would collide.
        external_running = (not local_running) and _cached_is_running_externally(key)
        running = local_running or external_running

        # One row, vertically centred, with the chart-button slot ALWAYS
        # reserved (just empty when idle) - name, chart button, and the
        # status badge then line up identically across all three cards no
        # matter which ones are running, instead of only lining up by luck.
        name_col, chart_col, status_col = st.columns([3, 2, 1], vertical_alignment="center")
        with name_col:
            st.subheader(bookmaker["label"])
        with chart_col:
            if running:
                st.link_button(
                    ":material/bar_chart: Chart", f"http://localhost:{bookmaker['port']}",
                    key=f"{key}_chart_link", width="stretch",
                    help="Open this site's live chart in a new tab",
                )
        with status_col:
            with st.container(key=f"{key}_status_wrap", horizontal_alignment="right"):
                if running:
                    st.badge("Running", color="green")
                else:
                    st.badge("Idle", color="gray")

        st.caption(f":material/link: {bookmaker['hint']}")
        if not credentials.get_username(key) or not credentials.has_password(key):
            st.caption("⚠️ *No credentials saved — click Settings ⚙️ to configure.*")
        if external_running:
            st.caption("Detected already running outside this Home Dashboard panel session.")

        st.text_input(
            "Match link", key=f"{key}_link", placeholder="Paste the match URL, then Start",
            disabled=running,
        )

        folder_col, browse_col = st.columns([3, 1])
        with folder_col:
            st.text_input("Select Path/location for folder", key=f"{key}_output_folder", disabled=running)
        with browse_col:
            st.write("")
            st.button(
                "Browse...", key=f"{key}_browse", disabled=running,
                on_click=_browse_into, args=(f"{key}_output_folder",),
            )

        st.text_input(
            "Folder name", key=f"{key}_folder_name",
            placeholder="e.g. TeamA_vs_TeamB (default: auto-named from the match)",
            disabled=running,
        )

        start_col, stop_col = st.columns(2)
        with start_col:
            if st.button("Start", key=f"{key}_start", type="primary", width="stretch", disabled=running):
                match_link = st.session_state[f"{key}_link"].strip()
                if not match_link:
                    st.error("Paste a match link first.")
                else:
                    st.session_state.pop(f"{key}_last_error", None)
                    _save_inputs()
                    process_manager.log_friendly(key, f"Starting - match link: {match_link}")
                    new_process = process_manager.start(
                        key, bookmaker, match_link,
                        st.session_state[f"{key}_output_folder"].strip(),
                        st.session_state[f"{key}_folder_name"].strip(),
                        bookmaker["port"],
                    )
                    # A bad link, an already-running instance holding the lock,
                    # or a bad storage path all fail fast (a few seconds), not
                    # after a long-running session - catching that here means
                    # the card can say why instead of quietly landing back on
                    # Idle with the reason sitting unread in Advanced logs.
                    time.sleep(2.5)
                    if process_manager.is_running(new_process):
                        st.session_state.processes[key] = new_process
                        process_manager.log_friendly(key, "Started successfully - now tracking live data.")
                    else:
                        st.session_state.processes[key] = None
                        tail = process_manager.tail_log(key, lines=8)
                        st.session_state[f"{key}_last_error"] = tail
                        process_manager.log_friendly(
                            key, f"Failed to start. Reason: {process_manager.summarize_failure(tail)}"
                        )
                    st.rerun()
        with stop_col:
            if st.button("Stop", key=f"{key}_stop", width="stretch", disabled=not running):
                if local_running:
                    process_manager.stop(process)
                else:
                    process_manager.stop_external(bookmaker)
                process_manager.log_friendly(key, "Stopped by user.")
                st.session_state.processes[key] = None
                st.session_state.pop(f"{key}_last_error", None)
                _cached_is_running_externally.clear(key)
                st.rerun()

        last_error = st.session_state.get(f"{key}_last_error")
        if not running and last_error:
            st.error(f"Didn't start:\n\n{last_error}")

        with st.expander("User log"):
            _render_user_log(key)

        with st.expander("Advanced logs"):
            _render_advanced_logs(key)


# ------------------------------------------------------------------ help ----
@st.dialog("User Manual")
def open_help() -> None:
    st.markdown(
        """
### What this is
The Home Dashboard panel starts, stops, and monitors the live scrapers for all three
exchanges (Sky, Lotus, Diamond) from one screen - each card runs
independently, so stopping or restarting one never affects the others.

### Running a match
1. **Match link** - paste the match's URL from the exchange site.
2. **Select Path/location for folder** - where this match's charts and CSV
   archive get saved. Leave the default unless you want a specific location;
   use **Browse...** to pick one.
3. **Folder name** - optional. Leave blank to auto-name the folder from the
   match title once it's detected; type your own to lock it in from the start.
4. **Start** - begins scraping. The card shows **Running** once it's live.
   **Start all** does this for every card with a link already pasted in.
5. **Stop** / **Stop all** - stops the scraper(s) cleanly. This also clears
   the saved login for that site, so the next Start goes through a fresh
   login rather than reusing the old session.

### Viewing the live board
Once a card shows **Running**, click its **Chart** link to open that
site's live dashboard in a new tab - scoreboard, match odds, and every
fancy/session market, updating automatically.

### Advanced logs
Each card has a collapsible **Advanced logs** panel - a live, auto-refreshing
tail of that scraper's own log. Useful for confirming it's actually receiving
data, or seeing exactly what happened if a Start attempt fails.

### Settings
Click **Settings** (top right) to enter or update each site's login
credentials - stored securely in Windows Credential Manager, never as a
plain text file - and to change the default storage folder new cards use.

### If something goes wrong
- **"Didn't start" error under a card** - expand Advanced logs on that card
  for the actual reason (bad link, login failure, etc.).
- **A card won't log in** - every Stop wipes that site's saved login by
  design, so the next Start will always show a fresh login window. This is
  expected, not a bug.
- Still stuck? Check with whoever set this Home Dashboard panel up, and have the Advanced
  logs content ready to share - it's the fastest way to diagnose a problem.
        """
    )


# ---------------------------------------------------------------- header ----
title_col, start_all_col, stop_all_col, settings_col, help_col = st.columns([4, 1, 1, 1, 1])
with title_col:
    st.title("Live Market Movement Home")
with start_all_col:
    st.write("")
    if st.button("Start all", key="start_all", width="stretch"):
        for key, bookmaker in BOOKMAKERS.items():
            if not bookmaker["enabled"]:
                continue
            if process_manager.is_running(st.session_state.processes.get(key)):
                continue
            if _cached_is_running_externally(key):
                continue
            match_link = st.session_state[f"{key}_link"].strip()
            if not match_link:
                continue
            new_process = process_manager.start(
                key, bookmaker, match_link,
                st.session_state[f"{key}_output_folder"].strip(),
                st.session_state[f"{key}_folder_name"].strip(),
                bookmaker["port"],
            )
            st.session_state.processes[key] = new_process
        st.rerun()
with stop_all_col:
    st.write("")
    if st.button("Stop all", key="stop_all", width="stretch"):
        for key in BOOKMAKERS:
            process_manager.stop(st.session_state.processes.get(key))
            st.session_state.processes[key] = None
        st.rerun()
with settings_col:
    st.write("")
    if st.button(":material/settings: Settings", key="settings_btn", width="stretch"):
        open_settings()
with help_col:
    st.write("")
    if st.button(
        ":material/help: Help", key="help_btn", width="stretch",
        help="Click for the full user manual - how to run a match, where charts and logs are, and what to do if something goes wrong.",
    ):
        open_help()

st.caption("Paste each match link, then Start - or Start all once every link is in.")

columns = st.columns(len(BOOKMAKERS))
for column, (key, bookmaker) in zip(columns, BOOKMAKERS.items()):
    with column:
        render_card(key, bookmaker)
