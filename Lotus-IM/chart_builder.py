# chart_builder.py
#
# Streamlit-independent chart construction, shared by:
#   - dashboard.py  (live view - passes st.session_state's color memory so
#                    dot/bar colors stay stable across reruns)
#   - main.py       (per-over archival snapshots - passes a throwaway dict
#                    since an archived chart never needs to be repainted)
#
# Visual rules ported from a sibling project (Sky-IM) so both dashboards
# read identically:
#   - Over/big-over left axis places the NEWEST reading at the height
#     scheduled for its ball (SESSION_BALL_HEIGHTS, 60% on ball .0 down to
#     25% on ball .5), so how far through the over you are is readable from
#     vertical position alone - see _left_axis(). Batsman charts have no
#     six-ball cycle to pace against, so they keep a tight window sized to
#     their own data instead (minimum width OVER_AXIS_HALF_RANGE*2), growing
#     only as far as the innings has actually travelled - a one-run move
#     still reads as a clear step rather than a flat line low on a wide
#     zero-based scale.
#   - Over/big-over bars plot the market's max-STAKE limit (not the return)
#     on the right axis, titled "Bat Barrier / Limit". The limit the market
#     OPENED at sits at LIMIT_OPEN_HEIGHT of the axis so a jump/cut in the
#     book stays visible instead of every bar hugging the roof. Right-axis
#     ticks and the top-right Min/Max annotation use Indian short-form
#     (K/L); the bar's own inline text stays a plain integer.
#   - Bar colour is always the return-threshold call (batsman bars ARE the
#     return); a red dot flags the session moving up mid-ball (over/big
#     over) or dropping ball-to-ball (batsman).

import math

import plotly.graph_objects as gg
from plotly.subplots import make_subplots

# ---------------------------------------------------------------------------
# Tunables - matches config.py's values in the sibling project this was
# ported from, so both dashboards read identically.
# ---------------------------------------------------------------------------

RETURN_THRESHOLD_OVER = 100      # bar turns magenta above this return
RETURN_THRESHOLD_BATSMAN = 110

# Batsman charts keep a window sized to their own data, at least this many
# runs either side of the session's actual spread - see _left_axis().
OVER_AXIS_HALF_RANGE = 3

# Where the session sits within its window on each ball of the over, as a
# fraction of the panel height - ball .0 first, ball .5 last.
SESSION_BALL_HEIGHTS = (0.60, 0.50, 0.40, 0.35, 0.30, 0.25)

# Single/big-over show all 6 balls of an over (.0-.5); mid-over only ever
# has 3 (.0/.1/.2) - the DB query (store.fetch_mid_over_rows) already
# narrows the rows to that window, this just narrows the x-axis grid to
# match instead of drawing 3 permanently-empty slots.
GRID_SIZE = {"mid_over": 3}

# Where the opening stake limit sits on the right axis, as a fraction of its
# height. At 0.43 the first bar starts a little under half, so a rise to
# 1.5x reads around 65% and a doubling around 86% - both still on the chart
# without the axis having to rescale.
LIMIT_OPEN_HEIGHT = 0.43

COLOR_DOT_DEFAULT = "#00FFFF"
COLOR_DOT_ALERT = "#FF3333"
COLOR_BAR_HIGH = "#99004C"
COLOR_BAR_NORMAL = "#00A86B"
COLOR_BG = "#050811"
COLOR_GRID = "#1E2638"
COLOR_TITLE = "#FFB000"
COLOR_THRESHOLD = "#FFB000"
COLOR_RETURN_TEXT = "#00FF66"


# ---------------------------------------------------------------------------
# Bet-limit (Bat Barrier / Limit) axis formatting - Indian short-form (K/L)
# so a 6-figure limit stays readable on the axis and in the corner
# annotation. The bar's own inline text is always a plain integer.
# ---------------------------------------------------------------------------

def _granularity(value):
    """Step the shortened label can actually express at this magnitude."""
    if value < 1_000:
        return 1.0
    if value < 10_000:
        return 500.0
    if value < 100_000:
        return 1_000.0
    return 10_000.0


def _ceil_limit(value):
    """Rounds a stake limit UP to the granularity it will be displayed at,
    so nothing rounds to a figure finer than the label can show."""
    if value <= 0:
        return 0.0
    step = _granularity(value)
    return math.ceil(value / step) * step


