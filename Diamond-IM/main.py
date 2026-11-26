# main.py
"""
Diamond-IM scraper entry point.

    python main.py                 # prompts for the match link
    python main.py <match-url>     # or pass it directly

Run the dashboard alongside it in a second terminal:

    python -m streamlit run dashboard.py

Same shape as Sky-IM/Lotus-IM's main.py (Session owns every resource for one
run and tears them down cleanly, run() wires the lock/store/ticker/browser
together) - the one difference is a single `on_text` feed hook instead of
Sky's on_fancy/on_score pair, since Diamond has one page-text feed, not two
JSON ones.
"""

import asyncio
import json
import logging
import os
import sys
import uuid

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

log = logging.getLogger("diamondim")


def blank_store() -> LiveStore:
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
        self._folder_name_locked = folder_name is not None
        self.dirs = setup_match_dirs(self.folder_name)
        self._write_match_file()

        self.state = MatchState()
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

    # ------------------------------------------------------- feed hook ----
    def on_text(self, page_text: str) -> None:
        title = self.state.update_text(page_text)
        if title:
            self._rename_archive_folder(title)

    def _rename_archive_folder(self, title: str) -> None:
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
    print("         DIAMOND-IM  |  LIVE SESSION SCRAPER")
    print("=" * 58)

    try:
        lock = SingleInstance(LOCK_PATH).acquire()
    except AlreadyRunning as error:
        log.error("%s", error)
        return 1

    if not match_url:
        # Interactive path only (no URL known yet): blank immediately so the
        # board doesn't sit showing a stale unrelated match while waiting for
        # input. The Hub always passes a URL directly and never takes this
        # branch.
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
        log.error("Could not derive an identity from %r. Nothing to scrape.", match_url)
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
        await run_browser_session(match_url, session.on_text)
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.info("Interrupted.")
    except Exception:
        # browser_engine.py already logs (and recovers from) everything
        # expected during setup and polling - reaching here means something
        # genuinely unanticipated escaped it. Logged at ERROR with the full
        # traceback on purpose: a swallowed exception here previously looked
        # identical to "the scraper is running fine and just hasn't logged
        # anything yet", with no way to tell the two apart.
        log.exception("Browser session ended abnormally")
    finally:
        ticker_task.cancel()
        try:
            await ticker_task
        except asyncio.CancelledError:
            pass
        try:
            session.ticker.archive_open_batsmen("shutdown")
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
