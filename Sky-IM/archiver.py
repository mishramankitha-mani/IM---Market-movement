# archiver.py
"""
Writes PNG + CSV snapshots at over boundaries and on dismissals.

Rendering a Plotly figure to PNG through kaleido blocks for roughly a second.
The old code did that inline in the event loop, twice per over, so ingestion
stalled at exactly the moment the data mattered most. Here the rows are
captured synchronously (a fast indexed read) and the slow render is handed to a
single background worker, so the pipeline never waits on it.

The worker is single-threaded on purpose: kaleido is not worth parallelising,
and serial execution keeps archive writes in match order.
"""

import asyncio
import csv
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from chart_builder import build_chart
from store import fetch_batsman_rows, fetch_over_rows
from utils import sanitize_filename, write_chart_image

log = logging.getLogger("skyim.archiver")

# "market" already carries the row's identity within a series (the over's
# display name, e.g. "5 Over", or the batsman's name) - the one thing it
# can't distinguish on its own is the second innings reusing the same over
# numbers/names, so "innings" is the only column added on top of what a
# single archived event already wrote. min_stake/max_stake are fetched by
# fetch_over_rows() already (the chart's own min/max caption reads them) -
# missing from here originally, which silently dropped them from every
# archived over's CSV row even though the graph right next to it had the
# real value the whole time. batsman rows don't carry these two keys at
# all, so DictWriter just leaves them blank there - correct, batsman
# sessions have no stake-limit concept.
_CSV_FIELDS = ["innings", "overs_str", "market", "line", "ret", "min_stake", "max_stake"]

_SUMMARY_FIELDS = [
    "ts", "innings", "batting_team", "score", "overs",
    "team1_name", "team1_odds", "team2_name", "team2_odds",
    "single_market", "single_line", "single_session", "single_return", "single_max",
    "mid_market", "mid_line", "mid_session", "mid_return", "mid_max",
    "big_market", "big_line", "big_session", "big_return", "big_max",
    "b1_name", "b1_session", "b1_return",
    "b2_name", "b2_session", "b2_return",
]


def _append_rows_csv(path: str, rows: list, fieldnames: list = _CSV_FIELDS) -> None:
    """
    Appends to the one CSV a whole market keeps for the match, rather than
    writing a fresh file per archived over/batsman - creating the header only
    the first time. The single-worker executor this always runs on is what
    keeps concurrent archive events from interleaving mid-write.
    """
    file_exists = os.path.exists(path) and os.path.getsize(path) > 0
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        if not file_exists:
            writer.writeheader()
        writer.writerows(rows)


def _match_prefix(innings: int, over_label: int, team: str | None) -> str:
    """
    The identity of one archived over: innings, over number and batting side.

    Innings and over together are what make the name unique - over 4 happens in
    both innings and the old `Over_4_<time>` name said nothing about which. The
    team is carried as well because that is how a person actually recognises an
    innings when scanning the folder.
    """
    side = f"_{sanitize_filename(team)}" if team and team != "N/A" else ""
    return f"Inn{innings}{side}_Over_{over_label:02d}"


def _render(rows: list, series: str, target_dir: str, base_name: str, innings: int) -> str:
    """Runs on the worker thread."""
    for row in rows:
        row["innings"] = innings
    csv_name = os.path.basename(target_dir.rstrip(os.sep)) + ".csv"
    _append_rows_csv(os.path.join(target_dir, csv_name), rows)
    fig, _ = build_chart(rows, series)
    png_path = os.path.join(target_dir, "graphs", f"{base_name}.png")
    write_chart_image(fig, png_path)
    return png_path


