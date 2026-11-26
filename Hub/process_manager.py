# process_manager.py
"""
Starts/stops each bookmaker's existing run.py as a subprocess and tracks it.

Credentials are handed down as env vars built fresh from keyring for each
launch (both projects already prefer an env var already set over their own
.env file - see config.py/auth_session.py in each project - so this quietly
takes precedence over the plaintext .env without either project needing to
change how it reads credentials).
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from credentials import get_password, get_username

if sys.platform == "win32":
    import msvcrt

HUB_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(HUB_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)


def _hub_log_path(bookmaker_key: str) -> str:
    # Each project's run.py already writes its OWN board.log (for the
    # dashboard subprocess it spawns internally) inside the project folder.
    # The outer run.py process we spawn here gets a separate log, owned by
    # the Hub, so the two writers never fight over the same file on Windows.
    return os.path.join(LOG_DIR, f"{bookmaker_key}.log")


def _friendly_log_path(bookmaker_key: str) -> str:
    return os.path.join(LOG_DIR, f"{bookmaker_key}_summary.log")


def log_friendly(bookmaker_key: str, message: str) -> None:
    """
    One plain-English line per lifecycle event (started, stopped, failed and
    why) - what a teammate reports back when something breaks, without
    having to read or paste the full internal log (logs/<key>.log, every
    line the engine itself prints - tracebacks, per-poll noise, everything).
    Deliberately dumb: no rotation, no levels, just a timestamp and a
    sentence, so it stays readable by someone who isn't a developer.
    """
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(_friendly_log_path(bookmaker_key), "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {message}\n")
    except OSError:
        pass


def summarize_failure(tail: str) -> str:
    """
    Reduces a multi-line internal-log tail to one short, human sentence for
    the friendly log - the last non-blank line is, in practice, always the
    actual error message here (every failure path in these projects prints
    its own plain-English reason as the final line before exiting), so this
    avoids dumping a raw traceback into a log meant to be teammate-readable.
    """
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    return lines[-1] if lines else "Unknown error - see Advanced logs."

# bookmaker_key -> {SKYIM_USERNAME, ...} env var names to inject
_ENV_VAR_NAMES = {
    "sky": ("SKYIM_USERNAME", "SKYIM_PASSWORD"),
    "lotus": ("LOTUSBOOK_USERNAME", "LOTUSBOOK_PASSWORD"),
    "diamond": ("DIAMONDEXCH_USERNAME", "DIAMONDEXCH_PASSWORD"),
}


def is_running(process: subprocess.Popen | None) -> bool:
    return process is not None and process.poll() is None


def _is_locked(lock_path: str) -> bool:
    """True if some OTHER process currently holds this OS-level lock file."""
    if not os.path.exists(lock_path):
        return False
    try:
        with open(lock_path, "r+", encoding="utf-8") as fh:
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True  # someone else holds it
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            return False
    except OSError:
        return False


def is_running_externally(bookmaker: dict) -> bool:
    """
    True when this bookmaker looks already running even though the Hub has
    no Popen handle for it - e.g. the Hub itself was restarted (page reload,
    server restart) and lost its in-memory session_state, while the scraper
    it started earlier is still alive in the background. Without this check,
    the Hub shows "Idle" for a card that's actually running, the next click
    of Start launches a SECOND instance, and the two collide - one of them
    (correctly) refuses to touch the database, but only after already
    grabbing and briefly holding a dashboard port on the way to finding that
    out.

    Sky-IM has its own single-instance lock file, which is authoritative
    regardless of which port its dashboard ended up on. Projects without one
    (Lotus, for now) fall back to searching for a live run.py process by
    command line - NOT a port check: a port collision (like the one that
    prompted this function to exist) can leave a completely unrelated
    bookmaker's dashboard sitting on this one's assigned port, which made an
    earlier, simpler version of this check report Lotus as "running" when
    the process actually listening on 8502 was Sky's overflow dashboard.
    """
    if not bookmaker["enabled"]:
        return False
    lock_file = bookmaker.get("lock_file")
    if lock_file:
        return _is_locked(_lock_file_path(bookmaker, lock_file))
    return find_external_pid(bookmaker) is not None


def _lock_file_path(bookmaker: dict, lock_file: str) -> str:
    """
    Where a bookmaker's own single-instance lock file lives.

    Sky-IM's config.py computes its lock path from its own __file__, which
    resolves inside the packaged SkyIM.exe's _internal/ folder when frozen -
    not bookmaker["project_dir"], a dev-layout path that doesn't exist at
    all in the packaged distribution.
    """
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(_target_executable(bookmaker))
        return os.path.join(exe_dir, "_internal", lock_file)
    return os.path.join(bookmaker["project_dir"], lock_file)


def find_external_pid(bookmaker: dict) -> int | None:
    """Finds this bookmaker's process when the Hub has no handle for it."""
    if getattr(sys, "frozen", False):
        # Packaged: the process IS the exe, its own name is the signal -
        # no python.exe/CommandLine matching needed.
        exe_name = bookmaker.get("frozen_exe_name")
        if not exe_name:
            return None
        ps_command = (
            f"(Get-CimInstance Win32_Process -Filter \"Name='{exe_name}.exe'\" | "
            f"Select-Object -First 1 -ExpandProperty ProcessId)"
        )
    else:
        if not bookmaker.get("run_script"):
            return None
        script = os.path.join(bookmaker["project_dir"], bookmaker["run_script"])
        ps_command = (
            f"(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
            f"Where-Object {{ $_.CommandLine -like '*{script}*' }} | "
            f"Select-Object -First 1 -ExpandProperty ProcessId)"
        )
    result = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_command],
        capture_output=True, text=True,
    )
    pid_text = result.stdout.strip()
    return int(pid_text) if pid_text.isdigit() else None


