# ticker.py
"""
The single writer.

Feed callbacks only bump a revision counter on MatchState. This loop is the one
place that derives a row and persists it, at a fixed cadence, which is what
guarantees:

  - one row per tick, never two (both callbacks used to drive their own write)
  - a bounded, predictable write rate no matter how hard the feed bursts
  - nothing blocking ever runs between an update and the next one
"""

import asyncio
import json
import logging
import time
from datetime import datetime

from config import (
    DEBUG_DUMP_FANCY,
    DEBUG_DUMP_MIN_INTERVAL,
    DEBUG_DUMP_PATH,
    FEED_STALE_REPEAT_SECONDS,
    FEED_STALE_SECONDS,
    PREVIEW_INTERVAL_SECONDS,
    TICK_INTERVAL,
)
from extractors.fancy_markets import process_fancy_markets

log = logging.getLogger("skyim.ticker")
preview_log = logging.getLogger("skyim.preview")

_BAR = "=" * 70


class Ticker:
    def __init__(self, state, store, exporter, archiver):
        self.state = state
        self.store = store
        self.exporter = exporter
        self.archiver = archiver

        # Matches MatchState's starting revision, so an idle pipeline with no
        # feed data yet writes nothing at all rather than a row of N/A.
        self._last_revision = 0
        self._last_debug_dump = 0.0
        self.ticks_written = 0
        self.ticks_skipped = 0

        # Feed watchdog state.
        self._last_change_at = time.monotonic()
        self._last_stale_warning = 0.0
        self._feed_stale = False

        # Markets arriving without a scoreboard - the charts cannot plot.
        self._score_missing = False
        self._last_score_warning = 0.0

        self._last_preview_at = 0.0

    async def _maybe_dump_debug(self) -> None:
        if not DEBUG_DUMP_FANCY:
            return
        now = time.monotonic()
        if now - self._last_debug_dump < DEBUG_DUMP_MIN_INTERVAL:
            return
        self._last_debug_dump = now

        payload = self.state.fancy_payload()

        def _write() -> None:
            with open(DEBUG_DUMP_PATH, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2)

        try:
            await asyncio.to_thread(_write)
        except OSError as error:
            log.warning("Debug dump failed: %s", error)

    def _handle_events(self, events: list, timestamp: str) -> None:
        for kind, value in events:
            if kind == "over_rollover":
                # `over_int` is the completed-over count; the over just bowled
                # is the next one up, which is what the archive is named for.
                over_int, innings = value["over_int"], value["innings"]
                log.info("Innings %s over %s complete - archiving and flushing over streams",
                         innings, over_int + 1)
                # Rows for the finished over are already in SQLite, so the
                # archive is captured before the CSV streams are truncated.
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
                # The innings that just finished, not the one starting: the
                # state counter has already moved on by the time this runs.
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
        """
        Warns when markets are arriving but the scoreboard is not.

        Every chart is drawn against the over the ball belongs to, so without a
        score there is no x-axis and nothing can be plotted - however healthy
        the market feed looks. Said plainly here because the board otherwise
        just sits empty with no indication of which half is missing.
        """
        if row.completed_overs is not None:
            if self._score_missing:
                log.info("Score feed recovered - charts will fill in from here.")
                self._score_missing = False
            return

        if row.single_market in (None, "N/A"):
            return          # nothing at all yet: too early to call it a fault

        now = time.monotonic()
        if self._score_missing and now - self._last_score_warning < FEED_STALE_REPEAT_SECONDS:
            return

        self._score_missing = True
        self._last_score_warning = now
        log.warning(
            "Markets are arriving but the SCOREBOARD is not - every row has "
            "overs 'N/A', so the charts have no over to plot against and stay "
            "blank. If the browser is running headless, that is the known "
            "cause: set HEADLESS_WHEN_LOGGED_IN = False in config.py."
        )

    def _check_feed_alive(self) -> None:
        """
        Warns when the feeds go quiet.

        A stale page keeps the process running with nothing arriving, which is
        indistinguishable from a quiet passage of play unless we say so.
        """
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
            "single_return": row.single_return,
            "single_max": row.single_max,
            "mid_market": row.mid_market,
            "mid_line": row.mid_line,
            "mid_session": row.mid_session,
            "mid_return": row.mid_return,
            "mid_max": row.mid_max,
            "big_market": row.big_market,
            "big_line": row.big_line,
            "big_session": row.big_session,
            "big_return": row.big_return,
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
            "%s %s (%s ov) | Single %s @ %s | Big %s @ %s",
            row.batting_team, row.score_str, row.overs_str,
            row.single_session, row.single_return,
            row.big_session, row.big_return,
        )
        return True

    def archive_current_over(self, reason: str) -> None:
        """
        Archives the over in progress.

        An over's chart is saved when the NEXT over starts, so the last over of
        an innings only got one because the innings change fired the same
        rollover. Nothing fires at the end of the match, which left the closing
        over of the second innings with no chart at all - 39 saved for a 20 over
        match instead of 40. The archiver's once-only guard makes this harmless
        when the rollover already ran.
        """
        over_int = self.state.last_over_int
        if over_int is None:
            return
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        log.info("Archiving over %s in progress (%s)", over_int + 1, reason)
        self.archiver.archive_over(over_int, timestamp,
                                   innings=self.state.innings,
                                   team=self.state.last_team)

    def archive_open_batsmen(self, reason: str) -> None:
        """
        Archives whoever is still at the crease.

        A batter's chart is saved when they are dismissed; without this, the two
        not-out batters at the end of an innings (or at shutdown) never got one.
        """
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for slot, name in enumerate(self.state.slots, start=1):
            if name and name != "N/A":
                log.info("Archiving not-out batter '%s' (%s)", name, reason)
                self.archiver.archive_batsman(name, slot, timestamp,
                                              innings=self.state.innings,
                                              team=self.state.last_team)

    def _log_preview(self) -> None:
        """
        A full snapshot of what's currently understood - scoreboard, and
        every fancy market currently cached - on its own fixed timer,
        independent of the normal ticker log line (which only fires on a
        genuine change and so goes silent for as long as nothing does).

        Recomputes single/big fresh from the raw market cache rather than
        reusing the last WRITTEN row, so this reflects the exact same input
        build_tick() would see on the very next tick - not a stale one.
        """
        score = self.state.score
        single, mid, big, batsmen = process_fancy_markets(
            self.state.fancy_payload(),
            current_runs=score.get("current_runs"),
            completed_overs=score.get("completed_overs"),
        )

        lines = [
            _BAR,
            f"\U0001f50d [Sky PREVIEW] Timestamp: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            _BAR,
            "",
            "\U0001f4cc 1. SCOREBOARD (Segment 1):",
            f"   Batting Team : {score.get('batting_team', 'N/A')}",
            f"   Score        : {score.get('score', 'N/A')}",
            f"   Overs        : {score.get('overs', 'N/A')}",
            "",
            "\U0001f4cc 2. MATCH ODDS (Segment 2):",
        ]
        odds = self.state.match_odds
        if odds["team1_name"] != "N/A" or odds["team2_name"] != "N/A":
            if odds["team1_name"] != "N/A":
                lines.append(f"   {odds['team1_name']:<20} : {odds['team1_odds']}")
            if odds["team2_name"] != "N/A":
                lines.append(f"   {odds['team2_name']:<20} : {odds['team2_odds']}")
        else:
            lines.append("   (not available yet)")

        lines.append("")
        lines.append("\U0001f4cc 3. FANCY / SESSION MARKETS (Segment 3):")
        # A tight, single-line "label : value" pairing - the Advanced logs
        # panel uses a small dedicated codeFontSize (see Hub's config.toml)
        # specifically so a line this width still fits one narrow card
        # column without wrapping.
        market_lines = []
        for market, name_key, sess_key, ret_key, max_key in (
            (single, "over_market_name", "over_session_runs", "over_return", "over_max"),
            (mid, "mid_market_name", "mid_session_runs", "mid_return", "mid_max"),
            (big, "big_over_market_name", "big_over_session_runs", "big_over_return", "big_over_max"),
        ):
            name = market.get(name_key)
            if name and name != "N/A":
                limit = market.get(max_key)
                limit_str = f"{limit:g}" if isinstance(limit, (int, float)) else "N/A"
                market_lines.append(
                    f"   {name:<20} : {market.get(sess_key, 'N/A')} @ {market.get(ret_key, 'N/A')} "
                    f"/ {limit_str} (max limit)"
                )
        for b in batsmen:
            name = b.get("name")
            if name:
                market_lines.append(
                    f"   {name + ' Runs':<20} : {b.get('session', 'N/A')} @ {b.get('return', 'N/A')}"
                )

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
                    await self._maybe_dump_debug()
                except Exception:
                    # One bad tick must never take the loop down.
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
