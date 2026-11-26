# credentials.py
"""
Credential storage for every bookmaker, backed by the OS credential vault
(Windows Credential Manager, via the `keyring` package) instead of the
plaintext .env files each project used before. A password once saved is
never read back into the UI - the Settings screen only ever shows whether
one is present, never its value.
"""

import keyring

_SERVICE_PREFIX = "LiveBettingHub"


def _service(bookmaker_key: str) -> str:
    return f"{_SERVICE_PREFIX}:{bookmaker_key}"


def get_username(bookmaker_key: str) -> str:
    return keyring.get_password(_service(bookmaker_key), "username") or ""


def has_password(bookmaker_key: str) -> bool:
    return bool(keyring.get_password(_service(bookmaker_key), "password"))


def get_password(bookmaker_key: str) -> str:
    """Only for handing credentials to a scraper subprocess - never for display."""
    return keyring.get_password(_service(bookmaker_key), "password") or ""


def set_credentials(bookmaker_key: str, username: str | None, password: str | None) -> None:
    """
    Either field can be left as None to leave it unchanged - the Settings
    form submits both, but a blank password field means "keep the saved one".
    """
    service = _service(bookmaker_key)
    if username is not None:
        keyring.set_password(service, "username", username)
    if password:
        keyring.set_password(service, "password", password)


def clear_credentials(bookmaker_key: str) -> None:
    service = _service(bookmaker_key)
    for field in ("username", "password"):
        try:
            keyring.delete_password(service, field)
        except keyring.errors.PasswordDeleteError:
            pass
