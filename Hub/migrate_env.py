# migrate_env.py
"""
One-shot import: pulls the plaintext credentials each project's own .env
file has been holding and pushes them into keyring, so the Hub's Settings
screen has something to show on first run. Does not touch or delete the
.env files - they're left as they are for you to clear out by hand once
you've confirmed the import worked.
"""

from __future__ import annotations

import os
import re

from config import BOOKMAKERS
from credentials import set_credentials

_ENV_LINE = re.compile(
    r"""^\s*(?:export\s+|setx?\s+|\$env:)?
        ([A-Za-z_][A-Za-z0-9_]*)
        \s*[:=]\s*
        (.*)$""",
    re.VERBOSE,
)
_ENV_SETX = re.compile(r"""^\s*setx\s+([A-Za-z_][A-Za-z0-9_]*)\s+(.+)$""", re.VERBOSE)

_ENV_VAR_NAMES = {
    "sky": ("SKYIM_USERNAME", "SKYIM_PASSWORD"),
    "lotus": ("LOTUSBOOK_USERNAME", "LOTUSBOOK_PASSWORD"),
    "diamond": ("DIAMONDEXCH_USERNAME", "DIAMONDEXCH_PASSWORD"),
}


def _parse_env_file(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    if not os.path.exists(path):
        return values
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        for line in handle:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            stripped = line.rstrip("\n")
            match = _ENV_SETX.match(stripped) or _ENV_LINE.match(stripped)
            if not match:
                continue
            key, value = match.group(1), match.group(2).strip().strip("\"'")
            if value:
                values[key] = value
    return values


def migrate_all() -> list[str]:
    """Returns a human-readable line per bookmaker describing what happened."""
    report = []
    for key, bookmaker in BOOKMAKERS.items():
        if key not in _ENV_VAR_NAMES:
            continue
        env_path = os.path.join(bookmaker["project_dir"], ".env")
        values = _parse_env_file(env_path)
        user_var, pass_var = _ENV_VAR_NAMES[key]
        username = values.get(user_var)
        password = values.get(pass_var)
        if not username and not password:
            report.append(f"{bookmaker['label']}: nothing found in {env_path}")
            continue
        set_credentials(key, username, password)
        found = ", ".join(f for f, v in ((user_var, username), (pass_var, password)) if v)
        report.append(f"{bookmaker['label']}: imported {found} from {env_path}")
    return report


if __name__ == "__main__":
    for line in migrate_all():
        print(line)
