# browser_engine.py
"""
Playwright ingestion.

Opens a real browser, lets you log in by hand, then forwards every intercepted
fancy-markets / scorecard response to the supplied callbacks. Callbacks are
plain synchronous functions that only mutate MatchState - no disk work happens
on this path, so a slow write can never back-pressure the feed.

Phase 2 note: once this pipeline is proven, the same callbacks can be driven by
an httpx poller reusing the cookies saved to browser_session.json, with the
browser kept only for login and as a watchdog.
"""

import asyncio
import logging
import os
import shutil

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from config import (
    BROWSER_PROFILE_DIR,
    ENV_KEYS_LOADED,
    ENV_PATH,
    FANCY_URL_MARKER,
    HEADLESS_WHEN_LOGGED_IN,
    LOGIN_CAPTCHA_SELECTOR,
    LOGIN_PASSWORD,
    LOGIN_PASSWORD_SELECTOR,
    LOGIN_USERNAME,
    LOGIN_USERNAME_SELECTOR,
    LOGIN_BUTTON_SELECTOR,
    LOGIN_CHECK_TIMEOUT,
    LOGIN_PAGE_TIMEOUT,
    LOGIN_TIMEOUT_SECONDS,
    LOGIN_URL,
    MATCH_ODDS_URL_MARKER,
    SCORE_URL_MARKERS,
    STORAGE_STATE_FILE,
)

log = logging.getLogger("skyim.browser")


async def _prefill_credentials(page) -> bool:
    """
    Types the username and password so only the captcha is left to you.

    The captcha is not solved here by design: it is a control that exists to
    require a person at login, and reading it automatically would defeat that.
    Combined with the saved session, you are typing four digits rarely rather
    than a full login every run.

    Every failure here is reported. Silently doing nothing is what made this
    look like it had never been wired up at all.
    """
    if not (LOGIN_USERNAME and LOGIN_PASSWORD):
        if ENV_KEYS_LOADED == 0 and os.path.exists(ENV_PATH):
            log.warning(
                "Found .env but could not read any KEY=value lines from it, so "
                "the login was not filled in. Each line must look exactly like:"
                "\n    SKYIM_USERNAME=your-id"
                "\n    SKYIM_PASSWORD=your-password"
                "\n  See .env.example. Logging in by hand this run."
            )
        else:
            log.info("No saved credentials - log in by hand "
                     "(set them in .env to have this typed for you).")
        return False

    try:
        # The site is a single-page app: the form is built by JavaScript after
        # domcontentloaded, so filling immediately found nothing to fill.
        await page.wait_for_selector(LOGIN_USERNAME_SELECTOR, state="visible", timeout=20_000)
        await page.fill(LOGIN_USERNAME_SELECTOR, LOGIN_USERNAME)
        await page.fill(LOGIN_PASSWORD_SELECTOR, LOGIN_PASSWORD)
        # Park the cursor on the captcha box so you can type straight away.
        await page.focus(LOGIN_CAPTCHA_SELECTOR)
    except PlaywrightError as error:
        log.warning("Could not fill the login form (%s). Log in by hand this run.",
                    str(error).splitlines()[0])
        return False

    log.info("Username and password filled - type the 4-digit code and press Login.")
    return True


async def _wait_for_login(page, timeout: int, expect_logged_out: bool = False) -> bool:
    """
    Waits for the header login button to disappear, which marks a real login.

    `expect_logged_out=True` when the caller already established there is no
    session. In that case the button MUST be seen before its absence counts,
    because on a page that has not finished rendering the button is missing
    too - and accepting that returned "logged in" the instant the window
    opened, before anything had been typed. The run then went headless with no
    session and simply sat there.
    """
    selector_ever_seen = False

    for _ in range(timeout):
        try:
            count = await page.locator(LOGIN_BUTTON_SELECTOR).count()
        except PlaywrightError as error:
            log.debug("Login probe failed (page may be navigating): %s", error)
            await asyncio.sleep(1)
            continue

        if count:
            selector_ever_seen = True
        elif selector_ever_seen:
            return True
        elif not expect_logged_out:
            # Caller had no prior verdict, so a missing button may genuinely
            # mean a live session. Confirm the page rendered before accepting.
            await asyncio.sleep(2)
            if await page.locator(LOGIN_BUTTON_SELECTOR).count() == 0:
                log.info("No login button present - assuming an existing session.")
                return True

        await asyncio.sleep(1)

    if expect_logged_out and not selector_ever_seen:
        log.error(
            "The login form never appeared within %ds, so the login could not "
            "be completed. The page may not be loading, or %r may be out of "
            "date (see config.LOGIN_BUTTON_SELECTOR).",
            timeout, LOGIN_BUTTON_SELECTOR,
        )
    else:
        log.error(
            "Login not detected within %ds. If you are actually logged in, the "
            "selector %r may be out of date (see config.LOGIN_BUTTON_SELECTOR).",
            timeout, LOGIN_BUTTON_SELECTOR,
        )
    return False


