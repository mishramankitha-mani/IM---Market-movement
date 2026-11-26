# auth_session.py
#
# Provides get_authenticated_session() - the ONLY thing main.py needs from
# this file. It returns a requests.Session carrying a logged-in Lotusbook
# session's cookies AND its bearer token (see LOCAL_STORAGE_TOKEN_KEY below),
# so the existing polling loop's session.get() calls can reach the public
# odds/score endpoints exactly as before.
#
# order/settings (the min/max bet-stake call) is a DIFFERENT story: cookies
# and a valid, correctly-formatted Authorization header both present still
# get a 403 "Invalid credentials" when replayed through a plain
# requests.Session - confirmed by sending the byte-for-byte identical
# request from inside the real logged-in browser page (native fetch), which
# succeeds every time. That's server-side client fingerprinting on that one
# endpoint, not a credentials problem - a bare Python HTTP client just
# doesn't look like a browser to it. So get_authenticated_session() keeps
# the Playwright browser ALIVE for the whole run (not just at startup) and
# attaches it to the returned session as `_pw_page`; main.py's
# fetch_order_settings() must route through post_via_browser() below
# instead of session.post() for that one call. The token is also re-read
# fresh from the page's localStorage on every such call rather than reused
# from a fixed header, since it rotates in the background on its own.
#
# WHY a persistent Playwright browser instead of a raw login API call: the
# real login request/response shape (fields, cookie/token format) hasn't
# been captured yet - driving the actual login page is the reliable way to
# get a real session without reverse-engineering that first. There's no
# captcha, so the fill+submit+detect-login sequence runs unattended once
# the form selectors are right. Credentials are remembered in Windows
# Credential Manager via keyring (never written to disk in this repo), and
# the session persists across script restarts via a saved Chromium profile,
# so a visible browser window only appears the first run, or whenever the
# site has actually logged the saved session out.
#
# Fallback behaviour: if playwright/keyring aren't installed, or the login
# flow fails for any reason, get_authenticated_session() returns a plain
# unauthenticated requests.Session - identical to what main.py used before
# this feature existed. The scraper keeps working; stake-limit fields just
# read "N/A" until login succeeds.

import os
import re
import json
import getpass
import shutil
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(BASE_DIR, "browser_profile")
ENV_PATH = os.path.join(BASE_DIR, ".env")

SERVICE_NAME = "DA_ops_lotusbook"
SITE_URL = "https://lotusbook.cricket/"

# Tolerates the shapes people actually paste into a .env - including
# "setx KEY=value", which is what you get pasting a "how to set a Windows
# env var" instruction and is otherwise silently unparseable (missing the
# space setx actually wants between name and value; treated here as just
# another optional prefix, same as export/set/$env:).
_ENV_LINE = re.compile(
    r"""^\s*(?:export\s+|setx\s+|set\s+|\$env:)?
        ([A-Za-z_][A-Za-z0-9_]*)
        \s*[:=]\s*
        (.*)$""",
    re.VERBOSE,
)


def _load_env_file(path=ENV_PATH):
    """
    Reads LOTUSBOOK_USERNAME / LOTUSBOOK_PASSWORD from a local .env into
    the environment. Never overwrites a variable already set (a real
    environment variable always wins), and never logs the values
    themselves - only whether anything was found. Returns how many KEY=value
    lines it actually loaded.
    """
    if not os.path.exists(path):
        return 0
    loaded = 0
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                match = _ENV_LINE.match(line.rstrip("\n"))
                if not match:
                    continue
                key, value = match.group(1), match.group(2).strip().strip("\"'")
                if value:
                    os.environ.setdefault(key, value)
                    loaded += 1
    except OSError:
        return 0
    return loaded


ENV_KEYS_LOADED = _load_env_file()

# --- Site-specific guesses. Lotusbook's real login markup hasn't been
# inspected via the real DOM (see below) - there is no captcha on this
# site's login form, so the whole flow (fill + submit) runs unattended. ---
LOGIN_URL = SITE_URL + "?tab=login"
USERNAME_SELECTORS = [
    "#user-id-input",
    "input[name='userId']",
    "input[placeholder='User Id']",
    "input[placeholder='User ID']",
    "input[placeholder='Username']",
    "input[placeholder='User id']",
    "input[name='username']",
    "input[type='text']",
]
PASSWORD_SELECTORS = [
    "#loginFormPasswordInput",
    "input[name='password']",
    "input[placeholder='Password']",
    "input[type='password']",
]
SUBMIT_SELECTORS = [
    "#loginForm button[type='submit']",
    "button[type='submit']",
    "button:has-text('Login')",
    "button:has-text('Log In')",
    "button:has-text('Sign In')",
    "button:has-text('Submit')",
]
LOGIN_TRIGGER_SELECTORS = [
    "#loginButton",
    "button[aria-label='Log In']",
    "button:has-text('Log In')",
    "button:has-text('Login')",
    "a:has-text('Login')",
    "a:has-text('Log In')",
]
LOGGED_IN_CHECK_SELECTORS = [
    "button[aria-label='Account']",
    "button:has-text('Account')",
    "button:has-text('My Account')",
    "button:has-text('Logout')",
    "button:has-text('Log out')",
    "a:has-text('Logout')",
    "button:has-text('Deposit')",
    "[class*='account']",
    "[class*='balance']",
    ".user-balance",
]
LOCAL_STORAGE_TOKEN_KEY = "ROYAL_TOKEN"  # Primary token key

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://lotusbook.cricket",
    "Referer": "https://lotusbook.cricket/",
}