def stop_external(bookmaker: dict) -> None:
    """Stops a bookmaker's run.py tree found via find_external_pid, not a Popen handle."""
    pid = find_external_pid(bookmaker)
    if pid is not None:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def _target_executable(bookmaker: dict) -> str:
    """
    What to launch: the bookmaker's own packaged exe when the Hub itself is
    frozen, or `python run.py` in dev.

    The packaged distribution ships as sibling folders - Hub/, SkyIM/,
    DAOps/ - each PyInstaller's own onedir output. sys.executable is Hub.exe
    itself; going up once reaches Hub/'s parent (the distribution root),
    then down into "<name>/<name>.exe" for the sibling.
    """
    if getattr(sys, "frozen", False):
        exe_name = bookmaker["frozen_exe_name"]
        dist_root = os.path.dirname(os.path.dirname(sys.executable))
        return os.path.join(dist_root, exe_name, f"{exe_name}.exe")
    return os.path.join(bookmaker["project_dir"], bookmaker["run_script"])


def build_command(bookmaker: dict, match_link: str,
                   output_folder: str, folder_name: str, port: int) -> list[str]:
    target = _target_executable(bookmaker)
    command = [target] if getattr(sys, "frozen", False) else [sys.executable, target]
    command += [match_link, "--no-open", "--port", str(port)]
    if output_folder:
        command += ["--output-folder", output_folder]
    if folder_name:
        command += ["--match-name", folder_name]
    return command


