# store.py
"""
SQLite live bus for the dashboard, running ALONGSIDE the existing CSV files
(which keep being written exactly as before, unchanged, for archival/Excel).

Why this exists: dashboard.py used to re-parse three growing CSVs on every
3s refresh, and pandas could read a row mid-write. SQLite in WAL mode gives
the dashboard a read-only connection that never blocks on the writer and
never sees a torn row, plus indexed lookups instead of a full-file filter
every refresh.

Columns are named to match the existing CSV columns exactly (over_market_name,
batsman_1_name, etc.) and values are stored as TEXT, sentinels ("N/A",
"SUSPENDED") included verbatim - so a row read back out of SQLite and turned
into a DataFrame needs no translation before it reaches chart_builder.py.
That keeps the chart-building code (and its float()/max() handling of those
sentinels) completely unchanged.
"""

import os
import sqlite3

DB_PATH = "live_match.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp             TEXT NOT NULL,
    batting_team          TEXT,
    current_score         TEXT,
    completed_overs       TEXT,
    over_int              INTEGER,
    over_market_name      TEXT,
    over_session_runs     TEXT,
    over_return           TEXT,
    over_min_bet          TEXT,
    over_max_bet          TEXT,
    over_max_market       TEXT,
    mid_market_name       TEXT,
    mid_session_runs      TEXT,
    mid_return            TEXT,
    mid_min_bet           TEXT,
    mid_max_bet           TEXT,
    big_over_market_name  TEXT,
    big_over_session_runs TEXT,
    big_over_return       TEXT,
    big_over_min_bet      TEXT,
    big_over_max_bet      TEXT,
    big_over_max_market   TEXT,
    batsman_1_name        TEXT,
    batsman_1_session     TEXT,
    batsman_1_return      TEXT,
    batsman_2_name        TEXT,
    batsman_2_session     TEXT,
    batsman_2_return      TEXT,
    innings               INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_ticks_single_market ON ticks(over_market_name, id);
