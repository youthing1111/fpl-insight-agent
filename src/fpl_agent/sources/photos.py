"""Training photos (M6, POC scope): what clubs publish about each photo, as text.

Spike (2026-12-05): gallery photos are mostly loaded client-side (Chelsea, Spurs; Arsenal's
page HTML holds only the cover), and qwen2.5vl:7b read a shirt number we couldn't verify
(a number the roster couldn't confirm). So a vision model can't yet say who trained. What pages
do publish is text about the photos:

- figure captions ("<Player A> and <Player B> on the way to training", Man City);
- photo-agency file names that are captions ("<place>-england-dec-4-<player>-during-a-
  training-session-at-<ground>", Arsenal/Getty), from the page's own lead
  image (`og:image`) only.

Those become "Photo: ..." lines appended to a training gallery's text, so "who trained"
is answered from what the club published, cited like any excerpt. Vision stays off until
it can be verified against the roster's shirt numbers (architecture rule 5: image evidence
never sets a status).
"""

import html
import re

GALLERY = re.compile(r"\b(gallery|galleries|in pictures|snaps|photos?)\b", re.I)
TRAINING = re.compile(r"\btrain(ing|s|ed)?\b|\bsession\b|\bset for\b|\bready for\b", re.I)
_IMG = re.compile(r"(https?://[^\"'\s\\)]+?)/([^/\"'\s\\)]+)\.(?:jpe?g|webp|png)", re.I)
# Shop images sit on the same pages (kit and training-top product shots, Chelsea's carousel).
_SHOP_PATH = re.compile(r"merch|shop|store|product|carousel|app.?assets", re.I)
_PRODUCT = re.compile(
    r"\b(nike|adidas|puma|kids|infants|tracksuit|jacket|hoodie|jumper|scarf|stadium shirt|"
    r"replica|womens|unisex)\b",
    re.I,
)
_LEAD = re.compile(r'<meta[^>]+(?:og:image|twitter:image)[^>]+content="([^"]+)"', re.I)
_CAPTION = re.compile(r"<figcaption[^>]*>(.*?)</figcaption>", re.S | re.I)
MIN_WORDS = 6  # a file name shorter than this is an id ("AM011011"), not a caption


def is_training_gallery(title: str, url: str = "") -> bool:
    text = f"{title} {url.replace('-', ' ')}"
    return bool(GALLERY.search(text) and TRAINING.search(text))


def _slug_caption(name: str) -> str | None:
    """A photo-agency file name read as a caption, or None."""
    name = re.sub(r"^[0-9a-f]{8,}[-_]", "", name)  # a content-hash prefix
    words = [w for w in re.split(r"[-_]+", name) if w]
    if len(words) < MIN_WORDS or not any(w.isalpha() and len(w) > 2 for w in words):
        return None
    if re.fullmatch(r"(gettyimages|img|dsc|photo|image)\d*", words[0], re.I):
        return None
    return " ".join(words)


def photo_captions(page_html: str) -> list[str]:
    """Captions of the photos on a page, deduplicated, in page order."""
    out: list[str] = []
    for raw in _CAPTION.findall(page_html):
        text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()
        text = re.sub(r"^\d+\s+", "", text)  # a gallery counter ("1 BIT CHILLY? ...")
        if len(text.split()) >= 3:
            out.append(text)
    # File-name captions only from the page's own lead image: every page also shows other
    # articles' photos (an Arsenal gallery carried the next gallery's "dec 4" cover).
    lead = " ".join(_LEAD.findall(page_html))
    for path, name in _IMG.findall(html.unescape(lead)):
        if _SHOP_PATH.search(path):
            continue
        cap = _slug_caption(name)
        if cap and re.search(r"train|session", cap, re.I) and not _PRODUCT.search(cap):
            out.append(cap)
    seen: set[str] = set()
    return [c for c in out if not (c.lower() in seen or seen.add(c.lower()))]


def photo_lines(page_html: str) -> str:
    """The captions as text lines to append to the gallery's article text."""
    return "\n".join(f"Photo: {c}" for c in photo_captions(page_html))
