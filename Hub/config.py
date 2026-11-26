# config.py
"""
Bookmaker registry - the single place that lists which projects the Hub
can drive, how to launch each one, and whether it's wired up yet.

To add a new bookmaker card, add an entry here; nothing else in the Hub
needs to know about a specific project.
"""

import os

HUB_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(HUB_DIR)

DEFAULT_RECORDINGS_FOLDER = os.path.join(
    os.path.expanduser("~"), "OneDrive", "Documents", "Live Betting Recordings"
)

BOOKMAKERS = {
    "sky": {
        "label": "Sky",
        "hint": "skyexch.art",
        "project_dir": os.path.join(ROOT_DIR, "Sky-IM"),
        "run_script": "run.py",
        # Name of the packaged sibling exe (<dist folder>/<name>/<name>.exe),
        "frozen_exe_name": "SkyIM",
        "port": 8501,
        "enabled": True,
        "cred_fields": ["username", "password"],
        # Card accent colour (hub_app.py) - lets a card be told apart from
        # the others at a glance instead of every card reading identically.
        "accent_color": "#3B82F6",
        # Sky-IM's own single-instance guard (single_instance.py). Probing
        # this OS-level lock - not the dashboard port - is what lets the Hub
        # tell a card is already running even after the Hub itself restarts
        # and loses its in-memory process handle. The port alone isn't
        # reliable for this: if something else is already sitting on 8501,
        # Sky-IM's own find_free_port() bumps its dashboard to the next free
        # port, so "is 8501 answering" can say No while Sky is very much running.
        "lock_file": ".skyim.lock",
    },
    "lotus": {
        "label": "Lotus",
        "hint": "lotusbook.cricket",
        "project_dir": os.path.join(ROOT_DIR, "Lotus-IM"),
        "run_script": "run.py",
        "frozen_exe_name": "DAOps",
        "port": 8502,
        "enabled": True,
        "cred_fields": ["username", "password"],
        "lock_file": None,  # Lotus-IM has no single-instance guard of its own yet
        "accent_color": "#EC4899",
    },
    "diamond": {
        "label": "Diamond",
        "hint": "diamondexch99.com",
        "project_dir": os.path.join(ROOT_DIR, "Diamond-IM"),
        "run_script": "run.py",
        "frozen_exe_name": "DiamondIM",
        "port": 8504,
        # Freshly ported and not yet run against a live match - see
        # Diamond-IM/config.py for the open items (URL/event-id shape,
        # headless behaviour, a regex lookbehind quirk in the session
        # parser) worth watching on the first real run.
        "enabled": True,
        "cred_fields": ["username", "password"],
        "lock_file": ".diamondim.lock",
        "accent_color": "#F5A623",
    },
}

BOARD_LOG_NAME = "board.log"
HEALTH_TIMEOUT_SECONDS = 60.0
