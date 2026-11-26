# store.py
"""
SQLite in WAL mode is the live bus between the scraper and the dashboard -
same design as Sky-IM/Lotus-IM. Schema differs from Sky's in two ways: a
third market (mid_*) alongside single/big, and no *_return columns for any of
the three - Diamond's page-text feed never exposes an odds price for an over
market (see extractors/fancy_markets.py), only a line and a stake limit.
"""

import os
import sqlite3

from config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT    NOT NULL,
    ts_epoch        REAL    NOT NULL,
    batting_team    TEXT,
    runs            INTEGER,
    wickets         INTEGER,
    overs_str       TEXT,
    completed_overs REAL,
    over_int        INTEGER,
    single_market   TEXT,
    single_line     REAL,
    single_session  REAL,
    single_max      REAL,
    mid_market      TEXT,
    mid_line        REAL,
    mid_session     REAL,
    mid_max         REAL,
    big_market      TEXT,
    big_line        REAL,
    big_session     REAL,
    big_max         REAL,
    b1_name         TEXT,
    b1_session      REAL,
    b1_return       REAL,
    b2_name         TEXT,
    b2_session      REAL,
    b2_return       REAL,
    team1_name      TEXT,
    team1_odds      REAL,
    team2_name      TEXT,
    team2_odds      REAL,
    innings         INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_ticks_over ON ticks(innings, over_int, id);
CREATE INDEX IF NOT EXISTS idx_ticks_b1   ON ticks(b1_name, id);
CREATE INDEX IF NOT EXISTS idx_ticks_b2   ON ticks(b2_name, id);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

_INSERT = """
INSERT INTO ticks (
    ts, ts_epoch, batting_team, runs, wickets, overs_str, completed_overs, over_int,
    single_market, single_line, single_session, single_max,
    mid_market, mid_line, mid_session, mid_max,
    big_market, big_line, big_session, big_max,
    b1_name, b1_session, b1_return,
    b2_name, b2_session, b2_return,
    team1_name, team1_odds, team2_name, team2_odds, innings
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""


def to_number(val):
    """Coerces a feed value to float, mapping 'NA'/'N/A' to NULL."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val).strip())
    except (ValueError, TypeError):
        return None


