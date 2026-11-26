# run.py
r"""
Single-command launcher: starts the analytics board and the data source together.

    python run.py                  # live scraper + board
    python run.py --no-board       # data source only
    python run.py <match-url>      # skip the "paste link" prompt
    python run.py <url> --output-folder D:\Recordings --match-name TeamA_vs_TeamB

Same shape as Sky-IM's run.py, including the Hub contract
(`<url> --no-open --port <N> [--output-folder ...] [--match-name ...]`).
No --replay mode yet - Diamond's legacy app never had one, so nothing to port.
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

if sys.stdout is not None:
    sys.stdout.reconfigure(encoding="utf-8")
if sys.stderr is not None:
    sys.stderr.reconfigure(encoding="utf-8")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

log = logging.getLogger("diamondim.run")

BOARD_LOG = os.path.join(BASE_DIR, "board.log")
DEFAULT_PORT = 8504

_DASHBOARD_MODE_FLAG = "--__dashboard__"


def _is_frozen() -> bool:
    return getattr(sys, "frozen", False)


def _bundle_dir() -> str:
    return getattr(sys, "_MEIPASS", BASE_DIR)


def _shared_browser_dir() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "browser")


def _self_invoke_prefix() -> list[str]:
    if _is_frozen():
        return [sys.executable]
    return [sys.executable, os.path.abspath(__file__)]


def _run_dashboard_mode(port: str) -> int:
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
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, port)) == 0


def find_free_port(preferred: int = DEFAULT_PORT, attempts: int = 20) -> int:
    for port in range(preferred, preferred + attempts):
        if not port_in_use(port):
            return port
    raise RuntimeError(f"No free port in {preferred}-{preferred + attempts}")


def start_board(port: int) -> subprocess.Popen:
    command = _self_invoke_prefix() + [_DASHBOARD_MODE_FLAG, str(port)]
    handle = open(BOARD_LOG, "w", encoding="utf-8")
    process = subprocess.Popen(
        command, cwd=BASE_DIR, stdout=handle, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    process._log_handle = handle
    return process


async def wait_for_board(process: subprocess.Popen, port: int, timeout: float = 60.0) -> bool:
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
        from main import run as run_scraper
        return await run_scraper(args.url, folder_name=args.match_name)
    except (KeyboardInterrupt, asyncio.CancelledError):
        log.info("Interrupted.")
    finally:
        if board:
            stop_board(board)

    return 0


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == _DASHBOARD_MODE_FLAG:
        return _run_dashboard_mode(sys.argv[2])

    if _is_frozen():
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", _shared_browser_dir())

    parser = argparse.ArgumentParser(
        description="Run the Diamond-IM data source and analytics board together.",
    )
    parser.add_argument("url", nargs="?", help="match URL (skips the prompt)")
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
        os.environ["DIAMONDEXCH_ARCHIVE_ROOT"] = os.path.abspath(args.output_folder)

    from config import configure_logging
    configure_logging()
    try:
        return asyncio.run(run_all(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
