# chart_builder.py
"""
Chart rendering.

Reading rules, in the order they matter:

  - Over and big-over charts are a FIXED SIX-BALL GRID for the over in
    progress (.0 to .5). Empty slots stay empty so bar count and width never
    shift as the over fills in. On completion the chart is archived and the
    next over starts a fresh grid.

  - A session line can move more than once WITHIN a single ball. Every
    distinct mid-ball value is drawn as its own dot, all stacked on that
    ball's x-category. Scatter traces do not merge duplicate categories, so
    the moves show as separate dots in one column.

  - Bars are strictly ONE per ball (the latest reading). A Bar trace SUMS
    y-values sharing an x-category, so 13 polls of return 110 on one ball
    would otherwise render as a single bar of 1430.

  - Red dot means the line moved AGAINST you:
        over / big over -> the session moved UP mid-ball (no new ball bowled)
        batsman         -> the line DROPPED against the previous ball

  - Batsman charts run the whole innings, one point per ball, with a dashed
    THRESHOLD line at the session-open value (the first reading seen) so every
    later move is read against where the session opened.
"""

import math

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from config import (
    COLOR_BAR_HIGH,
    COLOR_BAR_NORMAL,
    COLOR_BG,
    COLOR_DOT_ALERT,
    COLOR_DOT_DEFAULT,
    COLOR_GRID,
    COLOR_TITLE,
    LIMIT_OPEN_HEIGHT,
    OVER_AXIS_HALF_RANGE,
    RETURN_THRESHOLD_BATSMAN,
    RETURN_THRESHOLD_OVER,
    SESSION_BALL_HEIGHTS,
)

_SERIES = {
    "single_over": ("SINGLE OVER", False, RETURN_THRESHOLD_OVER),
    "mid_over": ("MID OVER", False, RETURN_THRESHOLD_OVER),
    "big_over": ("BIG OVER", False, RETURN_THRESHOLD_OVER),
    "batsman_1": ("BATSMAN", True, RETURN_THRESHOLD_BATSMAN),
    "batsman_2": ("BATSMAN", True, RETURN_THRESHOLD_BATSMAN),
}

# Single/big-over show all 6 balls of an over (.0-.5); mid-over only ever has
# 3 (.0/.1/.2) - the DB query (store.fetch_mid_over_rows) already narrows the
# rows to that window, this just narrows the x-axis grid to match instead of
# drawing 3 permanently-empty slots.
_GRID_SIZE = {"mid_over": 3}

COLOR_THRESHOLD = "#FFB000"
COLOR_RETURN_TEXT = "#00FF66"
# Limit labels sit ON the bar, centred, with the cyan session line crossing the
# same space - so the colour has to clear BOTH bar fills and stay separable
# from the line.
#
# Measured against the fills as they actually render (0.7 opacity over the
# surface): this yellow is 4.9:1 on the normal bar and 11.0:1 on the flagged
# one. Gold, amber and orange all came in UNDER the 4.5 floor on the green
# fill, so "brighter" was the wrong instinct - lighter is what reads. Yellow
# against cyan is a wide hue separation even where the luminances are close,
# which is what keeps the number legible where the line passes through it.
COLOR_BAR_TEXT = "#FFF59D"
BAR_TEXT_SIZE = 13