def _tune(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=3000")


class LiveStore:
    """Writer side. Owned by the scraper process."""

    def __init__(self, path: str = DB_PATH):
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        _tune(self.conn)
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """
        Adds columns introduced after a database was first created.

        CREATE TABLE IF NOT EXISTS leaves an older file untouched, so without
        this an upgraded build would fail every insert against a database it
        had created itself a run earlier.
        """
        existing = {r["name"] for r in self.conn.execute("PRAGMA table_info(ticks)")}
        for column, decl in (
            ("team1_name", "TEXT"), ("team1_odds", "REAL"),
            ("team2_name", "TEXT"), ("team2_odds", "REAL"),
        ):
            if column not in existing:
                self.conn.execute(f"ALTER TABLE ticks ADD COLUMN {column} {decl}")

    def reset(self) -> None:
        """Clears the previous match so a new run starts from an empty board."""
        self.conn.execute("DELETE FROM ticks")
        self.conn.execute("DELETE FROM meta")
        self.conn.execute("DELETE FROM sqlite_sequence WHERE name='ticks'")
        self.conn.execute("VACUUM")

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def insert_tick(self, row) -> None:
        self.conn.execute(_INSERT, (
            row.ts, row.ts_epoch, row.batting_team, row.runs, row.wickets,
            row.overs_str, row.completed_overs, row.over_int,
            row.single_market, to_number(row.single_line),
            to_number(row.single_session), to_number(row.single_max),
            row.mid_market, to_number(row.mid_line),
            to_number(row.mid_session), to_number(row.mid_max),
            row.big_market, to_number(row.big_line),
            to_number(row.big_session), to_number(row.big_max),
            row.b1_name, to_number(row.b1_session), to_number(row.b1_return),
            row.b2_name, to_number(row.b2_session), to_number(row.b2_return),
            row.team1_name, to_number(row.team1_odds),
            row.team2_name, to_number(row.team2_odds),
            getattr(row, "innings", 1),
        ))

    def close(self) -> None:
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        self.conn.close()

    def latest_progress(self) -> dict | None:
        """
        innings/batting_team/over_int off the last row, so a restart mid-match
        can resume the archiver's idea of "which innings, which over" instead
        of starting a fresh MatchState at innings=1 - which is what silently
        relabelled the second innings' overs as the first innings' all over
        again, and orphaned whatever over was in progress when the restart
        happened (it never got the chance to roll over and archive).

        Returns None if the table is empty (nothing to resume from).
        """
        row = self.conn.execute(
            "SELECT innings, batting_team, over_int FROM ticks ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None


# --------------------------------------------------------------- readers ----
# Used by the dashboard. Read-only so a dashboard bug can never corrupt the run.

def open_reader(path: str = DB_PATH) -> sqlite3.Connection | None:
    if not os.path.exists(path):
        return None
    uri = f"file:{path.replace('?', '%3f').replace('#', '%23')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def run_id(conn) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key='run_id'").fetchone()
    return row["value"] if row else ""


def run_status(conn) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key='status'").fetchone()
    return row["value"] if row else ""


def get_meta(conn, key: str) -> str | None:
    """Reads back a value written by set_meta() - e.g. 'match_title'."""
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def feed_health(conn) -> dict:
    row = conn.execute(
        "SELECT COUNT(*) AS total,"
        " SUM(CASE WHEN overs_str <> 'N/A' AND completed_overs IS NOT NULL"
        "          THEN 1 ELSE 0 END) AS usable,"
        " SUM(CASE WHEN single_market <> 'N/A' THEN 1 ELSE 0 END) AS with_markets"
        " FROM ticks"
    ).fetchone()
    return {
        "total": row["total"] or 0,
        "usable": row["usable"] or 0,
        "with_markets": row["with_markets"] or 0,
    }


def latest_id(conn) -> int:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM ticks").fetchone()
    return row["n"] if row else 0


def current_context(conn) -> dict:
    innings = "innings" if "innings" in _columns(conn) else "1 AS innings"
    row = conn.execute(
        f"SELECT over_int, b1_name, b2_name, batting_team, runs, wickets, overs_str, {innings} "
        "FROM ticks ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else {}


def _columns(conn) -> set:
    return {r["name"] for r in conn.execute("PRAGMA table_info(ticks)")}


_SERIES_PREFIX = {"single_over": "single", "mid_over": "mid", "big_over": "big"}


def fetch_over_rows(conn, over_int: int, series: str, innings: int | None = None) -> list[dict]:
    """
    Every recorded reading for the requested over, in arrival order.

    `series` is one of "single_over" / "mid_over" / "big_over". Over numbers
    restart in the second innings, so `over_int` alone would match the same
    over in BOTH - `innings` scopes it to just one, same as Sky/Lotus.
    """
    prefix = _SERIES_PREFIX.get(series, "single")

    have = _columns(conn)
    if f"{prefix}_max" in have:
        limits = f"NULL AS min_stake, {prefix}_max AS max_stake"
    else:
        limits = "NULL AS min_stake, NULL AS max_stake"

    params: list = [over_int]
    scope = ""
    if innings is not None and "innings" in have:
        scope = "AND innings = ? "
        params.append(innings)

    sql = f"""
        SELECT overs_str,
               {prefix}_market  AS market,
               {prefix}_session AS line,
               NULL AS ret,
               {limits}
        FROM ticks
        WHERE over_int = ? {scope}AND overs_str <> 'N/A' AND completed_overs IS NOT NULL
        ORDER BY id
    """
    return [dict(r) for r in conn.execute(sql, tuple(params))]


def fetch_batsman_rows(conn, name: str, innings: int | None = None) -> list[dict]:
    params = [name, name, name, name, name]
    scope = ""
    if innings is not None and "innings" in _columns(conn):
        scope = "AND innings = ? "
        params.append(innings)

    sql = f"""
        SELECT overs_str,
               ? AS market,
               CASE WHEN b1_name = ? THEN b1_session ELSE b2_session END AS line,
               CASE WHEN b1_name = ? THEN b1_return  ELSE b2_return  END AS ret
        FROM ticks
        WHERE (b1_name = ? OR b2_name = ?) {scope}
          AND overs_str <> 'N/A' AND completed_overs IS NOT NULL
        ORDER BY id
    """
    return [dict(r) for r in conn.execute(sql, tuple(params))]


def current_innings(conn) -> int:
    if "innings" not in _columns(conn):
        return 1
    row = conn.execute(
        "SELECT innings FROM ticks WHERE innings IS NOT NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return int(row[0]) if row else 1


def latest_batsman_names(conn) -> list[str | None]:
    """
    The batter in slot 1, then slot 2 - read independently per column
    (b1_name, b2_name), never pooled together by "whoever's name was seen
    most recently in either column". Pooling let a name flip from one
    chart panel to the other whenever the OTHER slot happened to go a few
    ticks longer without a fresh reading (which the b1/b2 extraction does
    routinely), even though the underlying b1_name/b2_name columns
    themselves never actually swapped.
    """
    names: list[str | None] = []
    for col in ("b1_name", "b2_name"):
        row = conn.execute(
            f"SELECT {col} AS name FROM ticks WHERE {col} <> 'N/A' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        names.append(row["name"] if row else None)
    return names


def fetch_all_rows(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM ticks ORDER BY id")]
