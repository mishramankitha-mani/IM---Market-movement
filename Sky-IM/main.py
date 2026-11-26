# main.py
"""
Sky-IM scraper entry point.

    python main.py                 # prompts for the match link
    python main.py <match-url>     # or pass it directly

Run the dashboard alongside it in a second terminal:

    python -m streamlit run dashboard.py
"""

import asyncio
import json
import logging
import os
import sys
import uuid
from datetime import datetime

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from archiver import Archiver
from browser_engine import run_browser_session
from config import ARCHIVE_ROOT, CURRENT_MATCH_FILE, LOCK_PATH, configure_logging
from csv_writer import CsvExporter
from single_instance import AlreadyRunning, SingleInstance
from state import MatchState
from store import LiveStore, get_meta
from ticker import Ticker
from utils import extract_event_id, normalize_url, sanitize_filename, setup_match_dirs

log = logging.getLogger("skyim")


def blank_store() -> LiveStore:
    """
    Opens the live database and empties it for a new run.

    Called before the link is even asked for, so a board left open from the
    previous match goes blank the moment the program starts rather than showing
    stale charts until the first tick of the new one arrives.

    The run id is what makes that stick: row ids restart at 1 after the reset,
    so the dashboard's caches - which key on the write counter - would
    otherwise serve the previous match's rows under the very same keys.
    """
    store = LiveStore()
    store.reset()
    store.set_meta("run_id", uuid.uuid4().hex)
    store.set_meta("status", "awaiting_link")
    return store


class Session:
    """Owns every resource for one match run and tears them all down cleanly."""

    def __init__(self, event_id: str, lock: SingleInstance | None = None,
                 store: LiveStore | None = None, folder_name: str | None = None,
                 resume: bool = False):
        self.event_id = event_id
        self.lock = lock
        self.folder_name = folder_name or f"match_{event_id}"
        # An explicit name (from the Hub) is the user's choice - never
        # auto-relabel it once the match title arrives.
        self._folder_name_locked = folder_name is not None
        self.dirs = setup_match_dirs(self.folder_name)
        self._write_match_file()

        self.state = MatchState()
        # The store is normally opened and blanked by run() before the link
        # prompt, so the board is already empty by the time we get here.
        self.store = store or blank_store()
        self.store.set_meta("event_id", event_id)
        self.store.set_meta("status", "live")

        if resume:
            progress = self.store.latest_progress()
            if progress:
                self.state.innings = progress["innings"] or 1
                self.state.last_team = progress["batting_team"]
                self.state.last_over_int = progress["over_int"]
                log.info(
                    "Resuming mid-match: innings %s, team %r, last over_int %s",
                    self.state.innings, self.state.last_team, self.state.last_over_int,
                )

        self.exporter = CsvExporter()
        self.archiver = Archiver(self.store.conn, self.dirs)
        self.ticker = Ticker(self.state, self.store, self.exporter, self.archiver)

    def _write_match_file(self) -> None:
        with open(CURRENT_MATCH_FILE, "w", encoding="utf-8") as handle:
            json.dump({"event_id": self.event_id, "folder_name": self.folder_name}, handle, indent=2)

    # ------------------------------------------------------- feed hooks ----
    def on_fancy(self, payload: dict) -> None:
        self.state.update_fancy(payload)

    def on_score(self, payload: dict) -> None:
        title = self.state.update_score(payload)
        if title:
            self._rename_archive_folder(title)

    def on_match_odds(self, payload: dict) -> None:
        self.state.update_match_odds(payload)

    def _rename_archive_folder(self, title: str) -> None:
        """Relabels the dated Match folder's match_<id> subfolder once the match title is known."""
        if self._folder_name_locked:
            return
        new_folder = f"{sanitize_filename(title)}_{self.event_id}"
        old_base = os.path.join(ARCHIVE_ROOT, self.folder_name)
        new_base = os.path.join(ARCHIVE_ROOT, new_folder)

        if new_folder == self.folder_name or not os.path.isdir(old_base) or os.path.exists(new_base):
            return

        try:
            os.rename(old_base, new_base)
        except OSError as error:
            # A pending archive render can hold the directory open on Windows.
            log.warning("Could not rename archive folder: %s", error)
            return

        self.dirs = {key: path.replace(old_base, new_base) for key, path in self.dirs.items()}
        self.archiver.set_dirs(self.dirs)
        self.folder_name = new_folder
        self._write_match_file()
        self.store.set_meta("match_title", title)
        self.store.set_meta("folder_name", new_folder)
        log.info("Archive folder renamed to '%s'", new_folder)

    # ---------------------------------------------------------- lifecycle ----
    async def close(self) -> None:
        await self.archiver.drain()
        self.exporter.close()
        self.store.close()
        if self.lock is not None:
            self.lock.release()