def _left_axis(values, open_line, is_batsman, ball_index=None):
    """
    Builds the left (session) axis.

    Over and big-over charts place the NEWEST reading at the height scheduled
    for its ball - SESSION_BALL_HEIGHTS, running 60% on ball .0 down to 25% on
    ball .5. The height comes from the ball number, not the session value, so
    how far through the over you are is readable from vertical position alone.

    Batsman charts have no six-ball cycle to pace against, so they keep a window
    sized to their own data: six runs at its smallest, growing only as far as
    the innings has actually travelled. The dashed THRESHOLD sits at the
    session-open value, which is one of the plotted points, so it stays inside
    the window by construction.
    """
    if not values:
        return dict(range=[0, 40], rangemode="tozero")

    low, high = min(values), max(values)

    if is_batsman or ball_index is None:
        # Six steps is the MINIMUM, not a cap. A quiet innings stays tightly
        # zoomed so a one-run move is a clear step; a longer one grows just
        # enough to keep both ends on screen rather than scrolling the start of
        # the innings off the top.
        span = max(2 * OVER_AXIS_HALF_RANGE, math.ceil(high - low) + 2)
        ceiling = math.ceil(high + 1)
        floor = ceiling - span
    else:
        # The rung this ball is scheduled to sit on.
        height = SESSION_BALL_HEIGHTS[min(ball_index, len(SESSION_BALL_HEIGHTS) - 1)]
        latest = values[-1]

        # Widen until the rung can be met without pushing any earlier ball off
        # an edge. Solving each edge for the span is what lets the newest
        # reading land exactly on its rung however far the over has travelled -
        # the alternative, clamping the range afterwards, would knock it off.
        span = max(
            2 * OVER_AXIS_HALF_RANGE,
            (high + 1 - latest) / (1 - height),   # keep the highest under the roof
            (latest - low + 1) / height,          # keep the lowest off the floor
        )
        floor = latest - height * span
        ceiling = floor + span

    # Sessions are never negative, so a window hanging below zero would spend
    # its lower half on values that cannot occur. Raising the floor only ever
    # moves the line further from the bottom - a session of 2 with one ball left
    # then sits below its rung, which is honest: it really is nearly done.
    if floor < 0:
        floor = 0
        ceiling = max(span, math.ceil(high + 1))

    dtick = 1 if span <= 12 else math.ceil(span / 10)
    return dict(range=[floor, ceiling], dtick=dtick, zeroline=False)


def _blank(title: str):
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.update_layout(
        title=dict(text=title, font=dict(color=COLOR_TITLE, size=18, family="Arial Black")),
        template="plotly_dark",
        paper_bgcolor=COLOR_BG,
        plot_bgcolor=COLOR_BG,
        margin=dict(l=40, r=40, t=50, b=40),
    )
    return fig


def _num(value):
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return None if value != value else value  # drop NaN


def _granularity(value: float) -> float:
    """Step the shortened label can actually express at this magnitude."""
    if value < 1_000:
        return 1.0
    if value < 10_000:
        return 500.0          # shown to a half-K
    if value < 100_000:
        return 1_000.0        # shown to a whole K
    return 10_000.0           # shown to a tenth of a lakh


def ceil_limit(value: float) -> float:
    """
    Rounds a stake limit UP to the granularity it will be displayed at.

    Matched to how the number reads once shortened, so nothing is rounded to a
    figure finer than the label can show:

        6250   -> 6500     ("6.5K")
        31250  -> 32000    ("32K")
        676000 -> 680000   ("6.8L")
    """
    if value <= 0:
        return 0.0
    step = _granularity(value)
    return math.ceil(value / step) * step


def format_limit(value: float) -> str:
    """
    Indian short form: K for thousand, L for lakh.

        6500 -> "6.5K"     32000 -> "32K"     680000 -> "6.8L"
    """
    if value is None:
        return ""
    value = float(value)
    if value >= 100_000:
        return _trim(value / 100_000) + "L"
    if value >= 1_000:
        return _trim(value / 1_000) + "K"
    return f"{value:.0f}"


def _trim(number: float) -> str:
    """Up to two decimals, with trailing zeros dropped: 6.80 -> 6.8, 1.00 -> 1."""
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _return_axis(open_return: float, top: float = 0.0) -> tuple[float, float]:
    """
    Ceiling and tick step for a batsman chart's return axis.

    Same idea as the limit axis on the over charts: the return the session
    OPENED at sits at LIMIT_OPEN_HEIGHT of the height, so a later jump or drop
    changes the bar's height visibly. Chasing the running maximum instead left
    a run of identical 110s pinned near the top, where a move to 130 or down to
    90 barely registered.

    Returns are small round numbers, so the ceiling is rounded to a step of 10
    rather than the K/L granularity the stake limits use.
    """
    if open_return <= 0:
        return 150.0, 50.0

    step = 10.0
    ceiling = math.ceil((open_return / LIMIT_OPEN_HEIGHT) / step) * step

    if top >= ceiling:
        ceiling = math.ceil((top * 1.15) / step) * step

    # Aim for roughly five gridlines, snapped to a round number.
    tick = math.ceil((ceiling / 5) / step) * step
    return ceiling, max(tick, step)