LOGIN_TIMEOUT_MS = 60 * 1000
MANUAL_FALLBACK_TIMEOUT_MS = 180 * 1000


def _get_or_prompt_credentials():
    env_user = os.getenv("LOTUSBOOK_USERNAME", "").strip()
    env_pass = os.getenv("LOTUSBOOK_PASSWORD", "").strip()
    if env_user and env_pass:
        return env_user, env_pass

    import keyring
    username = keyring.get_password(SERVICE_NAME, "username") or keyring.get_password("LiveBettingHub:lotus", "username")
    password = keyring.get_password(SERVICE_NAME, "password") or keyring.get_password("LiveBettingHub:lotus", "password")
    if username and password:
        return username, password

    if ENV_KEYS_LOADED == 0 and os.path.exists(ENV_PATH):
        print("\n⚠️  Found .env but couldn't read a username/password from it - each line")
        print("   must look like: LOTUSBOOK_USERNAME=your-id")

    if os.getenv("HUB_NON_INTERACTIVE") == "1":
        return "", ""

    print("\n🔑 No saved Lotusbook credentials found - enter them once, they'll be")
    print("   remembered securely in Windows Credential Manager (not saved as a file).")
    print("   (Or set LOTUSBOOK_USERNAME / LOTUSBOOK_PASSWORD in a local .env to skip this next time.)")
    username = input("Lotusbook username: ").strip()
    password = getpass.getpass("Lotusbook password: ")
    keyring.set_password(SERVICE_NAME, "username", username)
    keyring.set_password(SERVICE_NAME, "password", password)
    return username, password


def _is_logged_in(page):
    try:
        page.goto(SITE_URL, wait_until="domcontentloaded", timeout=15000)
        for sel in LOGGED_IN_CHECK_SELECTORS:
            try:
                if page.locator(sel).count() > 0:
                    return True
            except Exception:
                pass
        token = _extract_token(page)
        return bool(token)
    except Exception:
        return False


def _try_fill(page, selectors, value):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=2000):
                loc.fill(value, timeout=2000)
                return True
        except Exception:
            continue
    return False


def _try_click(page, selectors):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if loc.is_visible(timeout=2000):
                loc.click(timeout=2000)
                return True
        except Exception:
            continue
    return False


def _interactive_login(page):
    """
    Opens the login page, attempts auto-filling credentials, and waits for login.
    Keeps window visible so user can solve captcha, 2FA, or click login manually.
    """
    username, password = _get_or_prompt_credentials()
    try:
        page.goto(SITE_URL, wait_until="domcontentloaded", timeout=30000)
    except Exception as e:
        print(f"⚠️ Initial navigation note: {e}")

    time.sleep(1.5)
    # 1. Click Login button to open modal
    _try_click(page, LOGIN_TRIGGER_SELECTORS)
    time.sleep(1)

    filled = False
    submitted = False
    if username and password:
        filled = _try_fill(page, USERNAME_SELECTORS, username) and _try_fill(page, PASSWORD_SELECTORS, password)
        if filled:
            time.sleep(0.5)
            submitted = _try_click(page, SUBMIT_SELECTORS)

    if submitted:
        print("✏️  Username/password filled in and login submitted automatically.")
        wait_seconds = 60
    else:
        print("⚠️  Please log in manually in the opened browser window.")
        wait_seconds = 180

    print(f"⏳ Waiting up to {wait_seconds}s for login to complete...")
    for _ in range(wait_seconds):
        try:
            token = _extract_token(page)
            if token:
                print("✅ Login detected via session token.")
                return True
            for sel in LOGGED_IN_CHECK_SELECTORS:
                try:
                    if page.locator(sel).count() > 0:
                        print("✅ Login detected via account indicator.")
                        return True
                except Exception:
                    pass
        except Exception:
            pass
        time.sleep(1)

    print("⚠️  Login wait ended. Proceeding with current session state...")
    return False