async def _is_logged_in(page) -> bool:
    """
    True only when the page has genuinely rendered AND shows no login button.

    Every uncertain case answers False - "a login is needed" - because the two
    ways of being wrong are not equal. Wrongly opening a window costs one click;
    wrongly assuming a session means the run continues headless with no auth,
    no window ever appears, and the board sits empty with nothing to explain it.
    That is exactly how this got stuck.
    """
    try:
        await page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=LOGIN_PAGE_TIMEOUT)
    except PlaywrightError as error:
        log.warning("Could not load %s to check the session (%s) - will ask for a login.",
                    LOGIN_URL, str(error).splitlines()[0])
        return False

    # The login button is rendered by JavaScript, so its absence proves nothing
    # until the app has actually drawn itself.
    try:
        await page.wait_for_selector(LOGIN_BUTTON_SELECTOR, state="visible",
                                     timeout=LOGIN_CHECK_TIMEOUT)
        return False                      # button is there: logged out
    except PlaywrightError:
        pass

    # No button. Confirm the page is a real rendered page before reading that
    # as a live session - a blank or half-loaded page has no button either.
    try:
        rendered = await page.evaluate(
            "() => document.readyState === 'complete'"
            " && (document.body?.innerText || '').trim().length > 200"
        )
    except PlaywrightError:
        rendered = False

    if not rendered:
        log.warning("Page did not finish rendering, so the session could not be "
                    "confirmed - will ask for a login.")
        return False

    return True


def find_bundled_chrome() -> str | None:
    import glob
    import sys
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


async def _open_profile(playwright, headless: bool):
    """Chromium on the persistent profile, so a login survives restarts."""
    os.makedirs(BROWSER_PROFILE_DIR, exist_ok=True)
    chrome_exe = find_bundled_chrome()
    launch_kwargs = {"headless": headless}
    if chrome_exe:
        launch_kwargs["executable_path"] = chrome_exe
    try:
        return await playwright.chromium.launch_persistent_context(
            BROWSER_PROFILE_DIR, **launch_kwargs
        )
    except Exception as e:
        log.warning("Primary browser launch note (%s). Retrying with default Chromium...", e)
        launch_kwargs.pop("executable_path", None)
        return await playwright.chromium.launch_persistent_context(
            BROWSER_PROFILE_DIR, **launch_kwargs
        )