def _round_limit_axis(open_limit: float, top: float = 0.0) -> tuple[float, float]:
    """
    Ceiling and tick step for the limit axis.

    The limit the market OPENED at sits at LIMIT_OPEN_HEIGHT of the axis, so
    the first bar starts around 60% with room to grow above and plenty of
    travel below. Pinning the ceiling to the tallest bar instead left every bar
    against the roof - a limit that jumped looked identical to one that had not.

    Bars are drawn from zero, so the floor stays at zero. If the limit rises
    past the ceiling, the ceiling grows to contain it: the opening value then
    sits lower, which is itself the signal that the book has widened a long way.
    """
    if open_limit <= 0:
        return 1000.0, 250.0

    opened = ceil_limit(open_limit)

    # Rounded at the OPENING value's granularity, not the ceiling's own - a
    # coarser step would drag the opening bar well off its intended height.
    step = _granularity(opened)
    ceiling = math.ceil((opened / LIMIT_OPEN_HEIGHT) / step) * step

    if top >= ceiling:
        ceiling = ceil_limit(top) + _granularity(top)

    return ceiling, opened / 2


def _return_ticks(ceiling: float, step: float, opened: float | None = None) -> dict:
    """Plain-number ticks, always including the value the session opened at."""
    values = []
    tick = 0.0
    while tick < ceiling - step * 0.5:
        values.append(tick)
        tick += step
    values.append(ceiling)

    if opened is not None and not any(abs(v - opened) < step * 0.25 for v in values):
        values.append(opened)

    values = sorted(set(values))
    return {"tickmode": "array", "tickvals": values,
            "ticktext": [f"{v:.0f}" for v in values]}


def _limit_ticks(ceiling: float, step: float, centre: float | None = None) -> dict:
    """
    Only the references that carry meaning: zero, where the limit OPENED, and
    the ceiling.

    A full ladder of intermediate ticks put six labels down the right-hand side
    of a chart that already has a session line, its dots and their values - the
    numbers stopped being readable. Three is enough to place any bar.
    """
    values = [0.0, ceiling]
    if centre is not None and 0 < centre < ceiling:
        values.append(centre)
    values = sorted(set(values))
    labels = [format_limit(v) if v else "0" for v in values]
    return {"tickmode": "array", "tickvals": values, "ticktext": labels}


def _dot_labels(line_x, y_lines) -> list:
    """
    Labels every dot, except in a mid-ball stack where only the ends are named.

    A ball whose line moved several times draws a dot per move, all in one
    column. Labelling each one piles four or five numbers on top of each other
    and none of them can be read. The first and last carry the move - where the
    ball started and where it ended - and the dots between are still drawn, just
    not annotated.
    """
    per_ball: dict = {}
    for index, ball in enumerate(line_x):
        if y_lines[index] is not None:
            per_ball.setdefault(ball, []).append(index)

    keep = set()
    for indexes in per_ball.values():
        keep.add(indexes[0])
        keep.add(indexes[-1])

    return [
        f"{int(value)}" if (value is not None and index in keep) else ""
        for index, value in enumerate(y_lines)
    ]


def _collect(rows, is_batsman):
    """
    Turns raw readings into plottable points.

    Over charts need BOTH a line and a return for a point to exist. Batsman
    charts track the two independently: a missing return must not hide the
    session line, and a missing session falls back to the last known one for
    that batter - only a poll with neither is skipped.
    """
    points = []
    last_known_session = None

    for row in rows:
        ball = str(row.get("overs_str"))
        line = _num(row.get("line"))
        ret = _num(row.get("ret"))
        limit = _num(row.get("max_stake"))

        if is_batsman:
            if line is None and ret is None:
                continue
            if line is not None:
                last_known_session = line
            else:
                line = last_known_session
        else:
            if line is None or ret is None:
                continue
            line = max(0.0, line)

        # Over charts plot the LIMIT as the bar height; the return still decides
        # the bar's colour. A missing limit draws NO bar - substituting the
        # return there would put a value on the limit axis that is not a limit.
        # Batsman charts keep the return as their bar.
        bar = ret if is_batsman else limit

        points.append({"ball": ball, "line": line, "return": ret, "bar": bar})

    return points


