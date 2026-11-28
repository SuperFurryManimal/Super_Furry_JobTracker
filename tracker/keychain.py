"""Store secrets in the system's own password store, via the `keyring` library.

That's the Keychain on a Mac and Credential Manager on Windows. Used for the email App Password,
the Claude API key and the job-board API keys. Where no password store is available (some Linux
setups), set the environment variables instead: JOBTRACKER_MAIL_PASSWORD, ANTHROPIC_API_KEY,
JOBTRACKER_REED_KEY and JOBTRACKER_ADZUNA_KEY.
"""
import os
import sys

SERVICE = "Job Tracker (email)"
ENV_VAR = "JOBTRACKER_MAIL_PASSWORD"

if sys.platform == "darwin":
    STORE_NAME = "your Mac's Keychain"
elif sys.platform == "win32":
    STORE_NAME = "Windows Credential Manager"
else:
    STORE_NAME = "your system's password store"


def _keyring():
    try:
        import keyring
        from keyring.backends import fail
    except ImportError:
        return None
    backend = keyring.get_keyring()
    return None if isinstance(backend, fail.Keyring) else keyring


def available() -> bool:
    return _keyring() is not None


def save(account: str, password: str, service: str = SERVICE) -> None:
    kr = _keyring()
    if kr is None:
        raise RuntimeError(f"No password store is available on this computer ({STORE_NAME}).")
    kr.set_password(service, account, password)


def load(account: str, service: str = SERVICE, env_var: str = ENV_VAR):
    if env_var and os.environ.get(env_var):
        return os.environ[env_var]
    kr = _keyring()
    if kr is None or not account:
        return None
    try:
        return kr.get_password(service, account)
    except Exception:  # a locked or broken store: behave as if nothing is saved
        return None


def delete(account: str, service: str = SERVICE) -> None:
    kr = _keyring()
    if kr is None or not account:
        return
    try:
        kr.delete_password(service, account)
    except Exception:  # nothing saved under that name
        pass
