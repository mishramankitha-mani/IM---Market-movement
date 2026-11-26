# run.py
r"""
Single-command launcher: starts the analytics board and the data source together.

    python run.py                  # live scraper + board
    python run.py --replay         # simulated innings + board (no browser, no match)
    python run.py --replay --overs 20 --speed 30
    python run.py --no-board       # data source only
    python run.py <match-url>      # skip the "paste link" prompt
    python run.py <url> --output-folder D:\Recordings --match-name TeamA_vs_TeamB

Streamlit is a web server and has to live in its own process, so this starts it
as a managed subprocess, waits until it is actually serving, opens your browser
at it, and shuts it down again when the scraper stops. Ctrl-C stops both.
"""

import argparse
import asyncio
import logging
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
import webbrowser

# Emoji and other non-ASCII output can appear in prints and log lines here
# and in main.py. Attached to a real console, Windows' own UTF-8-for-consoles
# handling (PEP 528) covers that; redirected to a file/pipe (the Hub already
# forces this via PYTHONIOENCODING, but a teammate double-clicking the
# packaged exe directly won't have that set) Python falls back to the ANSI
# codepage, which crashes on the first unmappable character. Doing it here
# makes the exe self-sufficient regardless of how it's launched.
if sys.stdout is not None:
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr is not None:
    sys.stderr.reconfigure(encoding="utf-8")

# BASE_DIR is computed locally, not imported from config, so --output-folder
# can be turned into the SKYIM_ARCHIVE_ROOT env var before config.py (which
# reads it at import time) is ever loaded - see main() below.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

log = logging.getLogger("skyim.run")

BOARD_LOG = os.path.join(BASE_DIR, "board.log")
DEFAULT_PORT = 8501

# Internal flag this program re-invokes itself with to act as JUST the
# dashboard process - see start_board()/_run_dashboard_mode() below.
_DASHBOARD_MODE_FLAG = "--__dashboard__"


def _is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def _bundle_dir() -> str:
    """Where a frozen build's bundled data files (dashboard.py) live."""
    return getattr(sys, "_MEIPASS", BASE_DIR)


def _shared_browser_dir() -> str:
    """
    Where the Chromium shared with DAOps lives: not bundled inside this
    exe's own _internal/ - a sibling folder at the distribution root
    (SkyIM/, DAOps/, Hub/, browser/ all side by side), so the ~400-700MB
    browser is copied once instead of once per exe. Only meaningful when
    frozen; sys.executable is the real python.exe in dev.
    """
    return os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "browser")


def _self_invoke_prefix() -> list[str]:
    """
    Command prefix to re-launch this same program as a subprocess.

    In dev, sys.executable is the real python.exe - it needs this script's
    own path as an argument to know what to run. Frozen, sys.executable IS
    the packaged exe already, self-contained; passing this script's path
    too would be treated as a second positional CLI argument (a bogus
    match-url) instead of "the script to run".
    """
    if _is_frozen():
        return [sys.executable]
    return [sys.executable, os.path.abspath(__file__)]


def _run_dashboard_mode(port: str) -> int:
    """
    Internal mode: act as ONLY the Streamlit dashboard, nothing else.

    `streamlit run <path>` needs a real file it can open and read the
    source of - not a Python module object - so a frozen build must ship
    dashboard.py as bundled DATA (see the .spec file), not just compiled
    bytecode, and this resolves that extracted path rather than BASE_DIR.
    """
    # Streamlit's own developmentMode auto-detection checks whether
    # "site-packages" appears in its __file__ - inside a frozen bundle it
    # never does, so it wrongly concludes this is an unpackaged dev
    # checkout, which then refuses --server.port outright ("server.port
    # does not work when global.developmentMode is true"). Force it off
    # explicitly via Streamlit's documented env var override.
    os.environ["STREAMLIT_GLOBAL_DEVELOPMENT_MODE"] = "false"
    from streamlit.web import cli as stcli
    dashboard_path = os.path.join(_bundle_dir(), "dashboard.py")
    sys.argv = [
        "streamlit", "run", dashboard_path,
        "--server.port", port,
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
    ]
    return stcli.main()