CREATE INDEX IF NOT EXISTS idx_ticks_big_market    ON ticks(big_over_market_name, id);
CREATE INDEX IF NOT EXISTS idx_ticks_b1             ON ticks(batsman_1_name, id);
CREATE INDEX IF NOT EXISTS idx_ticks_b2             ON ticks(batsman_2_name, id);
"""

_INSERT = """
INSERT INTO ticks (
    timestamp, batting_team, current_score, completed_overs, over_int,
    over_market_name, over_session_runs, over_return, over_min_bet, over_max_bet, over_max_market,
    mid_market_name, mid_session_runs, mid_return, mid_min_bet, mid_max_bet,
    big_over_market_name, big_over_session_runs, big_over_return, big_over_min_bet, big_over_max_bet, big_over_max_market,
    batsman_1_name, batsman_1_session, batsman_1_return,
    batsman_2_name, batsman_2_session, batsman_2_return, innings
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
"""

# Columns added after the original schema shipped - no ALTER-based migration
# existed before this, so a pre-existing live_match.db needs these bolted on
# at startup. ALTER TABLE ADD COLUMN is a no-op error (swallowed) on a fresh
# DB where CREATE TABLE above already included them. Rows written before
# innings existed all belong to the first one, which is what the default
# backfills them to.
_ADDED_COLUMNS = [
    ("over_min_bet", "TEXT"), ("over_max_bet", "TEXT"), ("over_max_market", "TEXT"),
    ("big_over_min_bet", "TEXT"), ("big_over_max_bet", "TEXT"), ("big_over_max_market", "TEXT"),
    ("innings", "INTEGER DEFAULT 1"),
    ("mid_market_name", "TEXT"), ("mid_session_runs", "TEXT"),
    ("mid_return", "TEXT"), ("mid_min_bet", "TEXT"), ("mid_max_bet", "TEXT"),
]


def _tune(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=3000")


class LiveStore:
    """Writer side. Owned by main.py's scrape loop."""

    def __init__(self, path: str = DB_PATH):
        self.path = path
        self.conn = sqlite3.connect(path, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        _tune(self.conn)
        self.conn.executescript(SCHEMA)
        for col, decl in _ADDED_COLUMNS:
            try:
                self.conn.execute(f"ALTER TABLE ticks ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError:
                pass  # already exists (fresh DB, or already migrated)
        # mid_market_name only exists on a pre-existing database once the
        # ALTER TABLE loop above has run - an index on it can't live in the
        # static SCHEMA string (CREATE TABLE IF NOT EXISTS is a no-op there,
        # so the column-less old table would hit the index statement before
        # ever getting the column added, exactly the crash this fixes).
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ticks_mid_market "
            "ON ticks(mid_market_name, over_int, id)"
        )

    def reset(self) -> None:
        """Clears the previous match - called only when switching to a NEW
        match folder, the same moment the CSV streams get reset."""
        self.conn.execute("DELETE FROM ticks")
        self.conn.execute("DELETE FROM sqlite_sequence WHERE name='ticks'")
        self.conn.execute("VACUUM")

    def insert_tick(self, timestamp, batting_team, current_score, completed_overs, over_int,
                     over_market_name, over_session_runs, over_return, over_min_bet, over_max_bet, over_max_market,
                     mid_market_name, mid_session_runs, mid_return, mid_min_bet, mid_max_bet,
                     big_over_market_name, big_over_session_runs, big_over_return, big_over_min_bet, big_over_max_bet, big_over_max_market,
                     batsman_1_name, batsman_1_session, batsman_1_return,
                     batsman_2_name, batsman_2_session, batsman_2_return, innings: int = 1) -> None:
        self.conn.execute(_INSERT, (
            timestamp, batting_team, current_score, completed_overs, over_int,
            over_market_name, over_session_runs, over_return, over_min_bet, over_max_bet, over_max_market,
            mid_market_name, mid_session_runs, mid_return, mid_min_bet, mid_max_bet,
            big_over_market_name, big_over_session_runs, big_over_return, big_over_min_bet, big_over_max_bet, big_over_max_market,
            batsman_1_name, batsman_1_session, batsman_1_return,
            batsman_2_name, batsman_2_session, batsman_2_return, innings,
        ))

    def close(self) -> None:
        try:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass
        self.conn.close()


# --------------------------------------------------------------- readers ----
# Used by dashboard.py. Read-only so a dashboard bug can never corrupt the run.

def open_reader(path: str = DB_PATH):
    if not os.path.exists(path):
        return None
    uri = f"file:{path.replace('?', '%3f').replace('#', '%23')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def latest_id(conn) -> int:
    """Monotonic write counter - lets @st.cache_data skip re-querying when idle."""
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS n FROM ticks").fetchone()
    return row["n"] if row else 0


def current_context(conn) -> dict:
    """Latest row's scoreboard fields, for the scoreboard strip."""
    row = conn.execute(
        "SELECT batting_team, current_score, completed_overs "
        "FROM ticks ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return dict(row) if row else {}


def _latest_value(conn, column: str):
    row = conn.execute(f"SELECT {column} AS v FROM ticks ORDER BY id DESC LIMIT 1").fetchone()
    return row["v"] if row else None


def current_innings(conn) -> int:
    row = conn.execute(
        "SELECT innings FROM ticks WHERE innings IS NOT NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 1


def fetch_single_over_rows(conn, innings: int | None = None) -> list[dict]:
    """
    All rows for the current single-over market (same 'latest market name'
    slicing dashboard.py always did, now via an indexed lookup).

    Over numbers - and this feed's own market-name text - restart each
    innings, so "6 Over" alone doesn't say which innings it belongs to.
    Without `innings` scoping this, the 2nd innings' "6 Over" silently
    picked up the 1st innings' rows for the same name too.
    """
    market = _latest_value(conn, "over_market_name")
    if not market:
        return []
    scope = ""
    params: list = [market]
    if innings is not None:
        scope = "AND innings = ? "
        params.append(innings)
    sql = f"""
        SELECT timestamp, current_score, completed_overs,
               over_market_name, over_session_runs, over_return,
               over_min_bet, over_max_bet, over_max_market
        FROM ticks WHERE over_market_name = ? {scope}ORDER BY id
    """
    return [dict(r) for r in conn.execute(sql, tuple(params))]


def fetch_mid_over_rows(conn, innings: int | None = None) -> list[dict]:
    """
    Every reading for the CURRENT mid-over target, narrowed to just the 3
    balls (.0/.1/.2) of the over it actually belongs to.

    mid_market_name alone is not enough: the SAME target string ("13.3")
    stays active for 6 consecutive balls (the tail of the PREVIOUS over
    plus the lead-in of its own - see extractors/fancy_markets.py's
    targeting rule), so it's also scoped to over_int == the target's own
    over number, which together give exactly the 3-ball window the chart
    wants and drop the previous over's spillover balls.
    """
    market = _latest_value(conn, "mid_market_name")
    if not market or market == "N/A":
        return []
    try:
        target_over = int(str(market).split(".")[0])
    except (ValueError, IndexError):
        return []

    scope = ""
    params: list = [market, target_over]
    if innings is not None:
        scope = "AND innings = ? "
        params.append(innings)
    sql = f"""
        SELECT timestamp, current_score, completed_overs,
               mid_market_name, mid_session_runs, mid_return,
               mid_min_bet, mid_max_bet
        FROM ticks WHERE mid_market_name = ? AND over_int = ? {scope}ORDER BY id
    """
    return [dict(r) for r in conn.execute(sql, tuple(params))]


def fetch_big_over_rows(conn, innings: int | None = None) -> list[dict]:
    market = _latest_value(conn, "big_over_market_name")
    if not market:
        return []
    scope = ""
    params: list = [market]
    if innings is not None:
        scope = "AND innings = ? "
        params.append(innings)
    sql = f"""
        SELECT timestamp, current_score, completed_overs,
               big_over_market_name, big_over_session_runs, big_over_return,
               big_over_min_bet, big_over_max_bet, big_over_max_market,
               over_market_name
        FROM ticks WHERE big_over_market_name = ? {scope}ORDER BY id
    """
    return [dict(r) for r in conn.execute(sql, tuple(params))]


def fetch_batsman_rows(conn, slot: int, innings: int | None = None) -> list[dict]:
    """
    A batter's session history for chart slot 1 or 2.
    """
    name_col = f"batsman_{slot}_name"
    name = _latest_value(conn, name_col)
    if not name or name == "N/A":
        return []
    clean = name.strip()
    prefix = f"{clean}%"
    scope = ""
    params: list = [clean, prefix]
    if innings is not None:
        scope = "AND innings = ? "
        params.append(innings)
    sql = f"""
        SELECT timestamp, completed_overs,
               batsman_1_name, batsman_1_session, batsman_1_return,
               batsman_2_name, batsman_2_session, batsman_2_return
        FROM ticks WHERE ({name_col} = ? OR {name_col} LIKE ?) {scope}ORDER BY id
    """
    return [dict(r) for r in conn.execute(sql, tuple(params))]