def _over_series(points, base_over, grid_size=6):
    """
    Fixed-width ball grid for the over in progress - six balls (.0-.5) for
    single/big-over, three (.0/.1/.2) for mid-over (see _GRID_SIZE).

    Returns (x_balls, bar_rows, line_x, line_rows, line_keys, moved_up_mid_ball).
    """
    x_balls = [f"{base_over}.{b}" for b in range(grid_size)]

    # Exactly one bar per ball - the latest reading.
    latest_by_ball = {}
    for point in points:
        latest_by_ball[point["ball"]] = point
    bar_rows = [latest_by_ball.get(label) for label in x_balls]

    # The line keeps every distinct value the ball saw, in order.
    line_x, line_rows, line_keys = [], [], []
    moved_up_mid_ball = set()

    for label in x_balls:
        bucket = []
        for point in points:
            if point["ball"] != label:
                continue
            if not bucket or point["line"] != bucket[-1]["line"]:
                bucket.append(point)

        if not bucket:
            line_x.append(label)
            line_rows.append(None)
            line_keys.append((label, 0))
            continue

        for index, point in enumerate(bucket):
            line_x.append(label)
            line_rows.append(point)
            line_keys.append((label, index))
            if index > 0 and point["line"] > bucket[index - 1]["line"]:
                moved_up_mid_ball.add((label, index))

    return x_balls, bar_rows, line_x, line_rows, line_keys, moved_up_mid_ball


def _batsman_series(points):
    """One point per ball for the whole innings, latest reading per ball."""
    order, by_ball = [], {}
    for point in points:
        if point["ball"] not in by_ball:
            order.append(point["ball"])
        by_ball[point["ball"]] = point

    rows = [by_ball[label] for label in order]
    return order, rows, order, rows, [(label, 0) for label in order], set()


