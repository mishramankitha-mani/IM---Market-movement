# archiver.py
"""
Writes PNG + CSV snapshots at over boundaries and on dismissals - Diamond's
counterpart to Sky-IM/Lotus-IM's archiver.py. Same single-worker-thread
design (kaleido PNG rendering blocks for ~1s and must never stall ingestion);
the only difference is a third over-type series (mid_over) archived alongside
single_over/big_over.
"""

import asyncio
import csv
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from chart_builder import build_chart
from store import fetch_batsman_rows, fetch_over_rows
from utils import sanitize_filename, write_chart_image

log = logging.getLogger("diamondim.archiver")

# "market" already carries the row's identity within a series (the over's
# display name, or the batsman's name) - the one thing it can't distinguish
# on its own is the second innings reusing the same over numbers/names, so
# "innings" is the only column added on top of what a single archived event
# already wrote. min_stake/max_stake are fetched by fetch_over_rows()
# already (min_stake is always NULL for Diamond - the feed has no min-bet
# figure - but max_stake is real) - missing from here originally, which
# silently dropped max_stake from every archived over's CSV row even
# though the graph right next to it had the real value the whole time.
# batsman rows don't carry these two keys at all, so DictWriter just
# leaves them blank there - correct, batsman sessions have no stake-limit
# concept.
_CSV_FIELDS = ["innings", "overs_str", "market", "line", "ret", "min_stake", "max_stake"]

_SUMMARY_FIELDS = [
    "ts", "innings", "batting_team", "score", "overs",
    "team1_name", "team1_odds", "team2_name", "team2_odds",
    "single_market", "single_line", "single_session", "single_max",
    "mid_market", "mid_line", "mid_session", "mid_max",
    "big_market", "big_line", "big_session", "big_max",
    "b1_name", "b1_session", "b1_return",
    "b2_name", "b2_session", "b2_return",
]

_OVER_SERIES = (
    ("single_over", "single_over"),
    ("mid_over", "mid_over"),
    ("big_over", "big_over"),
)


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
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="diamondim-archiver")
        self._pending: set[asyncio.Future] = set()
        self._archived_overs: set[tuple[int, int]] = set()
        self._archived_batsmen: set[tuple[int, str]] = set()

    def set_dirs(self, match_dirs: dict) -> None:
        self._dirs = match_dirs

    def append_summary_row(self, row: dict) -> None:
        """
        Full_Match_Summary.csv - one row per tick, Segment 1+2+3 combined,
        sitting outside every market folder. Runs on every tick rather than
        only at over/dismissal boundaries, and unlike PNG rendering a CSV
        append is fast enough to do inline on the event loop.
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
        key = (innings, over_int)
        if key in self._archived_overs:
            log.debug("Innings %s over %s already archived - skipping", innings, over_int)
            return
        self._archived_overs.add(key)

        stamp = sanitize_filename(timestamp.replace(":", "-"))
        label = over_int + 1
        prefix = _match_prefix(innings, label, team)
        for series, dir_key in _OVER_SERIES:
            rows = fetch_over_rows(self._conn, over_int, series, innings=innings)
            self._submit(rows, series, dir_key, f"{prefix}_{stamp}", innings)

    def archive_batsman(self, name: str, slot: int, timestamp: str,
                        innings: int = 1, team: str | None = None) -> None:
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
        if self._pending:
            log.info("Waiting for %d archive job(s) to finish...", len(self._pending))
            done, not_done = await asyncio.wait(set(self._pending), timeout=timeout)
            if not_done:
                log.warning("%d archive job(s) did not finish within %.0fs and were dropped.",
                            len(not_done), timeout)
        self._executor.shutdown(wait=False)
