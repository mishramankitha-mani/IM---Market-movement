import re

INVALID_WORDS = {
    "over", "run", "runs", "ball", "balls", "session", "limit", "score",
    "boundary", "boundry", "boundaries", "four", "fours", "six", "sixes",
    "4s", "6s", "top", "total", "highest", "wkt", "wicket", "pship", "adv", "advance"
}

# ⭐ FIX: Regex mein [\s\.]+ add kiya gaya hai taaki extra Dots (.) aane par code crash na ho
BATSMAN_REGEX = re.compile(
    r"\b([A-Za-z][A-Za-z\.]*(?:[\s\.]+[A-Za-z][A-Za-z\.]+){1,2})[\s\.]+"
    r"runs?[\s\.]*"
    r"(?:\([^)]*\))?[\s\.]*"
    r"(?:adv)?[\s\.]*"
    r"(\d{1,3})[\s\.\-]+(\d{1,3})",
    re.IGNORECASE
)

def extract_batsmen(text):
    text = re.sub(r"\s+", " ", text)
    matches = BATSMAN_REGEX.findall(text)

    batsmen = []

    for name, ses, ret in matches:
        
        # ⭐ FIX: Naam ke shuru ya aakhiri mein lagay hue extra dots aur spaces ko clean karega
        name = name.strip(" .")
        name = re.sub(r"\s+", " ", name) 

        if len(name) < 3:
            continue
            
        # ⭐ FIX: Check karega ki naam mein koi galat word toh nahi aa gaya
        words = [w.strip(" .") for w in name.lower().split()]
        if any(w in INVALID_WORDS for w in words):
            continue

        if " " not in name:
            continue

        key = name.lower()

        if key in [b[0].lower() for b in batsmen]:
            continue

        batsmen.append((name, ses, ret))

        if len(batsmen) == 2:
            break

    if len(batsmen) == 0:
        return ("", "", "", "", "", "")

    if len(batsmen) == 1:
        return (batsmen[0][0], batsmen[0][1], batsmen[0][2], "", "", "")

    return (
        batsmen[0][0], batsmen[0][1], batsmen[0][2],
        batsmen[1][0], batsmen[1][1], batsmen[1][2]
    )