# dashboard.py

import json
import os
import time

import pandas as pd
import streamlit as st

from chart_builder import build_dedicated_chart
from store import (
    DB_PATH,
    current_context,
    current_innings,
    fetch_batsman_rows,
    fetch_big_over_rows,
    fetch_mid_over_rows,
    fetch_single_over_rows,
    latest_id,
    open_reader,
)

# -----------------------------------------------------------------------------
# STREAMLIT DASHBOARD UI
# -----------------------------------------------------------------------------

st.set_page_config(page_title="Lotus Dashboard", layout="wide")

# Ordered so the sidebar multiselect and the two-row layout below agree on
# "over-type" (single/mid/big) vs "batsman" grouping - each row only ever
# shows the charts from its own group, so any subset (2 out of 5, 4 out of
# 5, ...) still lays out sensibly instead of needing a special case per count.
CHART_LABELS = {
    "single_over": "Single Over",
    "mid_over": "Mid Over",
    "big_over": "Big Over",
    "batsman_1": "Batsman 1",
    "batsman_2": "Batsman 2",
}
OVER_TYPE_CHARTS = ("single_over", "mid_over", "big_over")
BATSMAN_CHARTS = ("batsman_1", "batsman_2")

# Matches chart_builder.py's own dark palette (#050811 bg, #00FFFF cyan,
# #FFB000 gold) so the page around the charts stops looking like a mismatched
# white Streamlit default next to a black plotly chart.
st.markdown(
    """
    <style>
    .stApp { background-color: #050811; }
    [data-testid="stMetricValue"] { color: #00FFFF; }
    [data-testid="stMetricLabel"] { color: #FFB000; font-weight: 600; }
    [data-testid="stMetric"] {
        background-color: #0B0F1A;
        border: 1px solid #1E2638;
        border-radius: 8px;
        padding: 10px 14px;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

CURRENT_MATCH_MARKER = "current_match.json"


def load_match_name():
    if not os.path.exists(CURRENT_MATCH_MARKER):
        return None
    try:
        with open(CURRENT_MATCH_MARKER, "r", encoding="utf-8") as f:
            return json.load(f).get("match_name")
    except Exception:
        return None


@st.cache_resource(show_spinner=False)
def _open_connection(path: str):
    return open_reader(path)


def get_connection():
    """
    One read-only connection per server process.

    The existence check stays outside the cache on purpose - caching a None
    return would pin "no database" for the life of the server, so a board
    opened before main.py starts could never pick the match up once it does.
    """
    if not os.path.exists(DB_PATH):
        return None
    return _open_connection(DB_PATH)


# Cached and keyed on the write counter (latest row id) plus innings: a
# refresh that lands between polls is a cache hit and costs no query at all,
# and an innings change (same write_id space, different scope) still gets
# its own cache entry rather than serving the wrong innings' rows.
@st.cache_data(ttl="10m", max_entries=64, show_spinner=False)
def cached_single_over(write_id: int, innings: int):
    return fetch_single_over_rows(get_connection(), innings=innings)


@st.cache_data(ttl="10m", max_entries=64, show_spinner=False)
def cached_mid_over(write_id: int, innings: int):
    return fetch_mid_over_rows(get_connection(), innings=innings)


@st.cache_data(ttl="10m", max_entries=64, show_spinner=False)
def cached_big_over(write_id: int, innings: int):
    return fetch_big_over_rows(get_connection(), innings=innings)


@st.cache_data(ttl="10m", max_entries=64, show_spinner=False)
def cached_batsman(write_id: int, slot: int, innings: int):
    return fetch_batsman_rows(get_connection(), slot, innings=innings)


if "session_color_memory" not in st.session_state:
    st.session_state["session_color_memory"] = {}
if "refresh_seconds" not in st.session_state:
    st.session_state["refresh_seconds"] = 3.0

match_name = load_match_name()
title_text = "🏏 Live Match Analytics Board"
if match_name:
    title_text += f" ({match_name})"
title_text += " Lotus"
st.title(title_text)

with st.sidebar:
    st.subheader("Board settings")
    st.session_state["refresh_seconds"] = st.slider(
        "Refresh interval (seconds)", 1.0, 10.0,
        float(st.session_state["refresh_seconds"]), 0.5,
    )
    if st.button("Reset chart colours", width="stretch"):
        st.session_state["session_color_memory"] = {}
    st.caption(f"Reading `{DB_PATH}`")
    # default=all 5 only applies on first render - the user's own picks
    # persist across reruns via the widget's own key, same as every other
    # sidebar control here.
    selected_charts = st.multiselect(
        "Charts to show", options=list(CHART_LABELS.keys()),
        default=list(CHART_LABELS.keys()), format_func=lambda k: CHART_LABELS[k],
        key="chart_selection",
    )

connection = get_connection()
# Gating on the marker too (not just the DB file) matters because the DB
# file persists across runs (it's reset in place, never deleted) - without
# this, the board's very first paint after a restart would show whatever
# match the DB last held, before main.py has even asked for a new link.
# main.py (and run.py, before the board even starts) deletes the marker
# first thing on startup for exactly this reason.
if connection is None or not os.path.exists(CURRENT_MATCH_MARKER):
    st.info("Waiting for main.py to start tracking a match...")

    @st.fragment(run_every="2s")
    def wait_for_scraper():
        """Polls for the database + marker so the board starts itself once
        main.py begins tracking a match - no manual restart needed."""
        if os.path.exists(DB_PATH) and os.path.exists(CURRENT_MATCH_MARKER):
            st.rerun(scope="app")

    wait_for_scraper()
    st.stop()

REFRESH = f"{st.session_state['refresh_seconds']}s"


@st.fragment(run_every=REFRESH)
def scoreboard_strip():
    context = current_context(connection)
    if not context:
        st.caption("Waiting for the first live update...")
        return

    left, mid, right = st.columns(3)
    left.metric("Batting", context.get("batting_team") or "—")
    mid.metric("Score", context.get("current_score") or "—")
    right.metric("Overs", context.get("completed_overs") or "—")


def render_chart(rows, session_type, slot_key):
    df = pd.DataFrame(rows) if rows else pd.DataFrame()
    fig, _ = build_dedicated_chart(df, session_type, st.session_state["session_color_memory"])
    st.plotly_chart(fig, width="stretch", key=slot_key)


@st.fragment(run_every=REFRESH)
def single_over_chart():
    rows = cached_single_over(latest_id(connection), current_innings(connection))
    render_chart(rows, "single_over", "chart_single_over")


@st.fragment(run_every=REFRESH)
def mid_over_chart():
    rows = cached_mid_over(latest_id(connection), current_innings(connection))
    render_chart(rows, "mid_over", "chart_mid_over")


@st.fragment(run_every=REFRESH)
def big_over_chart():
    rows = cached_big_over(latest_id(connection), current_innings(connection))
    render_chart(rows, "big_over", "chart_big_over")


@st.fragment(run_every=REFRESH)
def batsman_chart(slot: int):
    rows = cached_batsman(latest_id(connection), slot, current_innings(connection))
    render_chart(rows, f"batsman_{slot}", f"chart_batsman_{slot}")


scoreboard_strip()

CHART_RENDERERS = {
    "single_over": single_over_chart,
    "mid_over": mid_over_chart,
    "big_over": big_over_chart,
    "batsman_1": lambda: batsman_chart(1),
    "batsman_2": lambda: batsman_chart(2),
}

if not selected_charts:
    st.info("No charts selected - pick at least one from the sidebar.")
else:
    # Each row only shows the charts from its own group that are actually
    # selected, so any subset (2 out of 5, 4 out of 5, ...) lays out with no
    # empty gaps instead of needing a special case per possible count.
    over_row = [k for k in OVER_TYPE_CHARTS if k in selected_charts]
    bat_row = [k for k in BATSMAN_CHARTS if k in selected_charts]

    if over_row:
        for col, key in zip(st.columns(len(over_row)), over_row):
            with col:
                CHART_RENDERERS[key]()

    if bat_row:
        for col, key in zip(st.columns(len(bat_row)), bat_row):
            with col:
                CHART_RENDERERS[key]()

st.caption(f"Board loaded {time.strftime('%H:%M:%S')} — charts refresh every {REFRESH}")
