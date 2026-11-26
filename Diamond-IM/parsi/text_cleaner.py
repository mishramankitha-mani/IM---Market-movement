import re

def clean_raw_text(text, team):

    # Split into candidate blocks
    blocks = re.findall(
        r"[^\|]*?Min:\s*\d+\s*Max:\s*\S+[^\|]*",
        text,
        re.IGNORECASE
    )

    bad_patterns = [
        r"\bbhav\b",
        r"\bbhaav\b",
        r"\bboundaries\b",
        r"\bfall\b",
        r"\bwkt\b",
        rf"\b{re.escape(team.lower())}\b[\s\.\-]*2\b"
    ]

    clean_blocks = []

    for blk in blocks:
        blk_low = blk.lower()

        if any(re.search(p, blk_low) for p in bad_patterns):
            continue

        clean_blocks.append(blk)

    return " ".join(clean_blocks)
