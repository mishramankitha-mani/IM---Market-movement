# entrypoint.py
"""
PyInstaller entry point for the Hub. hub_app.py itself is never imported -
Streamlit reads and execs it as a source file at runtime (see stcli.main_run
below) - so PyInstaller's static analysis, which only follows normal Python
import statements starting from THIS file, can't see through to hub_app.py's
own imports (config, credentials, process_manager, migrate_env) to know to
bundle them. Importing them here, unused, is what makes that happen.
"""

import os
import sys

import config as _config  # noqa: F401
import credentials as _credentials  # noqa: F401
import process_manager as _process_manager  # noqa: F401
import migrate_env as _migrate_env  # noqa: F401
import tkinter as _tkinter  # noqa: F401
from tkinter import filedialog as _tkinter_filedialog  # noqa: F401


def _bundle_dir() -> str:
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    # See Sky-IM/run.py's _run_dashboard_mode for why this is needed: inside
    # a frozen bundle, Streamlit's own developmentMode auto-detection wrongly
    # concludes it's an unpackaged dev checkout, which then refuses to honor
    # --server.port at all.
    os.environ["STREAMLIT_GLOBAL_DEVELOPMENT_MODE"] = "false"

    from streamlit.web import cli as stcli
    app_path = os.path.join(_bundle_dir(), "hub_app.py")
    sys.argv = [
        "streamlit", "run", app_path,
        "--server.port", "8500",
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
    ]
    return stcli.main()


if __name__ == "__main__":
    sys.exit(main())