async def run_browser_session(match_url: str, on_fancy, on_score, on_match_odds,
                               storage_state_path: str = STORAGE_STATE_FILE):
    # Wiped here, at the START of a run, rather than only relying on the
    # shutdown-time cleanup at the end of this function - the Hub's Stop
    # button force-kills the process tree (taskkill /F), which never gives
    # a process the chance to run its own cleanup code. Doing it here
    # guarantees every run starts from a clean, logged-out profile
    # regardless of how the PREVIOUS run ended (clean exit, crash, or
    # force-killed).
    shutil.rmtree(BROWSER_PROFILE_DIR, ignore_errors=True)

    async with async_playwright() as playwright:
        # Try headless first. If the saved profile is still authenticated there
        # is nothing to type, so no window ever has to appear - a window is
        # opened only when the captcha genuinely needs a person.
        headless = HEADLESS_WHEN_LOGGED_IN
        context = await _open_profile(playwright, headless=headless)
        page = await context.new_page()

        if headless and not await _is_logged_in(page):
            log.info("Saved session has expired - opening a window to log in.")
            await context.close()

            context = await _open_profile(playwright, headless=False)
            page = await context.new_page()
            await page.goto(LOGIN_URL, wait_until="domcontentloaded")
            await _prefill_credentials(page)

            log.info("Waiting up to %ds for you to enter the code and log in...",
                     LOGIN_TIMEOUT_SECONDS)
            if not await _wait_for_login(page, LOGIN_TIMEOUT_SECONDS, expect_logged_out=True):
                await context.close()
                return {"fancy": 0, "score": 0, "match_odds": 0, "errors": 0}

            # Back to headless now that the profile carries the session.
            log.info("Logged in - the profile is saved, going headless.")
            await context.close()
            context = await _open_profile(playwright, headless=True)
            page = await context.new_page()
        elif not headless:
            await page.goto(LOGIN_URL, wait_until="domcontentloaded")
            await _prefill_credentials(page)
            if not await _wait_for_login(page, LOGIN_TIMEOUT_SECONDS):
                await context.close()
                return {"fancy": 0, "score": 0, "match_odds": 0, "errors": 0}
        else:
            log.info("Saved session is still valid - running headless, no window needed.")

        stats = {"fancy": 0, "score": 0, "match_odds": 0, "errors": 0}

        async def handle_response(response):
            url = response.url
            is_fancy = FANCY_URL_MARKER in url
            is_score = any(marker in url for marker in SCORE_URL_MARKERS)
            is_match_odds = MATCH_ODDS_URL_MARKER in url
            if not (is_fancy or is_score or is_match_odds):
                return

            try:
                data = await response.json()
            except Exception as error:
                # Bodies can be gone by the time we ask, or not be JSON at all.
                # This used to be swallowed entirely, which made a broken feed
                # indistinguishable from a quiet one.
                stats["errors"] += 1
                kind = "fancy" if is_fancy else ("score" if is_score else "match_odds")
                if stats["errors"] <= 5 or stats["errors"] % 50 == 0:
                    log.warning("Could not read %s response (#%d): %s",
                                kind, stats["errors"], error)
                return

            try:
                if is_fancy:
                    stats["fancy"] += 1
                    on_fancy(data)
                elif is_score:
                    stats["score"] += 1
                    on_score(data)
                else:
                    stats["match_odds"] += 1
                    on_match_odds(data)
            except Exception:
                log.exception("Callback failed for %s", url)

        page.on("response", handle_response)

        # Kept for anything that still reads the old JSON; the profile is now
        # what actually carries the session between runs.
        try:
            await context.storage_state(path=storage_state_path)
        except PlaywrightError as error:
            log.debug("Could not write storage state: %s", error)

        log.info("Navigating to match: %s", match_url)
        await page.goto(match_url, wait_until="domcontentloaded")

        closed = asyncio.Event()
        page.on("close", lambda _: closed.set())
        context.on("close", lambda _: closed.set())

        try:
            while not closed.is_set():
                await asyncio.sleep(0.5)
            log.info("Browser closed - shutting down.")
        except asyncio.CancelledError:
            log.info("Ingestion cancelled.")
            raise
        finally:
            log.info("Feed totals - fancy: %d, score: %d, match_odds: %d, unreadable: %d",
                     stats["fancy"], stats["score"], stats["match_odds"], stats["errors"])
            # On Ctrl-C the driver subprocess dies first, so this close talks to
            # a pipe that is already gone. Playwright surfaces that as a bare
            # Exception ("Connection closed while reading from the driver"),
            # not a PlaywrightError, so a narrow except let it escape and print
            # a traceback after the run had already shut down cleanly.
            try:
                await context.close()
            except BaseException as error:  # noqa: BLE001 - teardown must not raise
                log.debug("Browser already gone during close: %s", error)

            # Wipes the persisted login (cookies, localStorage, everything
            # launch_persistent_context() remembered) so the next run always
            # starts from a clean, logged-out browser and goes through a
            # full fresh login - by request, not an accident of the
            # scorecard-feed headless workaround above. ignore_errors=True:
            # a lingering file lock here must not crash an otherwise-clean
            # shutdown; worst case the next run's login finds a half-stale
            # profile and re-logs-in anyway.
            shutil.rmtree(BROWSER_PROFILE_DIR, ignore_errors=True)

        return stats
