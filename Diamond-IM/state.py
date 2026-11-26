# state.py
"""
The single in-memory model of the match - Diamond's counterpart to
Sky-IM/Lotus-IM's state.py.

The shape is the same idea (one mutable MatchState, one TickRow snapshot per
tick, the ticker reads a derived row at a fixed cadence) but the ingestion
side is simpler than Sky/Lotus: there is only ONE feed here (the rendered
page, polled every few seconds by browser_engine.py), not two disagreeing
JSON feeds to arbitrate between. `update_text()` is the single ingestion
point Sky's `update_fancy`/`update_score` collapse into.

Also structurally different: Diamond has THREE over-type markets (single,
mid, big - see extractors/fancy_markets.py) instead of two, and batsmen are
identified by NAME rather than a stable marketId, because the page-text feed
has no id to key on.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from config import SKIP_UNCHANGED_TICKS
from extractors.fancy_markets import process_fancy_markets
from extractors.scoreboard import extract_scoreboard
from parsing.team_score import extract_live_batting_team

log = logging.getLogger("diamondim.state")

BLANK_SCORE = {
    "batting_team": "N/A", "match_title": "N/A", "score": "N/A", "overs": "N/A",
    "current_runs": None, "current_wickets": None, "completed_overs": None,
}

_BLANK_VALUES = (None, "N/A", "NA")


@dataclass
class TickRow:
    """One fully resolved observation - the unit written to SQLite and CSV."""
    ts: str
    ts_epoch: float
    batting_team: str
    runs: int
    wickets: int
    overs_str: str
    completed_overs: float | None
    over_int: int | None
    single_market: str
    single_line: Any
    single_session: Any
    single_max: Any
    mid_market: str
    mid_line: Any
    mid_session: Any
    mid_max: Any
    big_market: str
    big_line: Any
    big_session: Any
    big_max: Any
    b1_name: str
    b1_session: Any
    b1_return: Any
    b2_name: str
    b2_session: Any
    b2_return: Any
    team1_name: str
    team1_odds: Any
    team2_name: str
    team2_odds: Any

    innings: int = 1

    @property
    def score_str(self) -> str:
        return f"{self.runs}/{self.wickets}"

    def identity(self) -> tuple:
        """Everything except the timestamp - used to skip unchanged ticks."""
        return (
            self.runs, self.wickets, self.overs_str,
            self.single_market, self.single_session,
            self.mid_market, self.mid_session,
            self.big_market, self.big_session,
            self.b1_name, self.b1_session, self.b1_return,
            self.b2_name, self.b2_session, self.b2_return,
            self.team1_odds, self.team2_odds,
        )


@dataclass
class MatchState:
    score: dict = field(default_factory=lambda: dict(BLANK_SCORE))
    match_title: str | None = None

    # Last good reading per session market, held only within the same ball -
    # mirrors Sky's _resolve_hold: a genuinely new ball with no reading yet
    # must render blank, not repeat the previous ball's number.
    session_hold: dict = field(default_factory=lambda: {"single": None, "mid": None, "big": None})

    # Batsman chart slots, keyed by position (0/1). Diamond has no stable
    # per-player id, so the NAME itself is the identity a slot binds to.
    slots: list = field(default_factory=lambda: [None, None])

    # Full last-assigned entry (name + session + return) per slot, held
    # across a poll where regex extraction found nobody - see _assign_slots.
    _last_entries: list = field(default_factory=lambda: [None, None])

    # Forward-fill for the raw team/score/over reading, matching Main2.py's
    # own PREV_* fallback: a poll where the regex found nothing repeats the
    # last good reading rather than blanking the board for one tick.
    _last_bat_team: str | None = None
    _last_bat_score: str | None = None
    _last_bat_over: str | None = None

    last_over_int: int | None = None
    last_team: str | None = None
    innings: int = 1
    last_identity: tuple | None = None
    revision: int = 0

    # ------------------------------------------------------------ ingest ----
    def update_text(self, page_text: str) -> str | None:
        """
        Applies one page-text poll. Returns the match title the first time it
        becomes known, else None.
        """
        bat_team, bat_score, bat_over = (
            extract_live_batting_team(page_text) if page_text else ("NA", "NA", "NA")
        )

        if bat_team == "NA":
            bat_team = self._last_bat_team or "NA"
            bat_score = self._last_bat_score or "NA"
            bat_over = self._last_bat_over or "NA"
        else:
            self._last_bat_team = bat_team
            self._last_bat_score = bat_score
            self._last_bat_over = bat_over

        fresh = extract_scoreboard(page_text, bat_team, bat_score, bat_over)
        self.score.update(fresh)

        single, mid, big, batsmen = process_fancy_markets(
            page_text, bat_team, bat_over, fresh.get("current_runs"),
        )
        self._latest_single = single
        self._latest_mid = mid
        self._latest_big = big
        self._latest_batsmen = batsmen

        self.revision += 1

        title = fresh.get("match_title")
        if self.match_title is None and title not in (None, "N/A"):
            self.match_title = title
            return title
        return None

    # ------------------------------------------------------- derivation ----
    def _resolve_hold(self, fresh: dict, key: str, market_k: str, session_k: str,
                      current_ball) -> dict:
        is_blank = fresh.get(market_k) in _BLANK_VALUES or fresh.get(session_k) in _BLANK_VALUES
        if is_blank:
            held = self.session_hold.get(key)
            if held is not None and held.get("ball") == current_ball:
                return held["data"]
            return fresh

        self.session_hold[key] = {"data": fresh, "ball": current_ball}
        return fresh

    def _assign_slots(self, batsmen: list) -> tuple[list, list]:
        """
        Maps up to two currently-extracted batsmen onto the two chart slots
        by NAME - the single text feed has no stable id to key on instead.

        Adapted from legacy_source/chart_csv_writer.py's swap/duplicate rules:
        the regex extraction can return the same two batters in either order
        from one poll to the next (nothing on the page marks who's on
        strike), and can occasionally collapse both slots onto one name for a
        single poll. Both are corrected against the PREVIOUS tick's slots
        rather than accepted at face value.

        Returns (slot_entries, dismissed) - dismissed is [(slot_number, name), ...]
        for whichever slot's name disappeared this tick.
        """
        prev1, prev2 = self.slots[0], self.slots[1]
        entries = [dict(b) for b in batsmen[:2] if b.get("name")]

        if not entries:
            # A poll that extracted nobody is a flaky regex miss, not both
            # batsmen leaving the crease - real dismissals still show the
            # OTHER batsman still present. Treating this as "both gone" used
            # to wipe self.slots below, so the next successful poll had no
            # prev1/prev2 to match names against and fell back to raw
            # extraction order - which is what surfaced as a slot swap.
            # Hold the slots as they are; this tick just has nothing to show.
            #
            # The comment above always said "hold" but the returned value
            # used to be [None, None] regardless - self.slots (the NAME)
            # really was held for the next poll's matching, but the ROW
            # WRITTEN THIS TICK still got "N/A", which is what actually
            # surfaced as the panel flickering name -> N/A -> name every
            # time the regex missed a single poll (Diamond's extraction is
            # flaky enough that this fired constantly, not just once). Now
            # returns the last full entry (name + session + return) instead,
            # so a single missed poll no longer blanks the visible panel or
            # fires a false dismissal.
            return list(self._last_entries), []

        # Duplicate recovery: both extracted entries came back as the same name.
        if len(entries) == 2 and entries[0]["name"] == entries[1]["name"]:
            name = entries[0]["name"]
            if name == prev1 and prev2:
                entries = [entries[0], {"name": prev2, "session": None, "return": None}]
            elif name == prev2 and prev1:
                entries = [{"name": prev1, "session": None, "return": None}, entries[0]]
            else:
                entries = [entries[0]]

        # Swap correction: same two names, opposite order from last tick.
        if (len(entries) == 2 and prev1 and prev2
                and entries[0]["name"] == prev2 and entries[1]["name"] == prev1):
            entries = [entries[1], entries[0]]

        assigned: list = [None, None]
        claimed = set()
        for i, prev_name in enumerate((prev1, prev2)):
            if not prev_name:
                continue
            match = next((e for e in entries if e["name"] == prev_name and id(e) not in claimed), None)
            if match is not None:
                assigned[i] = match
                claimed.add(id(match))

        free_entries = [e for e in entries if id(e) not in claimed]
        for i in (0, 1):
            if assigned[i] is None and free_entries:
                assigned[i] = free_entries.pop(0)

        dismissed = [
            (i + 1, prev_name) for i, prev_name in enumerate((prev1, prev2))
            if prev_name and assigned[i] is None
        ]

        self.slots = [a["name"] if a else None for a in assigned]
        # A slot that's None here means a genuine dismissal (entries WAS
        # non-empty this poll, just not for this slot's name) - only the
        # early "regex found nobody at all" return above should ever hold
        # stale data, never this path.
        self._last_entries = list(assigned)
        return assigned, dismissed

    def build_tick(self, ts: str, ts_epoch: float) -> tuple[TickRow, list]:
        """
        Produces the current TickRow plus any lifecycle events that fired:
        ("over_rollover", {...}), ("innings_end", {...}), ("dismissal", (slot, name)).
        """
        score = self.score
        events: list = []

        current_ball = score["completed_overs"]
        single = self._resolve_hold(
            getattr(self, "_latest_single", {}), "single",
            "over_market_name", "over_session_runs", current_ball,
        )
        mid = self._resolve_hold(
            getattr(self, "_latest_mid", {}), "mid",
            "mid_market_name", "mid_session_runs", current_ball,
        )
        big = self._resolve_hold(
            getattr(self, "_latest_big", {}), "big",
            "big_over_market_name", "big_over_session_runs", current_ball,
        )
        batsmen = getattr(self, "_latest_batsmen", [])

        team = score.get("batting_team")
        if (self.last_team not in (None, "N/A") and team not in (None, "N/A")
                and team != self.last_team):
            events.append(("innings_end", {
                "innings": self.innings,
                "team": self.last_team,
                "batsmen": [(i + 1, n) for i, n in enumerate(self.slots) if n and n != "N/A"],
                "over_int": self.last_over_int,
            }))
            self.innings += 1
            self.slots = [None, None]
            self.last_over_int = None
            self.session_hold = {"single": None, "mid": None, "big": None}
        if team not in (None, "N/A"):
            self.last_team = team

        over_int = int(score["completed_overs"]) if score["completed_overs"] is not None else None
        if over_int is not None:
            if self.last_over_int is not None and over_int != self.last_over_int:
                events.append(("over_rollover", {
                    "innings": self.innings,
                    "over_int": self.last_over_int,
                    "team": self.last_team,
                }))
                self.session_hold = {"single": None, "mid": None, "big": None}
            self.last_over_int = over_int

        slot_entries, dismissed = self._assign_slots(batsmen)
        events.extend(("dismissal", pair) for pair in dismissed)

        def slot_field(idx: int, key: str, default):
            entry = slot_entries[idx]
            return entry.get(key, default) if entry else default

        row = TickRow(
            ts=ts,
            ts_epoch=ts_epoch,
            batting_team=score["batting_team"],
            runs=score["current_runs"] if score["current_runs"] is not None else 0,
            wickets=score["current_wickets"] if score["current_wickets"] is not None else 0,
            overs_str=score["overs"],
            completed_overs=score["completed_overs"],
            over_int=over_int,
            single_market=single.get("over_market_name", "N/A"),
            single_line=single.get("over_total_line", "N/A"),
            single_session=single.get("over_session_runs", "N/A"),
            single_max=single.get("over_max"),
            mid_market=mid.get("mid_market_name", "N/A"),
            mid_line=mid.get("mid_total_line", "N/A"),
            mid_session=mid.get("mid_session_runs", "N/A"),
            mid_max=mid.get("mid_max"),
            big_market=big.get("big_over_market_name", "N/A"),
            big_line=big.get("big_over_total_line", "N/A"),
            big_session=big.get("big_over_session_runs", "N/A"),
            big_max=big.get("big_over_max"),
            b1_name=slot_field(0, "name", "N/A"),
            b1_session=slot_field(0, "session", "N/A"),
            b1_return=slot_field(0, "return", "N/A"),
            b2_name=slot_field(1, "name", "N/A"),
            b2_session=slot_field(1, "session", "N/A"),
            b2_return=slot_field(1, "return", "N/A"),
            team1_name=score.get("team1_name", "N/A"),
            team1_odds=score.get("team1_odds"),
            team2_name=score.get("team2_name", "N/A"),
            team2_odds=score.get("team2_odds"),
            innings=self.innings,
        )
        return row, events

    def is_duplicate(self, row: TickRow) -> bool:
        if not SKIP_UNCHANGED_TICKS:
            return False
        return row.identity() == self.last_identity

    def mark_written(self, row: TickRow) -> None:
        self.last_identity = row.identity()


__all__ = ["MatchState", "TickRow"]