def port_in_use(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    """
    True when something is already listening.

    Tested by CONNECTING, not by binding. Binding is not a reliable occupancy
    test on Windows: an existing server holding 0.0.0.0 does not stop a bind to
    127.0.0.1, and SO_REUSEADDR lets a second bind succeed outright. The probe
    therefore reported every port free, a stale Streamlit kept 8501, and the
    board opened at that address served the OTHER project's dashboard while
    this one sat behind it.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, port)) == 0


def find_free_port(preferred: int = DEFAULT_PORT, attempts: int = 20) -> int:
    """Returns `preferred` if nothing is listening on it, else the next port up."""
    for port in range(preferred, preferred + attempts):
        if not port_in_use(port):
            return port
    raise RuntimeError(f"No free port in {preferred}-{preferred + attempts}")


def start_board(port: int) -> subprocess.Popen:
    """Launches Streamlit headless; we open the browser ourselves once it is up."""
    command = _self_invoke_prefix() + [_DASHBOARD_MODE_FLAG, str(port)]
    handle = open(BOARD_LOG, "w", encoding="utf-8")
    process = subprocess.Popen(
        command, cwd=BASE_DIR, stdout=handle, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    process._log_handle = handle  # keep it open for the process lifetime
    return process


async def wait_for_board(process: subprocess.Popen, port: int, timeout: float = 60.0) -> bool:
    """Polls Streamlit's health endpoint until it reports ready."""
    url = f"http://localhost:{port}/_stcore/health"
    deadline = asyncio.get_running_loop().time() + timeout

    while asyncio.get_running_loop().time() < deadline:
        if process.poll() is not None:
            log.error("Board process exited early (code %s). See %s", process.returncode, BOARD_LOG)
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.read().strip() == b"ok":
                    return True
        except (urllib.error.URLError, OSError):
            pass
        await asyncio.sleep(0.5)

    log.error("Board did not become ready within %.0fs. See %s", timeout, BOARD_LOG)
    return False


def stop_board(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    log.info("Stopping board...")
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
    finally:
        handle = getattr(process, "_log_handle", None)
        if handle:
            handle.close()


async def run_all(args) -> int:
    board = None
    port = None

    if args.board:
        port = find_free_port(args.port)
        if port != args.port:
            # Worth shouting about: an old server on the usual port will keep
            # answering there, so a browser tab left open shows someone else's
            # dashboard while this one runs quietly next door.
            log.warning(
                "Port %d is already in use by another server - this board is on "
                "%d instead. Open http://localhost:%d, not %d.",
                args.port, port, port, args.port,
            )
        board = start_board(port)
        log.info("Starting board on http://localhost:%d ...", port)

        if not await wait_for_board(board, port):
            stop_board(board)
            return 1

        log.info("Board ready at http://localhost:%d", port)
        if args.open_browser:
            webbrowser.open(f"http://localhost:{port}")

    try:
        if args.replay:
            from replay import run_replay
            await run_replay(args.overs, args.speed)
            if board:
                log.info("Replay done. Board still live at http://localhost:%d", port)
                log.info("Press Ctrl-C to stop it.")
                while board.poll() is None:
                    await asyncio.sleep(1)
        else:
            from main import run as run_scraper
            return await run_scraper(args.url, folder_name=args.match_name)
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.info("Interrupted.")
    finally:
        if board:
            stop_board(board)

    return 0


def main() -> int:
    # Internal re-invocation (see start_board()) - act as only the dashboard
    # and skip all the normal scraper/argparse setup below entirely.
    if len(sys.argv) >= 3 and sys.argv[1] == _DASHBOARD_MODE_FLAG:
        return _run_dashboard_mode(sys.argv[2])

    if _is_frozen():
        # Playwright looks for its browser at this env var (or its own
        # default cache dir, which won't exist on a teammate's machine and
        # has no internet fallback in an offline build) - point it at the
        # shared copy at the distribution root instead. Must happen before
        # anything below imports playwright (main.py -> browser_engine.py).
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", _shared_browser_dir())

    parser = argparse.ArgumentParser(
        description="Run the Sky-IM data source and analytics board together.",
    )
    parser.add_argument("url", nargs="?", help="match URL (skips the prompt)")
    parser.add_argument("--replay", action="store_true",
                        help="feed a simulated innings instead of scraping a live match")
    parser.add_argument("--overs", type=int, default=8, help="replay length (default 8)")
    parser.add_argument("--speed", type=float, default=10.0, help="replay speed (default 10)")
    parser.add_argument("--no-board", dest="board", action="store_false",
                        help="do not start the dashboard")
    parser.add_argument("--no-open", dest="open_browser", action="store_false",
                        help="start the board but do not open a browser tab")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"preferred board port (default {DEFAULT_PORT})")
    parser.add_argument("--output-folder", default=None,
                        help="where this match's CSV archive tree is written (default: 'Match DD-MM-YY/' here)")
    parser.add_argument("--match-name", default=None,
                        help="explicit folder name for this match's saved data (default: auto-named from the match)")
    args = parser.parse_args()

    if args.output_folder:
        os.environ["SKYIM_ARCHIVE_ROOT"] = os.path.abspath(args.output_folder)

    from config import configure_logging
    configure_logging()
    try:
        return asyncio.run(run_all(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
