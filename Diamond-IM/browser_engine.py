# browser_engine.py
"""
Playwright ingestion for Diamond.

Structurally different from Sky-IM/Lotus-IM: those intercept a JSON API
(`page.on("response", ...)`); Diamond has none to intercept - confirmed by
the recovered legacy_source/scraper.py, which reads `page.inner_text("body")`
directly and regexes the result. This does the same thing, polling on a
timer instead of reacting to network events, and hands each reading to a
synchronous `on_text` callback (the single-feed equivalent of Sky's
on_fancy/on_score pair).

Unlike Sky, Diamond's login has no captcha (see legacy_source/login.py: fill
two inputs, click a "login"-labelled button) - so headless is viable from a
cold start, not just once a saved session already carries it. That said, this
has not been run against a live match yet; if a real run shows the login form
or match data needs a visible window for some other reason (Sky hit exactly
that with its score feed), set HEADLESS = False in config.py.
"""

import asyncio
import logging
import os
import shutil

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright
from playwright_stealth import Stealth

from config import (
    BROWSER_PROFILE_DIR,
    HEADLESS,
    LOGIN_INPUT_TIMEOUT,
    LOGIN_PAGE_TIMEOUT,
    LOGIN_PASSWORD,
    LOGIN_USERNAME,
    MATCH_PAGE_TIMEOUT,
    SCRAPE_INTERVAL,
    SITE_URL,
)
from parsing.page_text import extract_page_text

log = logging.getLogger("diamondim.browser")

_FILLABLE_TYPES = {"text", "email", "password", "tel", ""}


LOGIN_TRIGGER_SELECTORS = [
    "button:has-text('Login')",
    "button:has-text('Log In')",
    "a:has-text('Login')",
    "a:has-text('Log In')",
    ".login-btn",
    "button[class*='login' i]",
]

LOGGED_IN_INDICATORS = [
    "button:has-text('Logout')",
    "button:has-text('Log Out')",
    "a:has-text('Logout')",
    "a:has-text('Log Out')",
    "button:has-text('My Account')",
    "button:has-text('Account')",
    "[class*='account' i]",
    "[class*='balance' i]",
    ".user-balance",
]


async def _fill_login(page) -> bool:
    """
    Fills login fields or prompts user in the visible browser window.
    Handles modal popups, Cloudflare checks, and interactive fallbacks.
    """
    # Check if already logged in
    for sel in LOGGED_IN_INDICATORS:
        try:
            if await page.locator(sel).count() > 0:
                log.info("Already logged in.")
                return True
        except Exception:
            pass

    # If login modal is not open, click the Login button
    for sel in LOGIN_TRIGGER_SELECTORS:
        try:
            btn = page.locator(sel).first
            if await btn.is_visible(timeout=1500):
                await btn.click(timeout=1500)
                await asyncio.sleep(0.8)
                break
        except Exception:
            continue

    if LOGIN_USERNAME and LOGIN_PASSWORD:
        try:
            await page.wait_for_selector("input", timeout=8000)
            inputs = await page.query_selector_all("input")
            text_inputs = []
            for el in inputs:
                input_type = (await el.get_attribute("type") or "text").lower()
                if input_type in _FILLABLE_TYPES:
                    text_inputs.append(el)

            if len(text_inputs) >= 2:
                await text_inputs[0].fill(LOGIN_USERNAME)
                await text_inputs[1].fill(LOGIN_PASSWORD)

                buttons = await page.query_selector_all("button")
                for btn in buttons:
                    txt = (await btn.inner_text()).strip().lower()
                    if "login" in txt or "sign in" in txt:
                        await btn.click()
                        break

                log.info("Credentials filled and login submitted automatically.")
        except Exception as error:
            log.warning("Auto-fill note: %s. Log in manually in the browser window.", error)
    else:
        log.info("No credentials saved - log in manually in the browser window.")

    # Wait for login or user interaction (up to 45s)
    log.info("Waiting for login detection...")
    for _ in range(45):
        for sel in LOGGED_IN_INDICATORS:
            try:
                if await page.locator(sel).count() > 0:
                    log.info("Login confirmed.")
                    return True
            except Exception:
                pass
        await asyncio.sleep(1)

    log.info("Proceeding with match navigation...")
    return False


async def _ensure_logged_in(page) -> None:
    if "login" in page.url.lower():
        log.info("Session expired - re-logging in.")
        await _fill_login(page)


# Ported from legacy launch: gets past Cloudflare/WAF.
_STEALTH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--disable-gpu",
    "--no-sandbox",
]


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
    os.makedirs(BROWSER_PROFILE_DIR, exist_ok=True)
    chrome_exe = find_bundled_chrome()
    launch_kwargs = {
        "headless": headless,
        "args": _STEALTH_ARGS,
        "viewport": {"width": 1366, "height": 768},
    }
    if chrome_exe:
        launch_kwargs["executable_path"] = chrome_exe
    else:
        launch_kwargs["channel"] = "chrome"

    try:
        return await playwright.chromium.launch_persistent_context(
            BROWSER_PROFILE_DIR,
            **launch_kwargs
        )
    except Exception as e:
        log.warning("Primary browser launch failed (%s). Retrying with default Chromium...", e)
        launch_kwargs.pop("channel", None)
        launch_kwargs.pop("executable_path", None)
        return await playwright.chromium.launch_persistent_context(
            BROWSER_PROFILE_DIR,
            **launch_kwargs
        )


