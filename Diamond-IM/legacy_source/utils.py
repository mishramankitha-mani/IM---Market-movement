import socket
from datetime import datetime
import sys

# ============================================================================
# RECOVERED FILE — see the note at the top of session_extractor.py. Same
# recovery method: disassembled from utils.pyc inside dist/Main2.exe.
# ============================================================================


def check_expiry():
    EXPIRY_DATE = datetime(2026, 12, 31, 23, 59, 59)
    now = datetime.now()
    if now > EXPIRY_DATE:
        print("❌ This software has expired. Please contact developer.")
        sys.exit(1)


# Passed to page.evaluate() - walks the DOM's visible text nodes directly
# instead of relying on innerText, so text hidden by CSS (display:none,
# visibility:hidden, opacity:0, zero-size boxes) is excluded. Declared here
# but not referenced by any of the recovered .py files, which still call
# page.inner_text("body") - either dead code left over from an experiment, or
# a caller that didn't survive in what's on disk. Worth checking which one
# once we're back inside a running Diamond session.
VISIBLE_TEXT_JS = """
() => {
    const isVisible = (el) => {
        let cur = el;
        while (cur) {
            if (cur.nodeType !== 1) {
                cur = cur.parentNode;
                continue;
            }
            const style = window.getComputedStyle(cur);
            if (cur.hidden) return false;
            if (style.display === 'none' || style.visibility === 'hidden') return false;
            if (style.opacity === '0') return false;
            cur = cur.parentElement;
        }
        const rect = el.getBoundingClientRect();
        return (rect.width > 0 && rect.height > 0);
    };

    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    let out = [];

    while (walker.nextNode()) {
        const node = walker.currentNode;
        const parent = node.parentElement;
        if (!parent || !isVisible(parent)) continue;
        const text = node.nodeValue.replace(/\\s+/g, ' ').trim();
        if (text) out.push(text);
    }
    return out.join(' ');
}
"""


def internet_connected():
    try:
        socket.gethostbyname("google.com")
        return True
    except:
        return False