def _trim(number):
    """Up to two decimals, trailing zeros dropped: 6.80 -> 6.8, 1.00 -> 1."""
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _format_limit(value):
    """Indian short form: K for thousand, L for lakh. 32000 -> '32K'."""
    if value is None:
        return ""
    value = float(value)
    if value >= 100_000:
        return _trim(value / 100_000) + "L"
    if value >= 1_000:
        return _trim(value / 1_000) + "K"
    return f"{value:.0f}"


def _limit_axis_range(open_limit, top=0.0):
    """
    Ceiling and tick step for the limit axis.

    The limit the market OPENED at sits at LIMIT_OPEN_HEIGHT of the axis, so
    the first bar starts with room to grow above and travel below - pinning
    the ceiling to the tallest bar instead left every bar against the roof.
    If the limit rises past the ceiling, the ceiling grows to contain it.
    """
    if open_limit <= 0:
        return 1000.0, 250.0
    opened = _ceil_limit(open_limit)
    step = _granularity(opened)
    ceiling = math.ceil((opened / LIMIT_OPEN_HEIGHT) / step) * step
    if top >= ceiling:
        ceiling = _ceil_limit(top) + _granularity(top)
    return ceiling, opened / 2


def _limit_ticks(ceiling, step, centre=None):
    """
    Ticks every `step`, always including the opening limit and the ceiling.

    Those two are the numbers the bar is read against - where the limit
    opened and where the axis tops out - so both are labelled even if they
    do not land on a step boundary.
    """
    values = []
    tick = 0.0
    while tick < ceiling - step * 0.5:
        values.append(tick)
        tick += step
    values.append(ceiling)

    if centre is not None and not any(abs(v - centre) < step * 0.1 for v in values):
        values.append(centre)

    values = sorted(set(values))
    labels = [_format_limit(v) if v else "0" for v in values]
    return {"tickmode": "array", "tickvals": values, "ticktext": labels}


def _left_axis(values, open_line, is_batsman, ball_index=None):
    """
    Builds the left (session) axis.

    Over and big-over charts place the NEWEST reading at the height
    scheduled for its ball - SESSION_BALL_HEIGHTS, running 60% on ball .0
    down to 25% on ball .5. The height comes from the ball number, not the
    session value, so how far through the over you are is readable from
    vertical position alone.

    Batsman charts have no six-ball cycle to pace against, so they keep a
    window sized to their own data: six runs at its smallest, growing only
    as far as the innings has actually travelled. The dashed THRESHOLD sits
    at the session-open value, which is one of the plotted points, so it
    stays inside the window by construction.
    """
    if not values:
        return dict(range=[0, 40], rangemode="tozero")

    low, high = min(values), max(values)

    if is_batsman or ball_index is None:
        # Six steps is the MINIMUM, not a cap. A quiet innings stays tightly
        # zoomed so a one-run move is a clear step; a longer one grows just
        # enough to keep both ends on screen rather than scrolling the start
        # of the innings off the top.
        span = max(2 * OVER_AXIS_HALF_RANGE, math.ceil(high - low) + 2)
        ceiling = math.ceil(high + 1)
        floor = ceiling - span
    else:
        # The rung this ball is scheduled to sit on.
        height = SESSION_BALL_HEIGHTS[min(ball_index, len(SESSION_BALL_HEIGHTS) - 1)]
        latest = values[-1]

        # Widen until the rung can be met without pushing any earlier ball
        # off an edge. Solving each edge for the span is what lets the
        # newest reading land exactly on its rung however far the over has
        # travelled - the alternative, clamping the range afterwards, would
        # knock it off.
        span = max(
            2 * OVER_AXIS_HALF_RANGE,
            (high + 1 - latest) / (1 - height),   # keep the highest under the roof
            (latest - low + 1) / height,          # keep the lowest off the floor
        )
        floor = latest - height * span
        ceiling = floor + span

    # Sessions are never negative, so a window hanging below zero would spend
    # its lower half on values that cannot occur. Raising the floor only ever
    # moves the line further from the bottom - a session of 2 with one ball
    # left then sits below its rung, which is honest: it really is nearly
    # done.
    if floor < 0:
        floor = 0
        ceiling = max(span, math.ceil(high + 1))

    dtick = 1 if span <= 12 else math.ceil(span / 10)
    return dict(range=[floor, ceiling], dtick=dtick, zeroline=False)