def build_chart(rows, series="single_over", color_memory=None, extra_title=None, over_int=None):
    """Returns (figure, market_name)."""
    if color_memory is None:
        color_memory = {}

    label, is_batsman, return_threshold = _SERIES.get(series, _SERIES["single_over"])

    if not rows:
        return _blank("Waiting for Live Stream Data..."), "N/A"

    market_name = str(rows[-1].get("market") or "N/A")
    title_text = f"{label}: {market_name}"
    if extra_title:
        title_text = f"{label}: {extra_title} | {market_name}"

    points = _collect(rows, is_batsman)
    if not points:
        return _blank(f"{title_text} (Waiting for Lines)"), market_name

    # The session-open value: the first reading of this session, drawn as the
    # batsman threshold so later movement is read against where it opened.
    open_line = next((p["line"] for p in points if p["line"] is not None), None)

    if is_batsman:
        x_balls, bar_rows, line_x, line_rows, line_keys, moved_up = _batsman_series(points)
    else:
        base = over_int
        if base is None:
            try:
                base = int(float(points[-1]["ball"]))
            except (TypeError, ValueError):
                base = None
        if base is None:
            return _blank(f"{title_text} (Waiting for Lines)"), market_name
        x_balls, bar_rows, line_x, line_rows, line_keys, moved_up = _over_series(
            points, base, grid_size=_GRID_SIZE.get(series, 6)
        )

    y_bars = [r["bar"] if r else None for r in bar_rows]
    y_lines = [r["line"] if r else None for r in line_rows]

    # --------------------------------------------------------------- colour ----
    # A colour is frozen once its point is settled, but the most recent point is
    # recomputed every render: more polls can still arrive for it, and a mid-ball
    # move may only become detectable after the colour was first cached.
    bar_name = "Return Odds" if is_batsman else "Limit"
    # Limits are large numbers; shortened they stay readable above the bars.
    bar_label = lambda v: f"{int(v)}" if (v is not None and v > 0) else ""  # noqa: E731
    mem = color_memory.setdefault(f"{series}_{market_name}", {"dots": {}, "bars": {}})
    last_bar = max((i for i, r in enumerate(bar_rows) if r is not None), default=None)
    last_line = max((i for i, r in enumerate(line_rows) if r is not None), default=None)

    for i, row in enumerate(bar_rows):
        if row is None or row["bar"] is None:
            continue
        ball = x_balls[i]
        if ball not in mem["bars"] or i == last_bar:
            mem["bars"][ball] = COLOR_BAR_HIGH if row["return"] > return_threshold else COLOR_BAR_NORMAL

    prev_line = None
    for i, row in enumerate(line_rows):
        if row is None:
            continue
        key = line_keys[i]
        if key not in mem["dots"] or i == last_line:
            if not is_batsman and key in moved_up:
                mem["dots"][key] = COLOR_DOT_ALERT      # session moved up mid-ball
            elif is_batsman and prev_line is not None and row["line"] is not None \
                    and row["line"] < prev_line:
                mem["dots"][key] = COLOR_DOT_ALERT      # batsman line dropped
            else:
                mem["dots"][key] = COLOR_DOT_DEFAULT
        if row["line"] is not None:
            prev_line = row["line"]

    bar_colors = [mem["bars"].get(ball, COLOR_BAR_NORMAL) for ball in x_balls]
    dot_colors = [mem["dots"].get(key, COLOR_DOT_DEFAULT) for key in line_keys]

    # --------------------------------------------------------------- traces ----
    # zorder is explicit: once traces are split across a secondary y-axis, add
    # order alone does not keep the bars behind the line and dots.
    fig = make_subplots(specs=[[{"secondary_y": True}]])

    fig.add_trace(
        go.Bar(
            x=x_balls, y=y_bars, name=bar_name,
            marker_color=bar_colors, opacity=0.7, width=0.5,
            text=[bar_label(v) for v in y_bars],
            # Over bars carry the exact limit inside them; batsman bars keep
            # their return above, where there is room.
            textposition="outside" if is_batsman else "inside",
            insidetextanchor="middle",
            textfont=dict(color=COLOR_RETURN_TEXT, size=12),
            # insidetextfont is what actually governs text drawn INSIDE a bar.
            # Leaving it unset let Plotly pick its own auto-contrast colour and
            # silently override textfont - which is why the limit rendered dark
            # and tiny however the outer font was set.
            insidetextfont=dict(color=COLOR_BAR_TEXT, size=BAR_TEXT_SIZE,
                                family="Arial Black"),
            # Never shrink the limit to fit - an unreadable number is worse
            # than one that overflows its bar.
            constraintext="none",
            customdata=[[r["return"] if r else None] for r in bar_rows],
            hovertemplate=(f"Ball %{{x}}<br>{bar_name} %{{y}}"
                           "<br>Return %{customdata[0]}<extra></extra>"),
            zorder=0,
        ),
        secondary_y=True,
    )
    fig.add_trace(
        go.Scatter(
            x=line_x, y=y_lines, mode="lines", name="Session Line",
            line=dict(color=COLOR_DOT_DEFAULT, width=3),
            # A ball with no reading must not break the line: draw straight
            # through to the next ball that has one.
            connectgaps=True,
            hoverinfo="skip", zorder=1,
        ),
        secondary_y=False,
    )
    fig.add_trace(
        go.Scatter(
            x=line_x, y=y_lines, mode="markers+text", name="Dots",
            text=_dot_labels(line_x, y_lines),
            textposition="top center", textfont=dict(color=COLOR_DOT_DEFAULT, size=13),
            marker=dict(color=dot_colors, size=11, line=dict(color="white", width=1.5)),
            hovertemplate="Ball %{x}<br>Session %{y}<extra></extra>", zorder=2,
        ),
        secondary_y=False,
    )

    if not is_batsman:
        # Stake limits the book publishes for this market, shown as a caption so
        # they sit alongside the session without competing with it.
        last = next((r for r in reversed(rows) if r.get("min_stake") is not None), None)
        if last is not None:
            lo, hi = last.get("min_stake"), last.get("max_stake")
            fig.add_annotation(
                text=(f"Min/Max  {lo:g} / {format_limit(ceil_limit(hi))}"
                      if hi is not None else f"Min  {lo:g}"),
                xref="paper", yref="paper", x=1.0, y=1.06,
                xanchor="right", showarrow=False,
                font=dict(color="#7A8AA8", size=11),
            )

    if is_batsman and open_line is not None:
        # x0/x1 are numeric category INDEXES: Plotly does not map category label
        # strings onto a category axis reliably, and passing labels renders a
        # short segment near the middle instead of spanning the plot.
        fig.add_shape(
            type="line", x0=0, x1=max(0, len(x_balls) - 1),
            y0=open_line, y1=open_line,
            line=dict(color=COLOR_THRESHOLD, width=2.5, dash="dash"),
            secondary_y=False,
        )
        fig.add_annotation(
            text=f"THRESHOLD: {open_line:g}",
            xref="paper", yref="paper", x=0.5, y=1.12, showarrow=False,
            font=dict(color=COLOR_THRESHOLD, size=14, family="Arial Black"),
        )

    numeric_lines = [v for v in y_lines if v is not None]
    numeric_bars = [v for v in y_bars if v is not None]

    # The right axis chases the current max return. A tight multiplier pins
    # every new local max near the ceiling, which reads as the bar "shooting
    # up" even for an ordinary number; a flat pad plus a looser multiplier
    # keeps it in a comfortable band instead.
    if is_batsman:
        # The return the session opened at sits at the same height the limit
        # does on an over chart, so a jump or a cut is a visible change of bar
        # height rather than one more bar near the ceiling.
        top = max(numeric_bars) if numeric_bars else 0
        open_return = next((r["bar"] for r in bar_rows if r and r["bar"]), top or 150)
        right_max, right_tick = _return_axis(open_return, top)
        right_centre = open_return
        bar_axis_title = "Return Odds"
    else:
        # The limit the market opened at sits at the vertical centre, so a
        # jump or a cut is visible instead of every bar hugging the roof.
        top = max(numeric_bars) if numeric_bars else 0
        open_limit = next((r["bar"] for r in bar_rows if r and r["bar"]), top or 1000)
        right_max, right_tick = _round_limit_axis(open_limit, top)
        right_centre = ceil_limit(open_limit)
        bar_axis_title = "Bat Barrier / Limit"

    # Which ball of the over the newest reading belongs to - that is the rung it
    # sits on. Taken from the x label rather than the count of points, because a
    # ball can contribute several readings when the line moves mid-ball.
    ball_index = None
    if not is_batsman:
        for label, row in zip(reversed(line_x), reversed(line_rows)):
            if row is None or row.get("line") is None:
                continue
            _, _, suffix = str(label).rpartition(".")
            if suffix.isdigit():
                ball_index = int(suffix)
            break

    left_axis = _left_axis(numeric_lines, open_line, is_batsman, ball_index)

    fig.update_layout(
        title=dict(text=title_text, font=dict(color=COLOR_TITLE, size=18, family="Arial Black")),
        xaxis=dict(
            type="category", categoryorder="array", categoryarray=x_balls,
            title="Over (Ball)", showgrid=True, gridcolor=COLOR_GRID,
        ),
        yaxis=dict(
            title="Session (Run)" if is_batsman else "Session Target",
            showgrid=True, gridcolor=COLOR_GRID, color=COLOR_DOT_DEFAULT,
            **left_axis,
        ),
        yaxis2=dict(
            title=bar_axis_title, range=[0, right_max], rangemode="tozero",
            showgrid=False, color=COLOR_RETURN_TEXT,
            **(_return_ticks(right_max, right_tick, right_centre) if is_batsman
               else _limit_ticks(right_max, right_tick, right_centre)),
        ),
        showlegend=False, template="plotly_dark",
        paper_bgcolor=COLOR_BG, plot_bgcolor=COLOR_BG,
        margin=dict(l=40, r=40, t=80 if is_batsman else 50, b=40),
        transition=dict(duration=0),
        # Plotly treats an axis range as preserved UI state while uirevision is
        # unchanged, so a constant key here means the browser KEEPS whatever
        # range it drew first and silently ignores every range the server sends
        # afterwards. That froze a live chart on the axis of a previous build:
        # the session sat mid-panel instead of on its rung and no restart of the
        # server could shift it, because the stale range lived in the open tab.
        #
        # Folding the ranges into the key means a changed axis invalidates it
        # and gets applied, while an unchanged axis leaves it alone - so the
        # chart still does not flicker on the ticks where nothing moved.
        uirevision=f"{series}_{market_name}_{left_axis.get('range')}_{right_max}",
    )

    return fig, market_name
