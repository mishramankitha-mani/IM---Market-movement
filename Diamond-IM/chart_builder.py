# chart_builder.py
"""
Chart rendering - Diamond's counterpart to Sky-IM/Lotus-IM's chart_builder.py.

Same reading rules as Sky's version (fixed six-ball grid per over-type chart,
one bar per ball, every mid-ball line move drawn as its own dot, red dot means
the session moved against you). The one structural difference: Diamond's
page-text feed never exposes a return/odds price for an over-type market
(single/mid/big) - only a line and a stake limit (see
extractors/fancy_markets.py) - so a point here only requires a LINE, not a
line AND a return. Bars simply never get the return-threshold highlight
colour when a return isn't available; batsman charts are unaffected, since
extract_batsmen does capture a return-like second number for them.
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

COLOR_THRESHOLD = "#FFB000"
COLOR_RETURN_TEXT = "#00FF66"
COLOR_BAR_TEXT = "#FFF59D"
BAR_TEXT_SIZE = 13


def _left_axis(values, open_line, is_batsman, ball_index=None):
    if not values:
        return dict(range=[0, 40], rangemode="tozero")

    low, high = min(values), max(values)

    if is_batsman or ball_index is None:
        span = max(2 * OVER_AXIS_HALF_RANGE, math.ceil(high - low) + 2)
        ceiling = math.ceil(high + 1)
        floor = ceiling - span
    else:
        height = SESSION_BALL_HEIGHTS[min(ball_index, len(SESSION_BALL_HEIGHTS) - 1)]
        latest = values[-1]

        span = max(
            2 * OVER_AXIS_HALF_RANGE,
            (high + 1 - latest) / (1 - height),
            (latest - low + 1) / height,
        )
        floor = latest - height * span
        ceiling = floor + span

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
    if value < 1_000:
        return 1.0
    if value < 10_000:
        return 500.0
    if value < 100_000:
        return 1_000.0
    return 10_000.0


def ceil_limit(value: float) -> float:
    if value <= 0:
        return 0.0
    step = _granularity(value)
    return math.ceil(value / step) * step


def format_limit(value: float) -> str:
    if value is None:
        return ""
    value = float(value)
    if value >= 100_000:
        return _trim(value / 100_000) + "L"
    if value >= 1_000:
        return _trim(value / 1_000) + "K"
    return f"{value:.0f}"


def _trim(number: float) -> str:
    return f"{number:.2f}".rstrip("0").rstrip(".")


def _return_axis(open_return: float, top: float = 0.0) -> tuple[float, float]:
    if open_return <= 0:
        return 150.0, 50.0

    step = 10.0
    ceiling = math.ceil((open_return / LIMIT_OPEN_HEIGHT) / step) * step

    if top >= ceiling:
        ceiling = math.ceil((top * 1.15) / step) * step

    tick = math.ceil((ceiling / 5) / step) * step
    return ceiling, max(tick, step)


def _round_limit_axis(open_limit: float, top: float = 0.0) -> tuple[float, float]:
    if open_limit <= 0:
        return 1000.0, 250.0

    opened = ceil_limit(open_limit)
    step = _granularity(opened)
    ceiling = math.ceil((opened / LIMIT_OPEN_HEIGHT) / step) * step

    if top >= ceiling:
        ceiling = ceil_limit(top) + _granularity(top)

    return ceiling, opened / 2


def _return_ticks(ceiling: float, step: float, opened: float | None = None) -> dict:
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
    values = [0.0, ceiling]
    if centre is not None and 0 < centre < ceiling:
        values.append(centre)
    values = sorted(set(values))
    labels = [format_limit(v) if v else "0" for v in values]
    return {"tickmode": "array", "tickvals": values, "ticktext": labels}


def _dot_labels(line_x, y_lines) -> list:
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

    Batsman charts need a session line at minimum (a missing return must not
    hide it). Over-type charts (single/mid/big) need only a LINE - Diamond
    never supplies a return/odds price for these, unlike Sky/Lotus, so
    requiring one here would mean these charts never plot a single point.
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
            if line is None:
                continue
            line = max(0.0, line)

        bar = ret if is_batsman else limit

        points.append({"ball": ball, "line": line, "return": ret, "bar": bar})

    return points


def _over_series(points, base_over):
    x_balls = [f"{base_over}.{b}" for b in range(6)]

    latest_by_ball = {}
    for point in points:
        latest_by_ball[point["ball"]] = point
    bar_rows = [latest_by_ball.get(label) for label in x_balls]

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
        x_balls, bar_rows, line_x, line_rows, line_keys, moved_up = _over_series(points, base)

    y_bars = [r["bar"] if r else None for r in bar_rows]
    y_lines = [r["line"] if r else None for r in line_rows]

    bar_name = "Return Odds" if is_batsman else "Limit"
    bar_label = lambda v: f"{int(v)}" if (v is not None and v > 0) else ""  # noqa: E731
    mem = color_memory.setdefault(f"{series}_{market_name}", {"dots": {}, "bars": {}})
    last_bar = max((i for i, r in enumerate(bar_rows) if r is not None), default=None)
    last_line = max((i for i, r in enumerate(line_rows) if r is not None), default=None)

    for i, row in enumerate(bar_rows):
        if row is None or row["bar"] is None:
            continue
        ball = x_balls[i]
        if ball not in mem["bars"] or i == last_bar:
            # A missing return (every Diamond over-type bar) never flags -
            # there is nothing to compare against the threshold with.
            flagged = row["return"] is not None and row["return"] > return_threshold
            mem["bars"][ball] = COLOR_BAR_HIGH if flagged else COLOR_BAR_NORMAL

    prev_line = None
    for i, row in enumerate(line_rows):
        if row is None:
            continue
        key = line_keys[i]
        if key not in mem["dots"] or i == last_line:
            if not is_batsman and key in moved_up:
                mem["dots"][key] = COLOR_DOT_ALERT
            elif is_batsman and prev_line is not None and row["line"] is not None \
                    and row["line"] < prev_line:
                mem["dots"][key] = COLOR_DOT_ALERT
            else:
                mem["dots"][key] = COLOR_DOT_DEFAULT
        if row["line"] is not None:
            prev_line = row["line"]

    bar_colors = [mem["bars"].get(ball, COLOR_BAR_NORMAL) for ball in x_balls]
    dot_colors = [mem["dots"].get(key, COLOR_DOT_DEFAULT) for key in line_keys]

    fig = make_subplots(specs=[[{"secondary_y": True}]])

    # Over-type bars never carry a return (see module docstring), so the
    # hover/customdata "Return" line Sky's version always shows is dropped
    # here rather than showing "None" on every single bar.
    hover_extra = "<br>Return %{customdata[0]}" if is_batsman else ""
    fig.add_trace(
        go.Bar(
            x=x_balls, y=y_bars, name=bar_name,
            marker_color=bar_colors, opacity=0.7, width=0.5,
            text=[bar_label(v) for v in y_bars],
            textposition="outside" if is_batsman else "inside",
            insidetextanchor="middle",
            textfont=dict(color=COLOR_RETURN_TEXT, size=12),
            insidetextfont=dict(color=COLOR_BAR_TEXT, size=BAR_TEXT_SIZE,
                                family="Arial Black"),
            constraintext="none",
            customdata=[[r["return"] if r else None] for r in bar_rows],
            hovertemplate=(f"Ball %{{x}}<br>{bar_name} %{{y}}"
                           f"{hover_extra}<extra></extra>"),
            zorder=0,
        ),
        secondary_y=True,
    )
    fig.add_trace(
        go.Scatter(
            x=line_x, y=y_lines, mode="lines", name="Session Line",
            line=dict(color=COLOR_DOT_DEFAULT, width=3),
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
        # Diamond only ever has a stake LIMIT, never a min - the "Min/Max"
        # caption Sky shows becomes just "Limit" here.
        last = next((r for r in reversed(rows) if r.get("max_stake") is not None), None)
        if last is not None:
            hi = last.get("max_stake")
            fig.add_annotation(
                text=f"Limit  {format_limit(ceil_limit(hi))}",
                xref="paper", yref="paper", x=1.0, y=1.06,
                xanchor="right", showarrow=False,
                font=dict(color="#7A8AA8", size=11),
            )

    if is_batsman and open_line is not None:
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

    if is_batsman:
        top = max(numeric_bars) if numeric_bars else 0
        open_return = next((r["bar"] for r in bar_rows if r and r["bar"]), top or 150)
        right_max, right_tick = _return_axis(open_return, top)
        right_centre = open_return
        bar_axis_title = "Return Odds"
    else:
        top = max(numeric_bars) if numeric_bars else 0
        open_limit = next((r["bar"] for r in bar_rows if r and r["bar"]), top or 1000)
        right_max, right_tick = _round_limit_axis(open_limit, top)
        right_centre = ceil_limit(open_limit)
        bar_axis_title = "Bat Barrier / Limit"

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
        uirevision=f"{series}_{market_name}_{left_axis.get('range')}_{right_max}",
    )

    return fig, market_name
