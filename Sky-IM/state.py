# state.py
"""
The single in-memory model of the match.

Feed callbacks only mutate this object - they never touch disk. The ticker
reads a derived snapshot from it at a fixed cadence. That split is what removes
the duplicate rows the old design produced, because both callbacks used to
drive a full write path of their own.

Every mutator here is synchronous and free of await points, so it runs to
completion atomically on the event loop and needs no locking.
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from config import PRIMARY_SCORE_SOURCE, PRIMARY_SCORE_TIMEOUT, SKIP_UNCHANGED_TICKS
from extractors.fancy_markets import SUSPENDED, process_fancy_markets
from extractors.match_odds import extract_match_odds
from extractors.scoreboard import extract_scoreboard
from utils import find_best_name

log = logging.getLogger("skyim.state")

BLANK_SCORE = {
    "batting_team": "N/A", "match_title": "N/A", "score": "N/A", "overs": "N/A",
    "current_runs": None, "current_wickets": None, "completed_overs": None,
    "striker_name": "N/A", "non_striker_name": "N/A", "bowler_name": "N/A",
    "source": None,
}

_BLANK_VALUES = (None, "N/A", SUSPENDED)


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
    single_return: Any
    single_min: Any
    single_max: Any
    mid_market: str
    mid_line: Any
    mid_session: Any
    mid_return: Any
    mid_min: Any
    mid_max: Any
    big_market: str
    big_line: Any
    big_session: Any
    big_return: Any
    big_min: Any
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

    # Which innings this reading belongs to. Over numbers restart at 1 in the
    # second innings, so without this an over-4 chart from each innings is
    # indistinguishable - and the two innings' rows merge into one graph.
    innings: int = 1

    @property
    def score_str(self) -> str:
        return f"{self.runs}/{self.wickets}"

    def identity(self) -> tuple:
        """Everything except the timestamp - used to skip unchanged ticks."""
        return (
            self.runs, self.wickets, self.overs_str,
            self.single_market, self.single_session, self.single_return,
            self.big_market, self.big_session, self.big_return,
            self.b1_name, self.b1_session, self.b1_return,
            self.b2_name, self.b2_session, self.b2_return,
            self.team1_odds, self.team2_odds,
        )


@dataclass
class MatchState:
    market_cache: dict = field(default_factory=dict)
    score: dict = field(default_factory=lambda: dict(BLANK_SCORE))
    match_title: str | None = None
    match_odds: dict = field(default_factory=lambda: {
        "team1_name": "N/A", "team1_odds": None,
        "team2_name": "N/A", "team2_odds": None,
    })

    # Last good reading per session stream, held only within the same ball.
    session_hold: dict = field(default_factory=lambda: {"single_over": None, "mid_over": None, "big_over": None})

    # Last good reading per batsman slot, held per player (never force-cleared:
    # the same-player check is what stops a new batter inheriting old numbers).
    batsman_hold: dict = field(default_factory=lambda: {"b1": None, "b2": None})

    # Chart slots. A batter keeps their slot until they leave the crease, so the
    # chart does not thrash when the strike rotates on odd runs. Ownership is
    # held by marketId (slot_ids); slots carries the display name alongside it.
    slot_ids: list = field(default_factory=lambda: [None, None])
    slots: list = field(default_factory=lambda: [None, None])

    last_over_int: int | None = None
    last_team: str | None = None
    # Starts at 1 and steps up each time the batting side changes.
    innings: int = 1
    last_identity: tuple | None = None
    revision: int = 0

    # When the authoritative score feed was last heard from. The secondary feed
    # only takes over once this goes quiet.
    primary_seen_at: float | None = None


    # ------------------------------------------------------------ ingest ----
    def update_fancy(self, fancy_json: dict) -> None:
        """
        queryFancyBetMarkets is a delta feed: most polls carry only the markets
        that changed. Merging into a cache keyed by marketId keeps unchanged
        markets at their last known value instead of dropping them to N/A.
        """
        markets = fancy_json.get("fancyBetMarkets") if isinstance(fancy_json, dict) else None
        if not isinstance(markets, list):
            return

        for market in markets:
            if isinstance(market, dict) and market.get("marketId") is not None:
                self.market_cache[market["marketId"]] = market

        self.revision += 1

    def update_match_odds(self, match_odds_json: dict) -> None:
        """
        queryFullMarkets also answers for other market types - a response
        that isn't MATCH_ODDS at all (extract_match_odds returns None) says
        nothing about Match Odds and must not touch state. A MATCH_ODDS
        response that's closed/suspended DOES apply, and actively reverts
        the board to N/A rather than holding a stale price from before it
        closed.
        """
        fresh = extract_match_odds(match_odds_json)
        if fresh is not None:
            self.match_odds = fresh

    def update_score(self, score_json: dict) -> str | None:
        """
        Applies a scoreboard reading, arbitrating between the two feeds.

        On a live match get_scorecard and match_timelinedelta disagree by a
        full over and both fire continuously. Letting whichever arrived last
        win made the over jump 17 -> 18 -> 17 several times a second: the
        board redrew constantly, over grids were built from the wrong over,
        and the batsman panels blanked whenever the feed that carries no
        batsman names took its turn.

        get_scorecard wins because it reports `overs` straight from the
        scorecard, while match_timelinedelta derives it from over/ball counters
        and is where the off-by-one comes from. The secondary feed is used only
        to fill gaps, or once the primary has gone quiet.

        Returns the match title the first time it becomes known, else None.
        """
        fresh = extract_scoreboard(score_json)
        source = fresh.get("source")
        now = time.monotonic()

        if fresh["completed_overs"] is not None:
            if self._accepts_overs(source, fresh, now):
                if source == PRIMARY_SCORE_SOURCE:
                    self.primary_seen_at = now
                self._apply_score(fresh)
            else:
                # Stale/secondary reading: take only what the winner lacks.
                self._fill_missing_names(fresh)
        else:
            self._fill_missing_names(fresh)

        self.revision += 1

        title = fresh.get("match_title")
        if self.match_title is None and title not in (None, "N/A"):
            self.match_title = title
            return title
        return None

    def _accepts_overs(self, source: str | None, fresh: dict, now: float) -> bool:
        current = self.score.get("completed_overs")
        if current is None:
            return True

        primary_is_live = (
            self.primary_seen_at is not None
            and (now - self.primary_seen_at) < PRIMARY_SCORE_TIMEOUT
        )
        if source != PRIMARY_SCORE_SOURCE and primary_is_live:
            return False

        # A new innings legitimately resets the over count.
        if fresh.get("batting_team") not in (None, "N/A") and \
                fresh["batting_team"] != self.score.get("batting_team"):
            return True

        # Otherwise overs only ever move forward.
        return fresh["completed_overs"] >= current

    def _apply_score(self, fresh: dict) -> None:
        for key, value in fresh.items():
            if key in ("striker_name", "non_striker_name", "bowler_name") and value in (None, "N/A"):
                continue  # keep the last known name rather than blanking it
            self.score[key] = value

    def _fill_missing_names(self, fresh: dict) -> None:
        for key in ("striker_name", "non_striker_name", "bowler_name"):
            if self.score.get(key) in (None, "N/A") and fresh.get(key) not in (None, "N/A"):
                self.score[key] = fresh[key]

    def fancy_payload(self) -> dict:
        return {"fancyBetMarkets": list(self.market_cache.values())}

    # ------------------------------------------------------- derivation ----
    def _resolve_hold(self, fresh: dict, key: str, market_k: str, session_k: str,
                      return_k: str, current_ball) -> dict:
        """
        Bridges a transient blank/suspended reading with the last good one -
        but ONLY while play is still on the same ball.

        Holding across a ball boundary would repeat the previous ball's number
        as if it were this ball's own value. A new ball with no genuine reading
        yet has to render blank instead.
        """
        is_blank = (
            fresh.get(market_k) in _BLANK_VALUES
            or fresh.get(session_k) in _BLANK_VALUES
            or fresh.get(return_k) in _BLANK_VALUES
        )
        if is_blank:
            held = self.session_hold.get(key)
            if held is not None and held.get("ball") == current_ball:
                return held["data"]
            return fresh

        self.session_hold[key] = {"data": fresh, "ball": current_ball}
        return fresh

    def _resolve_batsman(self, fresh: dict | None, slot_key: str) -> dict | None:
        """
        Forward-fills a batter's session and return INDEPENDENTLY.

        A fresh value in one field is never discarded because the other came
        back blank this poll. Only fills from a held value belonging to the
        SAME player, so a new batter never inherits the previous one's numbers.
        """
        if fresh is None:
            # The slot is empty - the batter is gone. Nothing to hold onto.
            self.batsman_hold[slot_key] = None
            return None

        held = self.batsman_hold.get(slot_key)
        # Keyed on marketId, so a fill can never bleed one batter's numbers
        # into the next. A new batsman starts from his own readings, always.
        same_player = held is not None and held.get("market_id") == fresh.get("market_id")

        session = fresh.get("session")
        if session in _BLANK_VALUES and same_player:
            session = held.get("session")

        returned = fresh.get("return")
        if returned in _BLANK_VALUES and same_player:
            returned = held.get("return")

        resolved = {
            "market_id": fresh.get("market_id"),
            "name": fresh.get("name"),
            "session": session,
            "return": returned,
        }
        self.batsman_hold[slot_key] = resolved
        return resolved

    def _order_for_new_slots(self, entries: list) -> list:
        """
        Orders incoming batters so the striker takes the lower free slot.

        Purely cosmetic - which panel a new batter lands in. Whether they get a
        slot at all is decided by market liveness, never by a name comparison,
        because the two feeds spell the same player with no shared token
        ("LU Igalagamage" on the scorecard is "L Udara" on the book).
        """
        striker = self.score.get("striker_name")
        if striker in (None, "N/A") or len(entries) < 2:
            return entries

        match = find_best_name(striker, entries, key=lambda b: b["name"])
        if match is None:
            return entries
        return [match] + [e for e in entries if e is not match]

    def _assign_slots(self, batsmen: list) -> tuple[list, list]:
        """
        Maps live batsman markets onto the two chart slots.

        A slot is bound to a marketId, never to a name. That makes the rules
        structural rather than heuristic:

          - a batter CANNOT swap slots: his slot releases only when his market
            stops being live
          - a suspended-but-live market keeps its slot, so a momentary blank
            price no longer ejects a batter mid-innings
          - a dismissal is unambiguous - the book stops moving that market
          - the freed slot is taken by whichever new market went live

        `batsmen` has already been filtered to live markets by the extractor.
        Returns (slot_entries, dismissed).
        """
        by_id = {b["market_id"]: b for b in batsmen if b.get("market_id") is not None}

        # 1. Retention - a slot holds its market for as long as it stays live.
        assigned: list = [None, None]
        for i, held_id in enumerate(self.slot_ids):
            if held_id is not None and held_id in by_id:
                assigned[i] = by_id[held_id]

        # 2. Dismissal - the slot's market is no longer live. Captured before
        # the slots are reassigned, with the slot number so the archiver knows
        # which column holds that batter's history.
        dismissed = [
            (i + 1, self.slots[i]) for i in (0, 1)
            if self.slot_ids[i] is not None and assigned[i] is None and self.slots[i]
        ]

        # 3. Fill free slots from whatever is live and unclaimed.
        claimed = {entry["market_id"] for entry in assigned if entry}
        active = self._order_for_new_slots(
            [b for b in by_id.values() if b["market_id"] not in claimed]
        )
        free = [i for i in (0, 1) if assigned[i] is None]
        for entry in active:
            if not free:
                break
            assigned[free.pop(0)] = entry

        self.slot_ids = [entry["market_id"] if entry else None for entry in assigned]
        self.slots = [entry["name"] if entry else None for entry in assigned]
        return assigned, dismissed

    def build_tick(self, ts: str, ts_epoch: float) -> tuple[TickRow, list]:
        """
        Produces the current TickRow plus any lifecycle events that fired:
        ("over_rollover", completed_over_int) and ("dismissal", batsman_name).
        """
        score = self.score
        events: list = []

        single, mid, big, batsmen = process_fancy_markets(
            self.fancy_payload(),
            current_runs=score["current_runs"],
            completed_overs=score["completed_overs"],
        )
        current_ball = score["completed_overs"]
        single = self._resolve_hold(
            single, "single_over", "over_market_name",
            "over_session_runs", "over_return", current_ball,
        )
        mid = self._resolve_hold(
            mid, "mid_over", "mid_market_name",
            "mid_session_runs", "mid_return", current_ball,
        )
        big = self._resolve_hold(
            big, "big_over", "big_over_market_name",
            "big_over_session_runs", "big_over_return", current_ball,
        )

        # An innings change resets the over count and retires both batters, so
        # their charts must be saved before the slots are reassigned.
        feed_innings = score.get("innings")
        curr_completed_ov = score.get("completed_overs")
        team = score.get("batting_team")

        # Genuine innings change only if:
        # 1. Feed explicitly reports a higher innings number, OR
        # 2. Overs genuinely reset back to <= 2.0 after having reached >= 5.0
        is_new_innings = False
        if feed_innings is not None and isinstance(feed_innings, int) and feed_innings > self.innings:
            is_new_innings = True
        elif self.last_over_int is not None and self.last_over_int >= 5 and curr_completed_ov is not None and curr_completed_ov <= 2.0:
            is_new_innings = True

        if is_new_innings:
            events.append(("innings_end", {
                "innings": self.innings,
                "team": self.last_team,
                "batsmen": [(i + 1, n) for i, n in enumerate(self.slots) if n and n != "N/A"],
                "over_int": self.last_over_int,
            }))
            self.innings = feed_innings if (feed_innings and isinstance(feed_innings, int) and feed_innings > self.innings) else (self.innings + 1)
            self.slots = [None, None]
            self.slot_ids = [None, None]
            self.batsman_hold = {"b1": None, "b2": None}
            self.last_over_int = None
            self.session_hold["single_over"] = None
            self.session_hold["mid_over"] = None
            self.session_hold["big_over"] = None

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
                self.session_hold["single_over"] = None
                self.session_hold["mid_over"] = None
                self.session_hold["big_over"] = None
            self.last_over_int = over_int

        slot_entries, dismissed = self._assign_slots(batsmen)
        events.extend(("dismissal", pair) for pair in dismissed)

        # Forward-fill each slot from its own held reading before writing.
        slot_entries = [
            self._resolve_batsman(slot_entries[0], "b1"),
            self._resolve_batsman(slot_entries[1], "b2"),
        ]

        def slot_field(idx: int, key: str, default):
            entry = slot_entries[idx]
            return entry[key] if entry else default

        row = TickRow(
            ts=ts,
            ts_epoch=ts_epoch,
            batting_team=score["batting_team"],
            runs=score["current_runs"] if score["current_runs"] is not None else 0,
            wickets=score["current_wickets"] if score["current_wickets"] is not None else 0,
            overs_str=score["overs"],
            completed_overs=score["completed_overs"],
            over_int=over_int,
            single_market=single["over_market_name"],
            single_line=single["over_total_line"],
            single_session=single["over_session_runs"],
            single_return=single["over_return"],
            single_min=single.get("over_min"),
            single_max=single.get("over_max"),
            mid_market=mid["mid_market_name"],
            mid_line=mid["mid_total_line"],
            mid_session=mid["mid_session_runs"],
            mid_return=mid["mid_return"],
            mid_min=mid.get("mid_min"),
            mid_max=mid.get("mid_max"),
            big_market=big["big_over_market_name"],
            big_line=big["big_over_total_line"],
            big_session=big["big_over_session_runs"],
            big_return=big["big_over_return"],
            big_min=big.get("big_over_min"),
            big_max=big.get("big_over_max"),
            b1_name=slot_field(0, "name", "N/A"),
            b1_session=slot_field(0, "session", "N/A"),
            b1_return=slot_field(0, "return", "N/A"),
            b2_name=slot_field(1, "name", "N/A"),
            b2_session=slot_field(1, "session", "N/A"),
            b2_return=slot_field(1, "return", "N/A"),
            team1_name=self.match_odds["team1_name"],
            team1_odds=self.match_odds["team1_odds"],
            team2_name=self.match_odds["team2_name"],
            team2_odds=self.match_odds["team2_odds"],
            innings=self.innings,
        )
        return row, events

    def is_duplicate(self, row: TickRow) -> bool:
        """True when nothing chart-relevant changed since the last written row."""
        if not SKIP_UNCHANGED_TICKS:
            return False
        return row.identity() == self.last_identity

    def mark_written(self, row: TickRow) -> None:
        self.last_identity = row.identity()


__all__ = ["MatchState", "TickRow"]
