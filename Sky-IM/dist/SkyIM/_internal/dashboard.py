# dashboard.py
"""
Live session board.

Run alongside the scraper:  python -m streamlit run dashboard.py

Each chart is its own st.fragment with its own refresh timer, so a refresh
repaints only that chart instead of rerunning the whole script. Data comes from
the SQLite WAL bus rather than re-parsing growing CSVs, and each fragment reads
only the rows it actually needs via an index.
"""

import os
import time

import streamlit as st

from chart_builder import build_chart
from config import DASHBOARD_REFRESH_SECONDS, DB_PATH
from store import (
    current_context,
    fetch_batsman_rows,
    fetch_mid_over_rows,
    fetch_over_rows,
    latest_batsman_names,
    latest_id,
    latest_mid_market,
    feed_health,
    get_meta,
    open_reader,
    run_id,
    run_status,
)

SITE_NAME = "Sky"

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

st.set_page_config(page_title="Sky Dashboard", layout="wide")

# Matches chart_builder.py's own dark palette (#050811 bg, #00FFFF cyan,
# #FFB000 gold) so the page around the charts stops looking like a mismatched
# default Streamlit page next to a black plotly chart. Same block as
# Lotus-IM/dashboard.py, which already had this - Sky and Diamond didn't.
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


@st.cache_resource(show_spinner=False)
def _open_connection(path: str):
    return open_reader(path)


def get_connection():
    """
    One read-only connection per server process.

    The existence check stays outside the cache on purpose. Caching a None
    return would pin "no database" for the life of the server, so a board
    opened before the scraper started could never pick the match up.
    """
    if not os.path.exists(DB_PATH):
        return None
    return _open_connection(DB_PATH)


@st.cache_data(ttl="10m", max_entries=256, show_spinner=False)
def over_rows(run: str, write_id: int, over_int: int, series: str, innings: int = 1):
    """
    Keyed on the write counter, so a refresh that lands between ticks is a
    cache hit and costs no query. (No leading underscore - Streamlit excludes
    underscore-prefixed arguments from the cache key.)

    `innings` is part of the key as well as the query: over 4 exists in both
    innings, so without it the second innings would both read the first
    innings' rows and serve them from its cache entry.
    """
    return fetch_over_rows(get_connection(), over_int, series, innings=innings)


@st.cache_data(ttl="10m", max_entries=256, show_spinner=False)
def mid_rows(run: str, write_id: int, target_market: str, innings: int = 1):
    """
    Keyed on the target market string rather than an over number - the
    target itself (e.g. "13.3") is what changes as play crosses each ball,
    and two different overs can briefly share a cache entry's shape
    otherwise. See fetch_mid_over_rows() for how the 3-ball window itself
    gets narrowed down.
    """
    return fetch_mid_over_rows(get_connection(), target_market, innings=innings)


@st.cache_data(ttl="10m", max_entries=256, show_spinner=False)
def batsman_rows(run: str, write_id: int, name: str, innings: int = 1):
    return fetch_batsman_rows(get_connection(), name, innings=innings)


@st.cache_data(ttl="10m", max_entries=64, show_spinner=False)
def crease_names(run: str, write_id: int):
    """Batters at the crease, resolved across recent ticks rather than one row."""
    return latest_batsman_names(get_connection())


if "color_memory" not in st.session_state:
    st.session_state.color_memory = {}
if "refresh_seconds" not in st.session_state:
    st.session_state.refresh_seconds = DASHBOARD_REFRESH_SECONDS

connection = get_connection()

match_title = get_meta(connection, "match_title") if connection else None
title_text = "🏏 Live Match Analytics Board"
if match_title and match_title != "N/A":
    title_text += f" ({match_title})"
title_text += f" {SITE_NAME}"
st.title(title_text)

with st.sidebar:
    st.subheader("Board settings")
    st.session_state.refresh_seconds = st.slider(
        "Refresh interval (seconds)", 0.5, 5.0,
        float(st.session_state.refresh_seconds), 0.5,
    )
    if st.button("Reset chart colours", width="stretch"):
        st.session_state.color_memory = {}
    st.caption(f"Reading `{DB_PATH}`")
    # default=all 5 only applies on first render - the user's own picks
    # persist across reruns via the widget's own key, same as every other
    # sidebar control here.
    selected_charts = st.multiselect(
        "Charts to show", options=list(CHART_LABELS.keys()),
        default=list(CHART_LABELS.keys()), format_func=lambda k: CHART_LABELS[k],
        key="chart_selection",
    )

if connection is None:
    st.info(
        "No live database yet. Start the scraper first:\n\n"
        "```\npython main.py\n```\n\n"
        "This page will pick it up automatically."
    )

    @st.fragment(run_every="2s")
    def wait_for_scraper():
        """Polls for the database so the board starts itself when data lands."""
        if os.path.exists(DB_PATH):
            st.rerun(scope="app")

    wait_for_scraper()
    st.stop()

REFRESH = f"{st.session_state.refresh_seconds}s"