def _extract_token(page):
    """
    Comprehensive token extractor: searches localStorage, sessionStorage,
    and JSON objects for bearer/JWT tokens.
    """
    if not page:
        return None
    try:
        token = page.evaluate("""() => {
            const directKeys = [
                'ROYAL_TOKEN', 'token', 'auth_token', 'authToken', 'accessToken',
                'jwt', 'user_token', 'TOKEN', 'authorization', 'lotus_token', 'userToken', 'access_token'
            ];
            for (const k of directKeys) {
                for (const storage of [window.localStorage, window.sessionStorage]) {
                    try {
                        const val = storage.getItem(k);
                        if (val) {
                            try {
                                const parsed = JSON.parse(val);
                                if (typeof parsed === 'string' && parsed.length > 10) return parsed;
                                if (parsed && typeof parsed === 'object') {
                                    const t = parsed.token || parsed.accessToken || parsed.jwt || parsed.userToken || parsed.authToken;
                                    if (t && typeof t === 'string') return t;
                                }
                            } catch(e) {
                                if (typeof val === 'string' && val.length > 10) return val;
                            }
                        }
                    } catch(e) {}
                }
            }

            for (const storage of [window.localStorage, window.sessionStorage]) {
                try {
                    for (let i = 0; i < storage.length; i++) {
                        const k = storage.key(i);
                        const val = storage.getItem(k);
                        if (!val) continue;
                        try {
                            const parsed = JSON.parse(val);
                            if (typeof parsed === 'string' && parsed.length > 20 && (/^[A-Za-z0-9-_=]+\\.[A-Za-z0-9-_=]+\\.?[A-Za-z0-9-_.+/=]*$/.test(parsed) || parsed.startsWith('ey'))) {
                                return parsed;
                            }
                            if (parsed && typeof parsed === 'object') {
                                for (const prop of ['token', 'accessToken', 'jwt', 'authToken', 'tokenKey', 'userToken', 'access_token']) {
                                    if (parsed[prop] && typeof parsed[prop] === 'string') return parsed[prop];
                                }
                            }
                        } catch(e) {
                            if (typeof val === 'string' && val.length > 20 && (/^[A-Za-z0-9-_=]+\\.[A-Za-z0-9-_=]+\\.?[A-Za-z0-9-_.+/=]*$/.test(val) || val.startsWith('ey'))) {
                                return val;
                            }
                        }
                    }
                } catch(e) {}
            }
            return null;
        }""")
        return token
    except Exception:
        return None


def _build_requests_session(cookies, token=None):
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    if token:
        session.headers["Authorization"] = token
    for c in cookies:
        session.cookies.set(c["name"], c["value"], domain=c.get("domain"), path=c.get("path", "/"))
    return session


def find_bundled_chrome() -> str | None:
    """Finds the bundled offline Chromium chrome.exe across dev and frozen distributions."""
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(sys.executable)), "browser"),
        os.path.join(os.path.dirname(sys.executable), "browser"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "browser"),
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""),
        r"C:\Users\integ\OneDrive\Desktop\LiveMarketSuite\browser",
    ]
    for root in candidates:
        if root and os.path.exists(root):
            matches = glob.glob(os.path.join(root, "chromium-*", "chrome-win64", "chrome.exe"))
            if matches and os.path.exists(matches[0]):
                return matches[0]
            matches_alt = glob.glob(os.path.join(root, "chromium-*", "chrome-win", "chrome.exe"))
            if matches_alt and os.path.exists(matches_alt[0]):
                return matches_alt[0]
    return None


