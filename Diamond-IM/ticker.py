# ticker.py
"""
The single writer - Diamond's counterpart to Sky-IM/Lotus-IM's ticker.py.
Same fixed-cadence design (collapses bursts into one write, skips a tick when
nothing chart-relevant changed); adapted for three over-type markets instead
of two, and for a feed that only advances once per browser poll rather than
continuously.
"""

import asyncio
import logging
import time
from datetime import datetime

from config import (
    FEED_STALE_REPEAT_SECONDS,
    FEED_STALE_SECONDS,
    PREVIEW_INTERVAL_SECONDS,
    TICK_INTERVAL,
)

log = logging.getLogger("diamondim.ticker")
preview_log = logging.getLogger("diamondim.preview")

_BAR = "=" * 70


class Ticker:
    def __init__(self, state, store, exporter, archiver):
        self.state = state
        self.store = store
        self.exporter = exporter
        self.archiver = archiver

        self._last_revision = 0
        self.ticks_written = 0
        self.ticks_skipped = 0

        self._last_change_at = time.monotonic()
        self._last_stale_warning = 0.0
        self._feed_stale = False

        self._score_missing = False
        self._last_score_warning = 0.0

        self._last_preview_at = 0.0

    def _handle_events(self, events: list, timestamp: str) -> None:
        for kind, value in events:
            if kind == "over_rollover":
                over_int, innings = value["over_int"], value["innings"]
                log.info("Innings %s over %s complete - archiving and flushing over streams",
                         innings, over_int + 1)
                self.archiver.archive_over(over_int, timestamp,
                                           innings=innings, team=value.get("team"))
                self.exporter.flush_over_streams()
            elif kind == "dismissal":
                slot, name = value
                log.info("Batter '%s' left the crease (slot %d) - archiving", name, slot)
                self.archiver.archive_batsman(name, slot, timestamp,
                                              innings=self.state.innings,
                                              team=self.state.last_team)
            elif kind == "innings_end":
                innings, team = value["innings"], value["team"]
                log.info("Innings %s complete (%s) - archiving not-out batters and the final over",
                         innings, team)
                for slot, name in value["batsmen"]:
                    self.archiver.archive_batsman(name, slot, timestamp,
                                                  innings=innings, team=team)
                if value["over_int"] is not None:
                    self.archiver.archive_over(value["over_int"], timestamp,
                                               innings=innings, team=team)
                self.exporter.flush_over_streams()

    def _check_score_feed(self, row) -> None:
        if row.completed_overs is not None:
            if self._score_missing:
                log.info("Score feed recovered - charts will fill in from here.")
                self._score_missing = False
            return

        if row.single_market in (None, "N/A"):
            return

        now = time.monotonic()
        if self._score_missing and now - self._last_score_warning < FEED_STALE_REPEAT_SECONDS:
            return

        self._score_missing = True
        self._last_score_warning = now
        log.warning(
            "Markets are arriving but the score is not - every row has overs "
            "'N/A', so the charts have no over to plot against and stay blank."
        )

    def _check_feed_alive(self) -> None:
        now = time.monotonic()
        silent_for = now - self._last_change_at

        if silent_for < FEED_STALE_SECONDS:
            if self._feed_stale:
                log.info("Feed recovered after %.0fs of silence.", silent_for)
                self._feed_stale = False
            return

        if now - self._last_stale_warning < FEED_STALE_REPEAT_SECONDS:
            return

        self._feed_stale = True
        self._last_stale_warning = now
        log.warning(
            "No feed update for %.0fs. The match page has probably gone stale - "
            "reload it in the browser window, or check the session is still valid.",
            silent_for,
        )

    async def tick_once(self) -> bool:
        """Returns True when a row was written."""
        revision = self.state.revision
        if revision == self._last_revision:
            self._check_feed_alive()
            return False

        self._last_revision = revision
        self._last_change_at = time.monotonic()
        self._check_feed_alive()

        now = time.time()
        timestamp = datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S")

        row, events = self.state.build_tick(timestamp, now)
        self._check_score_feed(row)
        self._handle_events(events, timestamp)

        if self.state.is_duplicate(row):
            self.ticks_skipped += 1
            return False

        self.store.insert_tick(row)
        self.exporter.write_tick(row)
        self.archiver.append_summary_row({
            "ts": row.ts,
            "innings": row.innings,
            "batting_team": row.batting_team,
            "score": row.score_str,
            "overs": row.overs_str,
            "team1_name": row.team1_name,
            "team1_odds": row.team1_odds,
            "team2_name": row.team2_name,
            "team2_odds": row.team2_odds,
            "single_market": row.single_market,
            "single_line": row.single_line,
            "single_session": row.single_session,
            "single_max": row.single_max,
            "mid_market": row.mid_market,
            "mid_line": row.mid_line,
            "mid_session": row.mid_session,
            "mid_max": row.mid_max,
            "big_market": row.big_market,
            "big_line": row.big_line,
            "big_session": row.big_session,
            "big_max": row.big_max,
            "b1_name": row.b1_name,
            "b1_session": row.b1_session,
            "b1_return": row.b1_return,
            "b2_name": row.b2_name,
            "b2_session": row.b2_session,
            "b2_return": row.b2_return,
        })
        self.state.mark_written(row)
        self.ticks_written += 1

        log.info(
            "%s %s (%s ov) | Single %s | Mid %s | Big %s",
            row.batting_team, row.score_str, row.overs_str,
            row.single_session, row.mid_session, row.big_session,
        )
        return True

    def archive_current_over(self, reason: str) -> None:
        over_int = self.state.last_over_int
        if over_int is None:
            return
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log.info("Archiving over %s in progress (%s)", over_int + 1, reason)
        self.archiver.archive_over(over_int, timestamp,
                                   innings=self.state.innings,
                                   team=self.state.last_team)

    def archive_open_batsmen(self, reason: str) -> None:
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for slot, name in enumerate(self.state.slots, start=1):
            if name and name != "N/A":
                log.info("Archiving not-out batter '%s' (%s)", name, reason)
                self.archiver.archive_batsman(name, slot, timestamp,
                                              innings=self.state.innings,
                                              team=self.state.last_team)

    def _log_preview(self) -> None:
        """
        A full snapshot of what's currently understood - scoreboard, match
        odds, and every fancy market - on its own fixed timer. Separate from
        the normal ticker log line, which only fires on a genuine change and
        so goes silent for as long as nothing does; this fires every
        PREVIEW_INTERVAL_SECONDS regardless, so "is the pipeline actually
        seeing anything" never has to be inferred from silence.
        """
        score = self.state.score
        single = getattr(self.state, "_latest_single", {}) or {}
        mid = getattr(self.state, "_latest_mid", {}) or {}
        big = getattr(self.state, "_latest_big", {}) or {}
        batsmen = getattr(self.state, "_latest_batsmen", []) or []

        lines = [
            _BAR,
            f"\U0001f50d [Diamond PREVIEW] Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            _BAR,
            "",
            "\U0001f4cc 1. SCOREBOARD (Segment 1):",
            f"   Batting Team : {score.get('batting_team', 'N/A')}",
            f"   Score        : {score.get('score', 'N/A')}",
            f"   Overs        : {score.get('overs', 'N/A')}",
            "",
            "\U0001f4cc 2. MATCH ODDS (Segment 2):",
        ]
        team1_name, team1_odds = score.get("team1_name"), score.get("team1_odds")
        team2_name, team2_odds = score.get("team2_name"), score.get("team2_odds")
        if team1_name not in (None, "N/A") or team2_name not in (None, "N/A"):
            if team1_name not in (None, "N/A"):
                lines.append(f"   {team1_name:<20} : {team1_odds if team1_odds is not None else 'N/A'}")
            if team2_name not in (None, "N/A"):
                lines.append(f"   {team2_name:<20} : {team2_odds if team2_odds is not None else 'N/A'}")
        else:
            lines.append("   (not available yet)")

        lines.append("")
        lines.append("\U0001f4cc 3. FANCY / SESSION MARKETS (Segment 3):")
        # A tight, single-line "label : value" pairing - see Sky-IM/ticker.py's
        # matching comment. The Advanced logs panel uses a small dedicated
        # codeFontSize (Hub's config.toml) so a line this width still fits
        # one narrow card column without wrapping.
        market_lines = []
        for market, name_key, sess_key, max_key in (
            (single, "over_market_name", "over_session_runs", "over_max"),
            (mid, "mid_market_name", "mid_session_runs", "mid_max"),
            (big, "big_over_market_name", "big_over_session_runs", "big_over_max"),
        ):
            name = market.get(name_key)
            if name and name != "N/A":
                limit = market.get(max_key)
                limit_str = f"{limit:g}" if isinstance(limit, (int, float)) else "N/A"
                market_lines.append(f"   {name:<20} : {market.get(sess_key, 'N/A')} / {limit_str} (max limit)")
        for b in batsmen:
            name = b.get("name")
            if name:
                market_lines.append(f"   {name + ' Runs':<20} : {b.get('session', 'N/A')} / {b.get('return', 'N/A')}")

        lines.extend(market_lines or ["   (none yet)"])
        lines.append(_BAR)

        preview_log.info("\n".join(lines))

    async def run(self) -> None:
        log.info("Ticker running at %.1f Hz", 1.0 / TICK_INTERVAL)
        try:
            while True:
                started = time.monotonic()
                try:
                    await self.tick_once()
                except Exception:
                    log.exception("Tick failed")

                if started - self._last_preview_at >= PREVIEW_INTERVAL_SECONDS:
                    self._last_preview_at = started
                    try:
                        self._log_preview()
                    except Exception:
                        log.exception("Preview log failed")

                elapsed = time.monotonic() - started
                await asyncio.sleep(max(0.0, TICK_INTERVAL - elapsed))
        except asyncio.CancelledError:
            log.info(
                "Ticker stopped - %d rows written, %d unchanged ticks skipped",
                self.ticks_written, self.ticks_skipped,
            )
            raise
