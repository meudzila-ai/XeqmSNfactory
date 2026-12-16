"""One colour per computer, so a node is recognisable at a glance."""

# This computer. Warm orange, so it never mixes with a server colour.
LOCAL_COLOR = "#b35c00"

SERVER_PALETTE = [
    "#b0307a",
    "#7b3fbf",
    "#3f5ab8",
    "#0e7c9c",
    "#0f8b7f",
    "#8a6d3b",
    "#c2185b",
    "#6a4bd6",
]

HEX_DIGITS = "0123456789abcdef"


def normal(color):
    """The colour as "#rrggbb", or "" when it is not a colour at all."""
    text = str(color or "").strip().lower()
    if len(text) == 7 and text[0] == "#" and all(c in HEX_DIGITS for c in text[1:]):
        return text
    return ""


def shade(color, factor):
    """A lighter (factor above 1) or darker (below 1) version of a colour."""
    base = normal(color) or LOCAL_COLOR
    out = "#"
    for position in (1, 3, 5):
        value = int(base[position:position + 2], 16) * float(factor)
        out += "%02x" % max(0, min(255, int(round(value))))
    return out


def text_color_on(color):
    """White or near-black text, whichever is readable on that background."""
    base = normal(color)
    if not base:
        return "#ffffff"
    red = int(base[1:3], 16)
    green = int(base[3:5], 16)
    blue = int(base[5:7], 16)
    luminance = (0.299 * red + 0.587 * green + 0.114 * blue) / 255.0
    return "#0b1114" if luminance > 0.5 else "#ffffff"


def _seed_index(seed, count):
    """A stable pseudo-random position: the same server always starts at the"""
    total = 0
    for character in str(seed or ""):
        total = (total * 31 + ord(character)) % 97
    return total % max(1, int(count))


def unused_color(taken, seed=""):
    """A colour nobody uses yet."""
    used = set()
    for entry in taken:
        value = normal(entry)
        if value:
            used.add(value)
    for factor in (1.0, 0.6, 1.45, 0.42):
        start = _seed_index(seed, len(SERVER_PALETTE))
        for offset in range(len(SERVER_PALETTE)):
            base = SERVER_PALETTE[(start + offset) % len(SERVER_PALETTE)]
            candidate = base if factor == 1.0 else shade(base, factor)
            if candidate not in used:
                return candidate
    return shade(SERVER_PALETTE[0], 2.2)