def start(bookmaker_key: str, bookmaker: dict, match_link: str,
          output_folder: str, folder_name: str, port: int) -> subprocess.Popen:
    # bookmaker["project_dir"] is a dev-layout path (Hub/config.py's ROOT_DIR
    # is computed from __file__, which resolves inside a frozen Hub's own
    # _internal/ - "ROOT_DIR/Sky-IM" then points at a folder that doesn't
    # exist in the packaged distribution at all, and Popen raised
    # NotADirectoryError on it). The packaged exe's own sibling folder is
    # the right cwd for it regardless of what dev-layout path config.py has.
    if getattr(sys, "frozen", False):
        project_dir = os.path.dirname(_target_executable(bookmaker))
    else:
        project_dir = bookmaker["project_dir"]

    env = os.environ.copy()
    # Both projects print emoji straight to stdout. Attached to a real
    # console, Windows' own UTF-8-for-consoles handling (PEP 528) covers
    # that; redirected to a file/pipe - which is exactly what happens the
    # moment the Hub spawns this as a subprocess - Python falls back to the
    # ANSI codepage (cp1252 here), which has no mapping for most emoji and
    # raises UnicodeEncodeError on the very first print. That's what made
    # every Lotus start fail immediately. Forcing UTF-8 here fixes it for
    # every bookmaker's subprocess without touching either project's code.
    env["PYTHONIOENCODING"] = "utf-8"
    # Redirected stdout is fully block-buffered by default (a real console
    # would be line-buffered). A forceful taskkill - which is how stop()
    # always ends these processes - never gives Python a chance to flush on
    # exit, so whatever was still sitting in that buffer, including the
    # error message a failed start most needs to show, was silently lost.
    env["PYTHONUNBUFFERED"] = "1"
    # Explicit, unambiguous "don't prompt" signal for both projects'
    # interactive input() fallbacks (credentials, folder name, match link).
    # sys.stdin.isatty() looked like the natural check for this but is NOT
    # reliable here: on this Windows setup it reports True even when stdin
    # is redirected to DEVNULL below, so a check built on it still walked
    # into the prompt - it just failed fast (EOFError) instead of hanging,
    # rather than skipping the prompt and using the sensible default.
    env["HUB_NON_INTERACTIVE"] = "1"
    user_var, pass_var = _ENV_VAR_NAMES[bookmaker_key]
    username = get_username(bookmaker_key)
    password = get_password(bookmaker_key)
    if username:
        env[user_var] = username
    if password:
        env[pass_var] = password

    command = build_command(bookmaker, match_link, output_folder, folder_name, port)
    handle = open(_hub_log_path(bookmaker_key), "w", encoding="utf-8")
    process = subprocess.Popen(
        command, cwd=project_dir, env=env,
        stdout=handle, stderr=subprocess.STDOUT,
        # Both projects have interactive input() fallbacks (credential
        # prompts, "paste a link", "name this folder") for when someone runs
        # them directly in a terminal. Spawned here, there's no one to answer
        # - DEVNULL makes any such call raise EOFError immediately instead of
        # hanging forever with no error and no graph, which is exactly what
        # happened when Lotus's blank "folder name" field reached its
        # interactive prompt with nothing attached to answer it.
        stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    process._log_handle = handle  # keep it open for the process lifetime
    return process


def stop(process: subprocess.Popen | None) -> None:
    """
    Kills run.py's whole process tree via `taskkill /T`, not just the one
    Popen handle. run.py spawns its own dashboard.py subprocess (and the
    scraper spawns a Playwright browser); Popen.terminate() on Windows calls
    TerminateProcess() on ONLY the process we hold a handle to, so run.py
    died but its dashboard child didn't - it was still there, still holding
    port 8501, after every card that used plain terminate() was "Stopped".
    `/T` walks the same tree Windows itself tracks and takes all of it down
    together.
    """
    if not is_running(process):
        return
    subprocess.run(
        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
        capture_output=True,
    )
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
    finally:
        handle = getattr(process, "_log_handle", None)
        if handle:
            handle.close()


def tail_log(bookmaker_key: str, lines: int = 40) -> str:
    log_path = Path(_hub_log_path(bookmaker_key))
    if not log_path.exists():
        return ""
    try:
        content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])


def tail_friendly_log(bookmaker_key: str, lines: int = 20) -> str:
    log_path = Path(_friendly_log_path(bookmaker_key))
    if not log_path.exists():
        return ""
    try:
        content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])
