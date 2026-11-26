# csv_writer.py
"""
CSV export layer - Diamond's counterpart to Sky-IM/Lotus-IM's csv_writer.py.
Same per-tick-append / per-over-truncate behaviour; one extra stream (mid_over)
and no *_return columns, matching state.py's TickRow.
"""

import csv
import os

from config import CSV_BATSMAN, CSV_BIG_OVER, CSV_MID_OVER, CSV_SINGLE_OVER

BATSMAN_HEADERS = [
    "timestamp", "batting_score", "completed_overs",
    "batsman_1_name", "batsman_1_session", "batsman_1_return",
    "batsman_2_name", "batsman_2_session", "batsman_2_return",
]
SINGLE_HEADERS = [
    "timestamp", "current_score", "completed_overs",
    "over_market_name", "over_session_runs", "over_max",
]
MID_HEADERS = [
    "timestamp", "current_score", "completed_overs",
    "mid_market_name", "mid_session_runs", "mid_max",
]
BIG_HEADERS = [
    "timestamp", "current_score", "completed_overs",
    "big_over_market_name", "big_over_session_runs", "big_over_max",
]

_STREAMS = {
    "batsman": (CSV_BATSMAN, BATSMAN_HEADERS),
    "single_over": (CSV_SINGLE_OVER, SINGLE_HEADERS),
    "mid_over": (CSV_MID_OVER, MID_HEADERS),
    "big_over": (CSV_BIG_OVER, BIG_HEADERS),
}


class CsvExporter:
    def __init__(self, output_dir: str | None = None):
        self._paths = {
            name: (os.path.join(output_dir, os.path.basename(path)) if output_dir else path)
            for name, (path, _) in _STREAMS.items()
        }
        self._handles: dict[str, object] = {}
        self._writers: dict[str, csv.DictWriter] = {}
        for name in _STREAMS:
            self._open(name, truncate=True)

    def _open(self, name: str, truncate: bool) -> None:
        path, headers = self._paths[name], _STREAMS[name][1]
        fresh = truncate or not os.path.exists(path) or os.path.getsize(path) == 0

        handle = open(path, "w" if truncate else "a", newline="", encoding="utf-8")
        writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore")
        if fresh:
            writer.writeheader()
            handle.flush()

        self._handles[name] = handle
        self._writers[name] = writer

    def _close(self, name: str) -> None:
        handle = self._handles.pop(name, None)
        self._writers.pop(name, None)
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def path(self, name: str) -> str:
        return self._paths[name]

    def write_tick(self, row) -> None:
        score = row.score_str

        self._writers["batsman"].writerow({
            "timestamp": row.ts,
            "batting_score": score,
            "completed_overs": row.overs_str,
            "batsman_1_name": row.b1_name,
            "batsman_1_session": row.b1_session,
            "batsman_1_return": row.b1_return,
            "batsman_2_name": row.b2_name,
            "batsman_2_session": row.b2_session,
            "batsman_2_return": row.b2_return,
        })
        self._writers["single_over"].writerow({
            "timestamp": row.ts,
            "current_score": row.runs,
            "completed_overs": row.overs_str,
            "over_market_name": row.single_market,
            "over_session_runs": row.single_session,
            "over_max": row.single_max,
        })
        self._writers["mid_over"].writerow({
            "timestamp": row.ts,
            "current_score": row.runs,
            "completed_overs": row.overs_str,
            "mid_market_name": row.mid_market,
            "mid_session_runs": row.mid_session,
            "mid_max": row.mid_max,
        })
        self._writers["big_over"].writerow({
            "timestamp": row.ts,
            "current_score": row.runs,
            "completed_overs": row.overs_str,
            "big_over_market_name": row.big_market,
            "big_over_session_runs": row.big_session,
            "big_over_max": row.big_max,
        })

        for handle in self._handles.values():
            handle.flush()

    def flush_over_streams(self) -> None:
        for name in ("single_over", "mid_over", "big_over"):
            self._close(name)
            self._open(name, truncate=True)

    def close(self) -> None:
        for name in list(self._handles):
            self._close(name)
