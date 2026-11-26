from config import SITE_URL

async def login(page, username, password):
    print("Opening login page...")
    try:
        # timeout=0 ka matlab infinite wait, site chahe 2 minute le, crash nahi hoga
        await page.goto(SITE_URL, timeout=0, wait_until="domcontentloaded")

        await page.wait_for_selector("input", timeout=60000)

        inputs = await page.query_selector_all("input")

        # Username seedha GUI se aayega
        if len(inputs) > 0:
            await inputs[0].fill(str(username))

        # Password seedha GUI se aayega
        if len(inputs) > 1:
            await inputs[1].fill(str(password))

        # Click Login button
        buttons = await page.query_selector_all("button")

        for btn in buttons:
            txt = await btn.inner_text()
            if "login" in txt.lower():
                await btn.click()
                break

        await page.wait_for_load_state("domcontentloaded", timeout=60000)

        print("LOGIN SUCCESS ✅")
        
    except Exception as e:
        print("Login Loading Error (Internet Slow?):", e)


async def ensure_logged_in(page, username, password):
    if "login" in page.url.lower():
        print("Session expired → Re-login")
        await login(page, username, password)