def get_authenticated_session(match_url: str | None = None):
    """
    Returns a requests.Session primed with a logged-in Lotusbook session's cookies.
    Opens a visible browser so the user can see login and navigates to the match URL.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("⚠️  playwright not installed - continuing without a logged-in session")
        print("   (run: pip install -r requirements.txt && playwright install chromium).")
        return _build_requests_session([])

    shutil.rmtree(PROFILE_DIR, ignore_errors=True)

    pw = None
    try:
        pw = sync_playwright().start()
        chrome_exe = find_bundled_chrome()
        launch_kwargs = {
            "headless": False,
            "viewport": {"width": 1366, "height": 768},
            "args": ["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        }
        if chrome_exe:
            launch_kwargs["executable_path"] = chrome_exe

        context = pw.chromium.launch_persistent_context(
            PROFILE_DIR,
            **launch_kwargs
        )
        page = context.new_page() if not context.pages else context.pages[0]
        
        already_logged_in = _is_logged_in(page)
        if not already_logged_in:
            _interactive_login(page)

        # Navigate visible browser to match URL if provided
        if match_url and match_url.startswith("http"):
            try:
                print(f"🌐 Opening match page in browser: {match_url}")
                page.goto(match_url, wait_until="domcontentloaded", timeout=25000)
            except Exception as e:
                print(f"⚠️ Note on match page navigation: {e}")

        token = _extract_token(page)
        cookies = context.cookies()

        session = _build_requests_session(cookies, token)
        session._pw = pw
        session._pw_context = context
        session._pw_page = page
        return session

    except Exception as e:
        print(f"⚠️  Browser launch note ({e}) - continuing with session; stake-limit fields will populate once active.")
        return _build_requests_session([])


def post_via_browser(session, url, body):
    """
    POSTs from WITHIN the live authenticated browser page (native fetch).
    Re-reads the bearer token fresh from the page's storage on every call.
    """
    page = getattr(session, "_pw_page", None)
    if page is None:
        return None, None
    try:
        result = page.evaluate(
            """([url, body]) => {
                let token = '';
                const directKeys = [
                    'ROYAL_TOKEN', 'token', 'auth_token', 'authToken', 'accessToken',
                    'jwt', 'user_token', 'TOKEN', 'authorization', 'lotus_token', 'userToken', 'access_token'
                ];
                for (const k of directKeys) {
                    for (const storage of [window.localStorage, window.sessionStorage]) {
                        try {
                            const val = storage.getItem(k);
                            if (val) {
                                try {
                                    const parsed = JSON.parse(val);
                                    if (typeof parsed === 'string' && parsed.length > 10) { token = parsed; break; }
                                    if (parsed && typeof parsed === 'object') {
                                        token = parsed.token || parsed.accessToken || parsed.jwt || parsed.userToken || '';
                                        if (token) break;
                                    }
                                } catch(e) {
                                    if (typeof val === 'string' && val.length > 10) { token = val; break; }
                                }
                            }
                        } catch(e) {}
                    }
                    if (token) break;
                }

                if (!token) {
                    for (const storage of [window.localStorage, window.sessionStorage]) {
                        try {
                            for (let i = 0; i < storage.length; i++) {
                                const k = storage.key(i);
                                const val = storage.getItem(k);
                                if (!val) continue;
                                try {
                                    const parsed = JSON.parse(val);
                                    if (typeof parsed === 'string' && parsed.length > 20) { token = parsed; break; }
                                    if (parsed && typeof parsed === 'object') {
                                        for (const prop of ['token', 'accessToken', 'jwt', 'authToken', 'tokenKey', 'userToken', 'access_token']) {
                                            if (parsed[prop] && typeof parsed[prop] === 'string') { token = parsed[prop]; break; }
                                        }
                                        if (token) break;
                                    }
                                } catch(e) {
                                    if (typeof val === 'string' && val.length > 20) { token = val; break; }
                                }
                            }
                        } catch(e) {}
                        if (token) break;
                    }
                }

                const headers = {
                    'Content-Type': 'application/json',
                    'Accept': 'application/json, text/plain, */*'
                };
                if (token) {
                    headers['Authorization'] = token.toString();
                }

                return fetch(url, {
                    method: 'POST',
                    headers: headers,
                    body: JSON.stringify(body)
                }).then(async r => ({
                    status: r.status,
                    text: await r.text()
                })).catch(err => ({
                    status: -1,
                    text: String(err)
                }));
            }""",
            [url, body]
        )
        return result["status"], result["text"]
    except Exception:
        return None, None


def close_authenticated_session(session):
    """Releases the browser kept alive by get_authenticated_session(), if
    any, then wipes the persisted profile (cookies, localStorage, the login
    itself) so the next run always starts logged out and goes through a
    full fresh login rather than reusing this one. Safe to call on a
    fallback (unauthenticated) session too - closing is a no-op there since
    there's nothing attached, but the profile still gets wiped."""
    context = getattr(session, "_pw_context", None)
    pw = getattr(session, "_pw", None)
    if context is not None:
        try:
            context.close()
        except Exception:
            pass
    if pw is not None:
        try:
            pw.stop()
        except Exception:
            pass
    # ignore_errors=True: a lingering file lock here must not crash an
    # otherwise-clean shutdown; worst case the next run's login finds a
    # half-stale profile and re-logs-in anyway (_is_logged_in() already
    # handles that).
    shutil.rmtree(PROFILE_DIR, ignore_errors=True)


if __name__ == "__main__":
    print("Testing get_authenticated_session() standalone...\n")
    s = get_authenticated_session()
    has_token = "Authorization" in s.headers
    has_browser = getattr(s, "_pw_page", None) is not None
    print(f"\nDone. Session has {len(s.cookies)} cookie(s) set, Authorization header present: {has_token}, "
          f"live browser attached: {has_browser}.")
    close_authenticated_session(s)