class Archiver:
    def __init__(self, conn, match_dirs: dict):
        self._conn = conn
        self._dirs = match_dirs
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="skyim-archiver")
        self._pending: set[asyncio.Future] = set()
        # An over and a batter are each archived once. A live match produced 229
        # PNGs of the same over because the score feeds disagreed and re-fired
        # the rollover repeatedly; the guard makes that harmless either way.
        #
        # Keyed on (innings, over) rather than the over alone. Over numbers
        # restart in the second innings, so an over-only key made every second-
        # innings over look like one already saved and skipped the lot - a 20
        # over match archived 20 charts instead of 40.
        self._archived_overs: set[tuple[int, int]] = set()
        self._archived_batsmen: set[tuple[int, str]] = set()

    def set_dirs(self, match_dirs: dict) -> None:
        """Called when the archive folder is relabelled with the match title."""
        self._dirs = match_dirs

    def append_summary_row(self, row: dict) -> None:
        """
        Full_Match_Summary.csv - one row per tick, Segment 1+2+3 combined,
        sitting outside every market folder. Unlike the per-market archives
        this runs on every tick rather than only at over/dismissal
        boundaries, and unlike PNG rendering a CSV append is fast enough to
        do inline on the event loop rather than the background executor.
        """
        path = os.path.join(self._dirs["match_root"], "Full_Match_Summary.csv")
        _append_rows_csv(path, [row], _SUMMARY_FIELDS)

    def _submit(self, rows: list, series: str, dir_key: str, base_name: str, innings: int) -> None:
        if not rows:
            log.debug("Nothing to archive for %s", base_name)
            return

        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(
            self._executor, _render, rows, series, self._dirs[dir_key], base_name, innings
        )
        self._pending.add(future)

        def _done(fut: asyncio.Future) -> None:
            self._pending.discard(fut)
            error = fut.exception()
            if error is not None:
                log.error("Archive failed for %s: %s", base_name, error)
            else:
                log.info("Archived %s", os.path.basename(fut.result()))

        future.add_done_callback(_done)

    def archive_over(self, over_int: int, timestamp: str,
                     innings: int = 1, team: str | None = None) -> None:
        """
        Snapshots both over series once, when an over completes.

        Scoped to one innings end to end: the guard, the rows and the filename
        all carry it, so the second innings archives its own 20 overs instead of
        colliding with the first innings' over numbers.
        """
        key = (innings, over_int)
        if key in self._archived_overs:
            log.debug("Innings %s over %s already archived - skipping", innings, over_int)
            return
        self._archived_overs.add(key)

        stamp = sanitize_filename(timestamp.replace(":", "-"))
        # The chart covers the over that was just bowled: at 22.x the 23rd over
        # is in progress, so the completed-over count N means over N+1 is the
        # one whose six balls were recorded under over_int == N.
        label = over_int + 1
        prefix = _match_prefix(innings, label, team)
        for series, dir_key in (
            ("single_over", "single_over"),
            ("mid_over", "mid_over"),
            ("big_over", "big_over"),
        ):
            rows = fetch_over_rows(self._conn, over_int, series, innings=innings)
            self._submit(rows, series, dir_key, f"{prefix}_{stamp}", innings)

    def archive_batsman(self, name: str, slot: int, timestamp: str,
                        innings: int = 1, team: str | None = None) -> None:
        """
        Snapshots a batter's full innings when they leave the crease.

        Rows are matched by name across both slots, so an innings that spanned
        a slot change is archived whole rather than as the fragment that
        happened to sit in one column.
        """
        if not name or name == "N/A":
            return
        key = (innings, name)
        if key in self._archived_batsmen:
            log.debug("Batter '%s' already archived this innings - skipping", name)
            return
        self._archived_batsmen.add(key)

        stamp = sanitize_filename(timestamp.replace(":", "-"))
        rows = fetch_batsman_rows(self._conn, name, innings=innings)
        side = f"_{sanitize_filename(team)}" if team and team != "N/A" else ""
        base_name = f"Inn{innings}{side}_Batsman_{sanitize_filename(name)}_{stamp}"
        self._submit(rows, f"batsman_{slot}", "batsman", base_name, innings)

    async def drain(self, timeout: float = 120.0) -> None:
        """
        Lets in-flight renders finish before the process exits.

        A real match produces one archive per over, so the queue is normally
        empty. A fast replay can outrun the renderer, hence the generous
        timeout and the explicit warning if anything is still outstanding.
        """
        if self._pending:
            log.info("Waiting for %d archive job(s) to finish...", len(self._pending))
            done, not_done = await asyncio.wait(set(self._pending), timeout=timeout)
            if not_done:
                log.warning("%d archive job(s) did not finish within %.0fs and were dropped.",
                            len(not_done), timeout)
        self._executor.shutdown(wait=False)
