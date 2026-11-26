# replay.py
"""
Drives the full pipeline without a browser or a live match.

    python replay.py                 # simulate an innings, then open the dashboard
    python replay.py --overs 20      # longer innings
    python replay.py --speed 20      # 20x faster than the tick cadence

It builds a synthetic-but-realistic feed (over lines drifting, markets going
suspended, batters getting out) and pushes it through the same MatchState,
Ticker, LiveStore, CsvExporter and Archiver the scraper uses. Use it to check
the dashboard, the archiving path and the CSV output end to end before pointing
the real thing at a match.
"""

import argparse
import asyncio
import logging
import random
import sys

from archiver import Archiver
from config import LOCK_PATH, configure_logging
from csv_writer import CsvExporter
from single_instance import AlreadyRunning, SingleInstance
from state import MatchState
from store import LiveStore
from ticker import Ticker
from utils import setup_match_dirs

log = logging.getLogger("skyim.replay")

BATTING_ORDER = [
    "Shan Masood", "Imam ul Haq", "Babar Azam", "M Rizwan",
    "S Agha", "Aamer Jamal", "Shaheen Afridi", "Naseem Shah",
]
FANCY_NAMES = {
    "Shan Masood": "S Masood", "Imam ul Haq": "Imam", "Babar Azam": "Babar",
    "M Rizwan": "M Rizwan", "S Agha": "S Agha", "Aamer Jamal": "Aamer Jamal",
    "Shaheen Afridi": "Shaheen", "Naseem Shah": "Naseem",
}
BIG_OVERS = (6, 10, 15, 20)


def over_market(over_num, line, odds):
    return {
        "marketId": 900_000 + over_num,
        "marketName": f"{over_num} Over PAK",
        "marketType": 1,
        "status": 18 if odds else 2,
        "runsYes": line,
        "oddsYes": odds,
    }


def batsman_market(display_name, line, odds, market_id):
    return {
        "marketId": market_id,
        "marketName": f"{display_name} Runs",
        "marketType": 2,
        "status": 18 if odds else 2,
        "runsYes": line,
        "oddsYes": odds,
    }


def noise_markets():
    """The junk and novelty rows the real feed always carries."""
    return [
        {"marketId": 990001, "marketName": "<drjy", "marketType": 2,
         "status": 1, "runsYes": 0, "oddsYes": None},
        {"marketId": 990002, "marketName": "n.", "marketType": 3,
         "status": 1, "runsYes": 0, "oddsYes": None},
        {"marketId": 990003, "marketName": "Total Match Extra Adv", "marketType": 2,
         "status": 18, "runsYes": 70, "oddsYes": 100.0},
        {"marketId": 990004, "marketName": "Top Scoring Batsman Runs Adv", "marketType": 2,
         "status": 18, "runsYes": 136, "oddsYes": 100.0},
        {"marketId": 990005, "marketName": "2nd Wkt PAK", "marketType": 2,
         "status": 6, "runsYes": 58, "oddsYes": 90.0},
        {"marketId": 990006, "marketName": "7th  Over Runs Only PAK", "marketType": 3,
         "status": 18, "runsYes": 4, "oddsYes": 85.0},
    ]


def scorecard(runs, wickets, overs_str, striker, non_striker):
    return {"doc": [{"event": "get_scorecard", "data": {"score": {
        "matchTitle": "Replay XI v Test XI",
        "currentInningsNumber": 1,
        "innings": [{
            "inningsNumber": 1, "teamName": "Replay XI",
            "runs": runs, "wickets": wickets, "overs": float(overs_str),
            "batsmen": [
                {"batsmanName": striker, "active": True, "onStrike": True},
                {"batsmanName": non_striker, "active": True, "onStrike": False},
            ],
            "bowlers": [{"bowlerName": "A Bowler", "isActiveBowler": True}],
        }],
    }}}]}