@st.fragment(run_every=REFRESH)
def scoreboard_strip():
    context = current_context(connection)
    if not context:
        # The scraper blanks the database at startup, so an empty board here
        # means a new run is waiting for its match link - not that anything
        # has gone wrong.
        if run_status(connection) == "awaiting_link":
            st.caption("New session - paste the match link in the scraper terminal.")
        else:
            st.caption("Waiting for the first tick...")
        return

    # Markets without a scoreboard cannot be charted - there is no over to plot
    # them against. Say which half is missing rather than showing empty panels.
    health = feed_health(connection)
    if health["total"] and not health["usable"]:
        st.warning(
            f"Markets are arriving ({health['with_markets']} rows) but the "
            "**scoreboard is not**, so every row has overs 'N/A' and the charts "
            "have no over to plot against. If the browser is running headless, "
            "set `HEADLESS_WHEN_LOGGED_IN = False` in `config.py` and restart.",
            icon=":material/warning:",
        )
        return

    left, mid, right = st.columns(3)
    left.metric("Batting", context.get("batting_team") or "—")
    mid.metric("Score", f"{context.get('runs', 0)}/{context.get('wickets', 0)}")
    right.metric("Overs", context.get("overs_str") or "—")


def render_chart(rows, series, slot_key, run="", extra_title=None, over_int=None,
                 write_id=None, cache_extra=None):
    """
    Draws a chart, reusing the last figure when nothing has been written since.

    Building a Plotly figure costs ~40 ms, and four of them per refresh is ~95 ms
    of CPU every second. The feeds only produce a new row every few seconds, so
    the overwhelming majority of those rebuilds recreate an identical figure.
    Keying on the write counter skips the work entirely while the data is
    unchanged, which is what makes the board feel immediate.

    The cache lives in session state rather than st.cache_data on purpose: the
    figure carries this session's colour memory and must not be shared between
    viewers, and this avoids a pickle round-trip per hit.
    """
    if st.session_state.get("figure_cache_run") != run:
        st.session_state["figure_cache"] = {}
        st.session_state["figure_cache_run"] = run
    cache = st.session_state.setdefault("figure_cache", {})
    signature = (write_id, over_int, extra_title, cache_extra, len(rows))

    cached = cache.get(slot_key)
    if cached is not None and cached[0] == signature:
        figure = cached[1]
    else:
        figure, _ = build_chart(
            rows, series,
            color_memory=st.session_state.color_memory,
            extra_title=extra_title,
            over_int=over_int,
        )
        cache[slot_key] = (signature, figure)

    st.plotly_chart(figure, width="stretch", key=slot_key)


@st.fragment(run_every=REFRESH)
def single_over_chart():
    run, write_id = run_id(connection), latest_id(connection)
    context = current_context(connection)
    over_int, innings = context.get("over_int"), context.get("innings", 1)
    rows = over_rows(run, write_id, over_int, "single_over",
                     innings) if over_int is not None else []
    render_chart(rows, "single_over", "chart_single_over",
                 over_int=over_int, write_id=write_id, run=run)


@st.fragment(run_every=REFRESH)
def mid_over_chart():
    run, write_id = run_id(connection), latest_id(connection)
    target = latest_mid_market(connection)
    innings = current_context(connection).get("innings", 1)
    rows = mid_rows(run, write_id, target, innings) if target else []
    render_chart(rows, "mid_over", "chart_mid_over",
                 write_id=write_id, cache_extra=target, run=run)


@st.fragment(run_every=REFRESH)
def big_over_chart():
    run, write_id = run_id(connection), latest_id(connection)
    context = current_context(connection)
    over_int, innings = context.get("over_int"), context.get("innings", 1)

    rows = over_rows(run, write_id, over_int, "big_over",
                     innings) if over_int is not None else []
    # The big-over title also names the single-over market for context, read
    # from the same row set rather than assigned positionally across two
    # DataFrames, which is what previously misaligned the two series.
    single = over_rows(run, write_id, over_int, "single_over",
                       innings) if over_int is not None else []
    extra = single[-1]["market"] if single else None

    render_chart(rows, "big_over", "chart_big_over",
                 extra_title=extra, over_int=over_int, write_id=write_id, run=run)


@st.fragment(run_every=REFRESH)
def batsman_chart(slot: int):
    # Panels are keyed to the batter, not to a database column, so an innings
    # stays on one chart even if the batter changes slot when a partner is out.
    run, write_id = run_id(connection), latest_id(connection)
    names = crease_names(run, write_id)
    name = names[slot - 1] if len(names) >= slot else None
    innings = current_context(connection).get("innings", 1)
    rows = batsman_rows(run, write_id, name, innings) if name else []
    render_chart(rows, f"batsman_{slot}", f"chart_batsman_{slot}",
                 write_id=write_id, cache_extra=name, run=run)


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

st.caption(f"Board loaded {time.strftime('%H:%M:%S')} - charts refresh every {REFRESH}")