async def run(match_url: str | None = None, folder_name: str | None = None) -> int:
    print("=" * 58)
    print("           SKY-IM  |  LIVE SESSION SCRAPER")
    print("=" * 58)

    # Refuse to start if another scraper already owns the database. Checked
    # before the prompt so you are not asked for a link only to be turned away.
    try:
        lock = SingleInstance(LOCK_PATH).acquire()
    except AlreadyRunning as error:
        log.error("%s", error)
        return 1

    if not match_url:
        # Interactive path only (no URL known yet): blank immediately so the
        # board doesn't sit showing a stale unrelated match while waiting for
        # input. The Hub always passes a URL directly and never takes this
        # branch, so it isn't affected by the earlier blank.
        store = blank_store()
    else:
        # A URL is already known - open the store WITHOUT wiping it yet, so
        # the resume-vs-fresh decision below can still see what was there
        # before this run started.
        store = LiveStore()

    def give_up(code: int) -> int:
        store.close()
        lock.release()
        return code

    try:
        if not match_url:
            match_url = input("\nPaste Match Link: ")
    except (KeyboardInterrupt, EOFError):
        log.info("Cancelled before a match was chosen.")
        return give_up(0)

    event_id = extract_event_id(normalize_url(match_url))
    if not event_id:
        log.error("No 7-10 digit event id found in %r. Nothing to scrape.", match_url)
        return give_up(1)

    match_url = normalize_url(match_url)

    # Resume, don't reset, when this is the SAME match the store already had
    # in progress (e.g. the Hub restarted after a code update, or a crash) -
    # a plain reset here is what silently relabelled a real second innings as
    # "innings 1" again and lost whatever over was mid-flight at the restart.
    previous_event_id = get_meta(store.conn, "event_id")
    resuming = previous_event_id == event_id
    if resuming:
        log.info("Same event (%s) already in the live DB - resuming instead of resetting.", event_id)
    else:
        store.reset()
        store.set_meta("run_id", uuid.uuid4().hex)

    session = Session(event_id, lock=lock, store=store, folder_name=folder_name, resume=resuming)
    log.info("Event %s ready. Live DB: %s", event_id, session.store.path)

    ticker_task = asyncio.create_task(session.ticker.run(), name="ticker")
    try:
        await run_browser_session(match_url, session.on_fancy, session.on_score, session.on_match_odds)
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.info("Interrupted.")
    except Exception as error:
        # Playwright's own teardown can fail once its driver subprocess has
        # gone (Ctrl-C). The run is already over at this point, so this must
        # not turn a clean shutdown into a traceback.
        log.debug("Browser session ended abnormally: %s", error)
    finally:
        ticker_task.cancel()
        try:
            await ticker_task
        except asyncio.CancelledError:
            pass
        # Save the charts for whoever was still batting, and for the over in
        # progress, before the process goes away.
        try:
            session.ticker.archive_open_batsmen("shutdown")
            # Through the ticker rather than the archiver directly, so the
            # closing over is filed under the innings actually being played.
            # Calling the archiver here took the innings default of 1, which in
            # the second innings collided with an over already saved and was
            # silently dropped by the once-only guard.
            session.ticker.archive_current_over("shutdown")
        except Exception:
            log.exception("Could not archive final charts")
        await session.close()
        log.info("Shut down cleanly.")

    return 0


def main() -> int:
    configure_logging()
    url = sys.argv[1] if len(sys.argv) > 1 else None
    try:
        return asyncio.run(run(url))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