async def run_browser_session(match_url: str, on_text) -> dict:
    """
    Opens the match page and polls its visible text every SCRAPE_INTERVAL
    seconds, handing each reading to `on_text` - synchronous, mutates
    MatchState only, same contract Sky's on_fancy/on_score follow.
    """
    stats = {"polls": 0, "errors": 0}

    # Wiped here, at the START of a run, rather than only relying on the
    # shutdown-time cleanup further down - the Hub's Stop button
    # force-kills the process tree (taskkill /F), which never gives a
    # process the chance to run its own cleanup code. Doing it here
    # guarantees every run starts from a clean, logged-out profile
    # regardless of how the PREVIOUS run ended (clean exit, crash, or
    # force-killed).
    shutil.rmtree(BROWSER_PROFILE_DIR, ignore_errors=True)

    # Patches the usual JS-visible automation fingerprints (navigator.webdriver,
    # missing chrome runtime object, plugin/language lists, etc.) on every page
    # this context creates. Confirmed live (2026-08-14) that the site's WAF
    # returns a 403 to plain Playwright Chromium - this targets exactly the
    # class of signal that kind of block is usually keyed on, but a WAF can
    # also key on IP reputation or request-rate, which no amount of JS-level
    # patching fixes. Worth watching whether it actually clears the block or
    # only changes what the block page looks like.
    async with Stealth().use_async(async_playwright()) as playwright:
        log.info("Opening browser profile (headless=%s, stealth=on)...", HEADLESS)
        context = await _open_profile(playwright, headless=HEADLESS)
        page = await context.new_page()

        # Setup (site load, login, match navigation) is wrapped separately
        # from the poll loop below and logged at every step: a failure here
        # used to propagate up to main.py's own handler, which logged it at
        # DEBUG (invisible at the default log level) - a stuck or failed
        # login looked identical to "nothing happening at all", with no
        # indication anything had even been attempted.
        try:
            log.info("Loading %s to check login status...", SITE_URL)
            await page.goto(SITE_URL, timeout=LOGIN_PAGE_TIMEOUT, wait_until="domcontentloaded")
            await _fill_login(page)

            log.info("Navigating to match: %s", match_url)
            await page.goto(match_url, timeout=MATCH_PAGE_TIMEOUT, wait_until="domcontentloaded")
            log.info("Match page loaded - polling every %.0fs.", SCRAPE_INTERVAL)
        except PlaywrightError:
            log.exception("Could not reach the match page")
            await context.close()
            return stats
        except Exception:
            log.exception("Unexpected error setting up the browser session")
            await context.close()
            return stats

        closed = asyncio.Event()
        page.on("close", lambda _: closed.set())
        context.on("close", lambda _: closed.set())

        try:
            while not closed.is_set():
                try:
                    await _ensure_logged_in(page)
                    raw_text = await page.inner_text("body")
                    page_text = extract_page_text(raw_text)
                    stats["polls"] += 1

                    # A tick that comes back empty says nothing about WHY on
                    # its own - it looks identical whether the page rendered
                    # nothing at all (headless/iframe/anti-bot) or rendered
                    # plenty but none of it matched extract_page_text's
                    # regexes. Logged periodically, not every poll, but often
                    # enough to catch it within a few minutes rather than
                    # needing a live debugger session next time this happens.
                    if not page_text and (stats["polls"] == 1 or stats["polls"] % 12 == 0):
                        log.warning(
                            "Poll #%d: extract_page_text found nothing usable. "
                            "raw_text=%d chars, starts: %r",
                            stats["polls"], len(raw_text), raw_text[:200],
                        )

                    # TEMP DIAGNOSTIC (task: Diamond match-odds investigation) -
                    # page_text can come back non-empty (score/fancy markets
                    # still parse fine) while the match-odds block specifically
                    # is missing. Pinpoints which of the three markers
                    # extract_page_text's odds_block regex needs is actually
                    # absent from the live DOM right now, vs. present but
                    # mis-matched. Remove once the cause is confirmed.
                    if stats["polls"] == 1 or stats["polls"] % 12 == 0:
                        lowered = raw_text.lower()
                        has_heading = "match odds" in lowered or "match_odds" in lowered
                        has_bookmaker = "bookmaker" in lowered
                        has_back_lay = "back lay" in lowered
                        if not (has_heading and has_bookmaker and has_back_lay):
                            snippet_at = lowered.find("odds")
                            log.warning(
                                "Poll #%d: match-odds block absent - "
                                "'match odds' heading=%s, 'bookmaker'=%s, 'back lay'=%s, "
                                "near 'odds': %r",
                                stats["polls"], has_heading, has_bookmaker, has_back_lay,
                                raw_text[max(0, snippet_at - 60): snippet_at + 150] if snippet_at != -1 else None,
                            )

                    try:
                        on_text(page_text)
                    except Exception:
                        log.exception("on_text callback failed")
                except PlaywrightError as error:
                    stats["errors"] += 1
                    if stats["errors"] <= 5 or stats["errors"] % 50 == 0:
                        log.warning("Poll failed (#%d): %s", stats["errors"], error)

                await asyncio.sleep(SCRAPE_INTERVAL)
            log.info("Browser closed - shutting down.")
        except asyncio.CancelledError:
            log.info("Ingestion cancelled.")
            raise
        finally:
            log.info("Feed totals - polls: %d, errors: %d", stats["polls"], stats["errors"])
            try:
                await context.close()
            except BaseException as error:  # noqa: BLE001 - teardown must not raise
                log.debug("Browser already gone during close: %s", error)

            # Wipes the persisted login (cookies, localStorage, everything
            # launch_persistent_context() remembered) so the next run always
            # starts from a clean, logged-out browser and goes through a
            # full fresh login. ignore_errors=True: a lingering file lock
            # here must not crash an otherwise-clean shutdown; worst case
            # the next run's login finds a half-stale profile and re-logs-in
            # anyway (its own-session-detection already handles that).
            shutil.rmtree(BROWSER_PROFILE_DIR, ignore_errors=True)

        return stats