def _normalize_ball(raw):
    """Ensures every ball label carries a decimal (e.g. "37" -> "37.0"), so
    the fixed six-ball grid's own labels (which always run "X.0".."X.5")
    match the raw CSV value directly with no special-casing for the first
    ball of an over."""
    return raw if "." in raw else f"{raw}.0"


def build_dedicated_chart(df, session_type="single_over", color_memory=None):
    if color_memory is None:
        color_memory = {}

    fig = make_subplots(specs=[[{"secondary_y": True}]])

    if df is None or df.empty:
        fig.update_layout(
            title=dict(text="Waiting for Live Stream Data...", font=dict(color=COLOR_TITLE, size=18, family="Arial Black")),
            template="plotly_dark",
            paper_bgcolor=COLOR_BG,
            plot_bgcolor=COLOR_BG
        )
        return fig, "N/A"

    # Map market metadata. limit_col/min_col feed the over/big_over bar and
    # its corner annotation - the market's per-bet MIN/MAX stake, not the
    # separate max-payout-per-market figure (which the CSV still records,
    # it just isn't part of this chart's visual language).
    if session_type == "single_over":
        m_name = str(df["over_market_name"].iloc[-1])
        line_col, return_col = "over_session_runs", "over_return"
        limit_col, min_col = "over_max_bet", "over_min_bet"
        title_text = f"SINGLE OVER: {m_name}"
        is_batsman = False
        return_threshold = RETURN_THRESHOLD_OVER
    elif session_type == "mid_over":
        m_name = str(df["mid_market_name"].iloc[-1])
        line_col, return_col = "mid_session_runs", "mid_return"
        limit_col, min_col = "mid_max_bet", "mid_min_bet"
        title_text = f"MID OVER: {m_name}"
        is_batsman = False
        return_threshold = RETURN_THRESHOLD_OVER
    elif session_type == "big_over":
        b_market = str(df["big_over_market_name"].iloc[-1])
        s_market = str(df["over_market_name"].iloc[-1]) if "over_market_name" in df else ""
        m_name = f"{s_market} | {b_market}" if s_market else b_market
        line_col, return_col = "big_over_session_runs", "big_over_return"
        limit_col, min_col = "big_over_max_bet", "big_over_min_bet"
        title_text = f"BIG OVER: {m_name}"
        is_batsman = False
        return_threshold = RETURN_THRESHOLD_OVER
    elif session_type == "batsman_1":
        m_name = str(df["batsman_1_name"].iloc[-1])
        line_col, return_col = "batsman_1_session", "batsman_1_return"
        limit_col, min_col = None, None
        title_text = f"BATSMAN: {m_name}"
        is_batsman = True
        return_threshold = RETURN_THRESHOLD_BATSMAN
    else:
        m_name = str(df["batsman_2_name"].iloc[-1])
        line_col, return_col = "batsman_2_session", "batsman_2_return"
        limit_col, min_col = None, None
        title_text = f"BATSMAN: {m_name}"
        is_batsman = True
        return_threshold = RETURN_THRESHOLD_BATSMAN

    # Extract valid numerical entries
    valid_rows = []
    open_line = None
    open_return = None
    last_known_batsman_session = None  # chart-level forward-fill safety net

    for idx, row in df.iterrows():
        ov_val = _normalize_ball(str(row["completed_overs"]))

        if is_batsman:
            # Session and return are tracked INDEPENDENTLY: a genuinely
            # missing session doesn't block the return bar from showing
            # for that ball, and a missing return doesn't block the
            # session line from continuing (using the last known session)
            # - but the "both missing this poll" check must look at what
            # THIS poll actually had, before any forward-fill is applied,
            # otherwise a session forward-filled from 5 balls ago would
            # make every future poll look non-blank forever and a truly
            # blank step (neither value available) would never get
            # skipped. main.py's resolve_batsman() already forward-fills
            # each field independently before writing the CSV; this is a
            # chart-level safety net for the same rule (mainly covers the
            # first poll(s) before any session has ever been seen).
            try:
                session_this_poll = float(row[line_col])
            except (ValueError, TypeError):
                session_this_poll = None

            try:
                ret_val = float(row[return_col])
            except (ValueError, TypeError):
                ret_val = None

            if session_this_poll is None and ret_val is None:
                continue  # true blank step - neither value available this poll

            if session_this_poll is not None:
                last_known_batsman_session = session_this_poll
                line_val = session_this_poll
            else:
                line_val = last_known_batsman_session
        else:
            try:
                raw_line = float(row[line_col])
                ret_val = float(row[return_col])
            except (ValueError, TypeError):
                continue
            line_val = max(0.0, raw_line)

        # Bet-limit reading (over/big_over only - "N/A" from an unauthenticated
        # session, or a missing column on an older archived CSV, both land here
        # as None via the ValueError/KeyError catch, drawing no bar for that
        # point rather than a fake zero).
        if is_batsman:
            limit_val = None
            min_val = None
        else:
            try:
                limit_val = float(row[limit_col])
                if limit_val <= 0:
                    limit_val = None
            except (ValueError, TypeError, KeyError):
                limit_val = None
            try:
                min_val = float(row[min_col])
            except (ValueError, TypeError, KeyError):
                min_val = None

        if open_line is None and line_val is not None:
            open_line = line_val
            open_return = ret_val

        valid_rows.append({
            "ball": ov_val,
            "line": line_val,
            "return": ret_val,
            "limit": limit_val,
            "min_stake": min_val
        })

    if not valid_rows:
        fig.update_layout(
            title=dict(text=f"{title_text} (Waiting for Lines)", font=dict(color=COLOR_TITLE, size=18, family="Arial Black")),
            template="plotly_dark",
            paper_bgcolor=COLOR_BG,
            plot_bgcolor=COLOR_BG
        )
        return fig, m_name

    # NOTE: batsman sessions must stay on screen for the batsman's whole
    # innings - the chart should only clear when he's no longer the
    # current batsman in the CSV (handled by main.py's archive-on-change),
    # not on a rolling window. An earlier fix trimmed this to the last 20
    # polls to stop old spikes from inflating the axis, but that made the
    # chart visibly "wipe" every ~70s even though the same batsman was
    # still in - wrong tradeoff. The axis padding below (max_return * 1.5
    # + 20) already caps any bar at ~55-67% of the chart height on its
    # own, regardless of history length, so no windowing is needed to
    # prevent ceiling-hugging.

    # Points where the session value increased between two consecutive
    # readings WHILE STILL ON THE SAME BALL (no new ball bowled in
    # between) - the signal the red dot exists to flag. Keyed by
    # (ball_label, occurrence_index_within_that_ball) since a single ball
    # can carry more than one point in the line/dots series below.
    moved_up_mid_ball = set()

    if not is_batsman:
        # -------------------------------------------------------------------
        # FIXED 6-BALL GRID FOR OVER & BIG OVER CHARTS (.0 to .5)
        # Always show all 6 slots/bars of the current bowling over (empty
        # slots for balls not yet bowled), so the axis order and bar
        # count/width never shift as data arrives. Anchored to the CURRENT
        # over (the latest row's ball), not the first row's - big_over's
        # market name only changes when a fixed threshold is crossed (e.g.
        # it stays "10 Over" for every ball from over 6 through over 10), so
        # the filtered subset can span many overs, and anchoring to the
        # FIRST row froze the grid on whichever over this market first
        # appeared in, silently dropping every ball from every over after
        # that (looked exactly like the chart being "stuck").
        # -------------------------------------------------------------------
        try:
            base_over = int(float(valid_rows[-1]["ball"]))
            x_balls = [f"{base_over}.{b}" for b in range(GRID_SIZE.get(session_type, 6))]
        except (ValueError, TypeError, IndexError):
            x_balls = []
            for r in valid_rows:
                if r["ball"] not in x_balls:
                    x_balls.append(r["ball"])

        # BAR: always exactly one column per ball - the latest reading. Bar
        # traces SUM y-values that share an x-category (the "return
        # shoot-up" bug fixed below for batsman), so the bar must stay
        # strictly one point per ball no matter how many polls came in for
        # it, and a mid-ball value change must NEVER add a new bar.
        latest_by_ball = {}
        for r in valid_rows:
            latest_by_ball[r["ball"]] = r
        bar_rows = [latest_by_ball.get(lbl) for lbl in x_balls]

        # LINE/DOTS (session): if the value changes mid-ball (no new ball
        # bowled), every DISTINCT value it saw is plotted, but all of them
        # stay on that SAME ball's x-category - Scatter traces (unlike
        # Bar) don't sum duplicate x-category values, they just draw each
        # point where it belongs, so the jump shows as a second dot
        # stacked in the same column/step instead of spawning a new bar.
        line_x = []
        line_rows = []
        line_point_keys = []
        for lbl in x_balls:
            bucket = []
            for r in valid_rows:
                if r["ball"] != lbl:
                    continue
                if not bucket or r["line"] != bucket[-1]["line"]:
                    bucket.append(r)
            if not bucket:
                line_x.append(lbl)
                line_rows.append(None)
                line_point_keys.append((lbl, 0))
                continue
            for j, r in enumerate(bucket):
                line_x.append(lbl)
                line_rows.append(r)
                line_point_keys.append((lbl, j))
                if j > 0 and r["line"] > bucket[j - 1]["line"]:
                    moved_up_mid_ball.add((lbl, j))
    else:
        # THE ACTUAL "RETURN SHOOT-UP" BUG: batsman sessions get polled
        # every few seconds while play sits at the same ball, so the same
        # ball repeats across many consecutive valid_rows. A Bar trace with
        # duplicate x-axis category values gets its y-values summed at that
        # category by Plotly - e.g. 13 polls of return=110 on the same ball
        # renders as a bar of ~1430, blowing straight through the axis
        # ceiling. Collapse to one point per ball (latest reading wins) for
        # BOTH the bar and the line/dots.
        seen_order = []
        row_by_ball = {}
        for r in valid_rows:
            lbl = r["ball"]
            if lbl not in row_by_ball:
                seen_order.append(lbl)
            row_by_ball[lbl] = r
        x_balls = seen_order
        bar_rows = [row_by_ball[lbl] for lbl in x_balls]
        line_x = x_balls
        line_rows = bar_rows
        line_point_keys = [(lbl, 0) for lbl in x_balls]

    # Over/big_over bars plot the market's max-stake LIMIT as their height -
    # the return still decides the bar's colour (below), it just isn't the
    # bar itself anymore. A missing limit draws no bar rather than
    # substituting the return, which would put a non-limit value on the
    # limit axis. Batsman bars are unchanged: the return is still their bar.
    y_bars = [(r["return"] if is_batsman else r["limit"]) if r else None for r in bar_rows]
    y_lines = [r["line"] if r else None for r in line_rows]

    # Color Memory Retention: bars keyed by ball label (exactly one per
    # ball); dots keyed by (ball, occurrence) so a ball with more than one
    # point (a mid-ball jump) memoizes each point's color independently.
    mem_key = f"{session_type}_{m_name}"
    if mem_key not in color_memory:
        color_memory[mem_key] = {"dots": {}, "bars": {}}

    mem = color_memory[mem_key]

    # The most recent bar/point still "live" (more polls can still arrive
    # for it) needs its color recomputed every render, since a mid-ball
    # increase (or, for batsman, a line drop against the prior ball) might
    # only become detectable a few polls after it was first seen and
    # cached. Everything before it is done, so it stays frozen.
    last_active_bar_idx = max((i for i, r in enumerate(bar_rows) if r is not None), default=None)
    last_active_line_idx = max((i for i, r in enumerate(line_rows) if r is not None), default=None)

    for i, r in enumerate(bar_rows):
        if r is None or r["return"] is None:
            continue  # no bar drawn for this point (return not available) - nothing to color
        lbl = x_balls[i]
        if lbl not in mem["bars"] or i == last_active_bar_idx:
            mem["bars"][lbl] = COLOR_BAR_HIGH if r["return"] > return_threshold else COLOR_BAR_NORMAL

    prev_line = None
    for i, r in enumerate(line_rows):
        if r is None:
            continue
        key = line_point_keys[i]
        if key not in mem["dots"] or i == last_active_line_idx:
            curr_line = r["line"]
            if not is_batsman and key in moved_up_mid_ball:
                mem["dots"][key] = COLOR_DOT_ALERT  # Session moved up without a new ball being bowled -> Red Dot
            elif is_batsman and prev_line is not None and curr_line is not None and curr_line < prev_line:
                mem["dots"][key] = COLOR_DOT_ALERT  # Line drop -> Red Dot
            else:
                mem["dots"][key] = COLOR_DOT_DEFAULT
        if r["line"] is not None:
            prev_line = r["line"]

    bar_colors = [mem["bars"].get(x_balls[i], COLOR_BAR_NORMAL) for i in range(len(x_balls))]
    dot_colors = [mem["dots"].get(line_point_keys[i], COLOR_DOT_DEFAULT) for i in range(len(line_rows))]

    # Stacking order: bars sit at the back, the session line and its dots
    # sit on top, so the highlighted (colored) points stay readable instead
    # of being covered by the bars. Trace add-order alone doesn't reliably
    # control this once traces are split across a secondary y-axis (the
    # secondary axis's traces can render above the primary axis's
    # regardless of add order), so zorder is set explicitly.

    # 1. Right Y-Axis: batsman bars are the return; over/big_over bars are
    # the max-stake limit (colour still reflects the return threshold
    # either way - see bar_colors above). Hover always shows both, since
    # the limit bar alone would otherwise hide the actual return that's
    # driving its colour. Over bars carry the exact limit inside them (in
    # plain integer form, not K/L-shortened); batsman bars keep their
    # return above, where there is room.
    bar_name = "Return Odds" if is_batsman else "Bat Barrier / Limit"
    bar_label = lambda v: f"{int(v)}" if (v is not None and v > 0) else ""  # noqa: E731
    fig.add_trace(
        gg.Bar(
            x=x_balls,
            y=y_bars,
            name=bar_name,
            marker_color=bar_colors,
            opacity=0.7,
            width=0.5,
            text=[bar_label(v) for v in y_bars],
            textposition="outside" if is_batsman else "inside",
            insidetextanchor="middle",
            textfont=dict(color=COLOR_RETURN_TEXT if is_batsman else "#FFFFFF", size=12),
            customdata=[[r["return"] if r else None] for r in bar_rows],
            hovertemplate=f"Ball %{{x}}<br>{bar_name} %{{y}}<br>Return %{{customdata[0]}}<extra></extra>",
            zorder=0
        ),
        secondary_y=True
    )

    # 2. Left Y-Axis: Cyan Session Line
    # NOTE: uses line_x, not x_balls - line_x can repeat a ball's own label
    # (a mid-ball jump plots a second point at that SAME x-category), while
    # x_balls/bar_rows above stays fixed at exactly one entry per ball.
    #
    # connectgaps=True: a blank step (no session value found for that
    # ball) must NOT break the line - it draws straight from the last
    # visible point to the next one that has a value (e.g. 17.2 -> 17.4
    # if 17.3 came back blank), skipping over the gap instead of leaving a
    # visible break in it.
    fig.add_trace(
        gg.Scatter(
            x=line_x,
            y=y_lines,
            mode="lines",
            name="Session Line",
            line=dict(color=COLOR_DOT_DEFAULT, width=3),
            connectgaps=True,
            hoverinfo="skip",
            zorder=1
        ),
        secondary_y=False
    )

    # 3. Left Y-Axis: Scatter Dots + Direct Value Annotations
    fig.add_trace(
        gg.Scatter(
            x=line_x,
            y=y_lines,
            mode="markers+text",
            name="Dots",
            text=[f"{int(v)}" if v is not None else "" for v in y_lines],
            textposition="top center",
            textfont=dict(color=COLOR_DOT_DEFAULT, size=13),
            marker=dict(color=dot_colors, size=11, line=dict(color="white", width=1.5)),
            hovertemplate="Ball %{x}<br>Session %{y}<extra></extra>",
            zorder=2
        ),
        secondary_y=False
    )

    # 4. Stake-limit annotation (OVER/BIG_OVER ONLY) - the min/max bet the
    # book publishes for this market right now, shown top-right so it sits
    # alongside the session without competing with it. Uses the same K/L
    # short-form as the axis ticks for the max side; the min side is small
    # enough to always show in full.
    if not is_batsman:
        last = next((r for r in reversed(valid_rows) if r.get("min_stake") is not None), None)
        if last is not None:
            lo, hi = last.get("min_stake"), last.get("limit")
            fig.add_annotation(
                text=(f"Min/Max  {lo:g} / {_format_limit(_ceil_limit(hi))}" if hi is not None else f"Min  {lo:g}"),
                xref="paper", yref="paper", x=1.0, y=1.06,
                xanchor="right", showarrow=False,
                font=dict(color="#7A8AA8", size=11),
            )

    # 5. Threshold Line (BATSMAN SESSIONS ONLY) - the session-open reference
    # value. Was #888888 (gray) at width 1.5 against a near-black
    # background, which was effectively invisible; bumped to a bright,
    # high-contrast color/width and labeled at the top of the chart so the
    # threshold is unmistakable, not just a faint dashed line to spot.
    #
    # x0/x1 are numeric category INDEXES (0 .. len(x_balls)-1), not the
    # category label strings. Plotly's add_shape() does not reliably map
    # string x0/x1 onto a category-type axis - passing x_balls[0]/x_balls[-1]
    # directly rendered the line as a short segment stuck near the middle of
    # the plot instead of spanning it edge to edge (reproduced and confirmed
    # in isolation). Numeric index positions map onto category axes
    # correctly and stretch the line across the full left-to-right width.
    if is_batsman and open_line is not None:
        fig.add_shape(
            type="line",
            x0=0, x1=len(x_balls) - 1,
            y0=open_line, y1=open_line,
            line=dict(color=COLOR_THRESHOLD, width=2.5, dash="dash"),
            secondary_y=False
        )
        fig.add_annotation(
            text=f"THRESHOLD: {open_line:g}",
            xref="paper", yref="paper",
            x=0.5, y=1.12,
            showarrow=False,
            font=dict(color=COLOR_THRESHOLD, size=14, family="Arial Black")
        )

    # Which ball of the over the newest reading belongs to - that is the
    # rung it sits on. Taken from the x label rather than the count of
    # points, because a ball can contribute several readings when the line
    # moves mid-ball.
    ball_index = None
    if not is_batsman:
        for label, row in zip(reversed(line_x), reversed(line_rows)):
            if row is None or row.get("line") is None:
                continue
            _, _, suffix = str(label).rpartition(".")
            if suffix.isdigit():
                ball_index = int(suffix)
            break

    # Left Y-Axis Dynamic Range (ignore empty/not-yet-bowled grid slots)
    numeric_lines = [v for v in y_lines if v is not None]
    left_axis = _left_axis(numeric_lines, open_line, is_batsman, ball_index)

    # Right Y-Axis Range
    if is_batsman:
        # 1:1 value range (prevents 300K stretching). right_y_max chases
        # whatever the current max return is. A bar that IS the current max
        # will always land at 1/headroom of the chart height - e.g. a 1.2
        # multiplier pins every new local max to a fixed ~83% no matter its
        # actual value, which reads as the bar "shooting up to max" even for
        # a perfectly normal number. A flat pad plus a looser multiplier
        # keeps it in the ~55-65% band instead of hugging the ceiling.
        numeric_bars = [v for v in y_bars if v is not None]
        max_return = max(numeric_bars) if numeric_bars else 150
        right_y_max = max(150, max_return * 1.5 + 20)
        yaxis2_extra = {}
    else:
        # The limit the market OPENED at sits at LIMIT_OPEN_HEIGHT of the
        # axis (see _limit_axis_range), so a jump or a cut in the book's
        # limit is visible instead of every bar hugging the roof.
        numeric_bars = [v for v in y_bars if v is not None]
        top_limit = max(numeric_bars) if numeric_bars else 0.0
        open_limit = next((r["limit"] for r in bar_rows if r and r["limit"]), top_limit or 1000.0)
        right_y_max, limit_tick_step = _limit_axis_range(open_limit, top_limit)
        right_centre = _ceil_limit(open_limit)
        yaxis2_extra = _limit_ticks(right_y_max, limit_tick_step, right_centre)

    fig.update_layout(
        title=dict(text=title_text, font=dict(color=COLOR_TITLE, size=18, family="Arial Black")),
        xaxis=dict(
            type="category",
            categoryorder="array",
            categoryarray=x_balls,
            title="Over (Ball)",
            showgrid=True,
            gridcolor=COLOR_GRID
        ),
        yaxis=dict(
            title="Session (Run)" if is_batsman else "Session Target",
            showgrid=True,
            gridcolor=COLOR_GRID,
            color=COLOR_DOT_DEFAULT,
            **left_axis
        ),
        yaxis2=dict(
            title=bar_name,
            range=[0, right_y_max],
            rangemode="tozero",
            showgrid=False,
            color=COLOR_RETURN_TEXT,
            **yaxis2_extra
        ),
        showlegend=False,
        template="plotly_dark",
        paper_bgcolor=COLOR_BG,
        plot_bgcolor=COLOR_BG,
        margin=dict(l=40, r=40, t=80 if is_batsman else 50, b=40),
        transition=dict(duration=0),
        uirevision=mem_key
    )

    return fig, m_name