class InningsSimulator:
    def __init__(self, total_overs: int, seed: int = 7):
        self.rng = random.Random(seed)
        self.total_overs = total_overs
        self.runs = 0
        self.wickets = 0
        self.next_batter = 2
        self.crease = [BATTING_ORDER[0], BATTING_ORDER[1]]
        self.scores = {name: 0 for name in BATTING_ORDER}

    def _fancy(self, over_int):
        markets = noise_markets()

        # Live over lines: the current over plus the next big over.
        for target in (over_int + 1, over_int + 2):
            if target <= self.total_overs and target not in BIG_OVERS:
                drift = self.rng.randint(-2, 4)
                markets.append(over_market(target, self.runs + 8 + drift,
                                           self.rng.choice([90.0, 100.0, 150.0, 250.0])))
        for big in BIG_OVERS:
            if big > over_int:
                markets.append(over_market(big, self.runs + (big - over_int) * 8,
                                           self.rng.choice([88.0, 100.0, 150.0])))
                break

        # Batsman markets, occasionally suspended mid-over.
        for slot, name in enumerate(self.crease):
            suspended = self.rng.random() < 0.15
            markets.append(batsman_market(
                FANCY_NAMES[name], self.scores[name] + self.rng.randint(4, 12),
                0 if suspended else self.rng.choice([85.0, 90.0, 110.0, 120.0]),
                800_000 + slot,
            ))
        return {"fancyBetMarkets": markets}

    def balls(self):
        """Yields (fancy_payload, score_payload) for every ball of the innings."""
        for over in range(self.total_overs):
            for ball in range(1, 7):
                striker = self.crease[0]
                scored = self.rng.choices([0, 1, 2, 4, 6], weights=[38, 34, 12, 11, 5])[0]
                self.runs += scored
                self.scores[striker] += scored

                out = self.rng.random() < 0.028 and self.wickets < 9
                if out:
                    self.wickets += 1
                    if self.next_batter < len(BATTING_ORDER):
                        log.info("WICKET - %s out for %d, %s in",
                                 striker, self.scores[striker], BATTING_ORDER[self.next_batter])
                        self.crease[0] = BATTING_ORDER[self.next_batter]
                        self.next_batter += 1
                elif scored % 2 == 1:
                    self.crease.reverse()

                overs_str = f"{over}.{ball}" if ball < 6 else f"{over + 1}.0"
                if ball == 6:
                    self.crease.reverse()

                yield (
                    self._fancy(over),
                    scorecard(self.runs, self.wickets, overs_str, self.crease[0], self.crease[1]),
                )


async def run_replay(total_overs: int, speed: float) -> None:
    # A replay resets the database before it writes. Without the same lock the
    # scraper takes, running one during a live match destroys that match's rows
    # and then interleaves synthetic ones with the real feed.
    try:
        lock = SingleInstance(LOCK_PATH).acquire()
    except AlreadyRunning:
        log.error(
            "A scraper is already running and owns the live database.\n"
            "    A replay would RESET it and wipe that match's data.\n"
            "    Stop the scraper first, or replay in a copy of the project."
        )
        return

    dirs = setup_match_dirs("replay_session")
    state = MatchState()
    store = LiveStore()
    store.reset()
    store.set_meta("event_id", "replay")

    exporter = CsvExporter()
    archiver = Archiver(store.conn, dirs)
    ticker = Ticker(state, store, exporter, archiver)

    simulator = InningsSimulator(total_overs)
    delay = 0.25 / max(speed, 0.01)

    log.info("Replaying %d overs at %gx (archives -> %s)", total_overs, speed, dirs["single_over"])
    try:
        for fancy, score in simulator.balls():
            state.update_fancy(fancy)
            state.update_score(score)
            await ticker.tick_once()
            await asyncio.sleep(delay)
    finally:
        await archiver.drain()
        exporter.close()
        rows = store.conn.execute("SELECT COUNT(*) FROM ticks").fetchone()[0]
        store.close()
        lock.release()

    log.info("Replay finished - %d rows written, %d unchanged ticks skipped",
             ticker.ticks_written, ticker.ticks_skipped)
    log.info("SQLite now holds %d ticks. Start the board with:", rows)
    log.info("    python -m streamlit run dashboard.py")


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay a synthetic innings through the pipeline.")
    parser.add_argument("--overs", type=int, default=8, help="overs to simulate (default 8)")
    parser.add_argument("--speed", type=float, default=10.0, help="speed multiplier (default 10)")
    args = parser.parse_args()

    configure_logging()
    try:
        asyncio.run(run_replay(args.overs, args.speed))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
