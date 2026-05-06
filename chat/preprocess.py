"""
Bilingual preprocessing for the Icyuzi AI Assistant.

Functions
---------
detect_language(text, hint=None) -> 'en' | 'rw'
    Cheap heuristic. If `hint` (typically the session language) is provided,
    it wins unless the new message contains strong evidence of the other
    language. Use to keep replies sticky once a user picks a language.

correct_brands(text) -> str
    Replaces common phone-brand typos ('samsng' -> 'samsung').

expand_synonyms(text) -> list[str]
    Returns a deduplicated list of synonym keywords ('kicks' -> ['shoes',
    'sneakers']) — used to widen the search space when an exact match fails.

expand_query(text, language='en') -> tuple[str, str|None]
    Returns (cleaned, corrected) where `cleaned` is lowercase + whitespace-
    normalised + brand-corrected, and `corrected` is the corrected form when
    it differs from the raw input (suitable to expose as `corrected_query`
    in the API response).

The dictionaries below are deliberately conservative — false positives in
brand correction directly mislead the user.
"""
import re

# ─── Brand typo corrections ────────────────────────────────────────────── #

BRAND_TYPOS = {
    # Samsung
    'samsng': 'samsung', 'samsun': 'samsung', 'samsg': 'samsung', 'sams ung': 'samsung',
    # Apple
    'ipone': 'iphone', 'iphon': 'iphone', 'iphne': 'iphone', 'aiphone': 'iphone',
    # Tecno / Infinix
    'tehno': 'tecno', 'techno': 'tecno',
    'infini': 'infinix', 'infinx': 'infinix', 'infenix': 'infinix',
    # Xiaomi / Redmi
    'xiomi': 'xiaomi', 'xiaom': 'xiaomi', 'xaomi': 'xiaomi',
    'redm': 'redmi',
    # Lenovo
    'lenov': 'lenovo', 'lenova': 'lenovo',
    # Adidas / Nike
    'addidas': 'adidas', 'adiddas': 'adidas',
    'niike': 'nike', 'nik': 'nike',
    # Huawei
    'huawai': 'huawei', 'hawuei': 'huawei',
    # Realme / Oppo
    'realmi': 'realme',
    'oppoo': 'oppo',
}


# ─── Synonym expansion ─────────────────────────────────────────────────── #

SYNONYMS = {
    # Footwear
    'kicks':     ['shoes', 'sneakers'],
    'trainers':  ['shoes', 'sneakers'],
    'sneaks':    ['sneakers', 'shoes'],
    'shos':      ['shoes'],
    'shoez':     ['shoes'],
    'footwear':  ['shoes'],
    'inkweto':   ['shoes'],
    # Phones
    'mobile':    ['phone', 'smartphone'],
    'handset':   ['phone', 'smartphone'],
    'cel':       ['phone'],
    'cell':      ['phone'],
    'fone':      ['phone'],
    'telefoni':  ['phone'],
    'simu':      ['phone'],
    # Computers
    'labtop':    ['laptop'],
    'laptob':    ['laptop'],
    'computr':   ['computer', 'laptop'],
    'pc':        ['laptop', 'computer'],
    'mudasobwa': ['laptop', 'computer'],
    # Clothing
    'cloths':     ['clothing', 'clothes', 'fashion'],
    'clotheing':  ['clothing'],
    'tshirt':     ['shirt', 't-shirt'],
    'tee shirt':  ['shirt', 't-shirt'],
    'imyambaro':  ['clothing', 'fashion'],
    'umwambaro':  ['clothing'],
    # Audio
    'speeker':    ['speaker'],
    'speker':     ['speaker'],
    'headfone':   ['headphone'],
    'earbuds':    ['earphone', 'headphone'],
    'earphones':  ['earphone'],
    'buds':       ['earphone', 'headphone'],
    # TV
    'tele':       ['tv', 'television'],
    'telly':      ['tv', 'television'],
    # Home
    'fridge':     ['refrigerator'],
    'cooler':     ['refrigerator', 'fridge'],
    # Beauty
    'makeups':    ['makeup', 'cosmetics'],
    'cosmetics':  ['makeup', 'beauty'],
    'skincare':   ['cream', 'lotion', 'beauty'],
    'ubwiza':     ['beauty', 'cosmetics'],
    # Bags
    'handbag':    ['bag'],
    'purse':      ['bag'],
    # Watches
    'smartwatch': ['watch'],
    'smart watch':['watch'],
    # Power
    'powerbank':  ['power bank', 'charger'],
    # Camera
    'cam':        ['camera'],
    # Food / groceries
    'imboga':     ['vegetables'],
    'ibiribwa':   ['food', 'groceries'],
    # Generic Kinyarwanda intent words → English equivalents the catalog uses
    'idahenze':   ['cheap', 'affordable', 'budget'],
    'rahisi':     ['cheap', 'affordable'],
    'byiza':      ['premium', 'best'],
}


# ─── Strong language markers ───────────────────────────────────────────── #
#
# A single high-confidence Kinyarwanda token in the message flips the
# session language to 'rw'. English markers do the reverse. Most words
# overlap or are ambiguous, so we keep the markers tight on purpose.

_RW_MARKERS = {
    'muraho', 'mwaramutse', 'mwiriwe', 'amakuru', 'urakoze', 'murakoze',
    'ndashaka', 'nshaka', 'ndifuza', 'shakisha', 'erekana', 'reba',
    'ibicuruzwa', 'iduka', 'amaduka', 'umuturage', 'mbabarira',
    'idahenze', 'rahisi', 'byiza', 'ibiciro', 'munsi', 'hejuru',
    'imyambaro', 'inkweto', 'telefoni', 'mudasobwa', 'gufasha', 'gute',
    'imboga', 'ibiribwa', 'ubwiza', 'bingana',
    "n'", "y'", "z'", "w'",  # apostrophe forms unique to Kinyarwanda
}

_EN_MARKERS = {
    'the', 'and', 'with', 'that', 'this', 'have', 'show', 'find',
    'looking', 'cheap', 'expensive', 'affordable', 'recommend', 'compare',
    'where', 'which', 'best', 'thanks', 'please', 'help',
}


# ─── API ───────────────────────────────────────────────────────────────── #

_TOKENISER = re.compile(r"[A-Za-zÀ-ſ']+")


def _tokens(text):
    return [t.lower() for t in _TOKENISER.findall(text or '')]


def detect_language(text, hint=None):
    """Return 'en' or 'rw'. `hint` (the session's current language) is
    sticky unless the new message gives strong evidence of the other.
    """
    tokens = set(_tokens(text))
    rw_hits = len(tokens & _RW_MARKERS)
    en_hits = len(tokens & _EN_MARKERS)

    # Strong signal → switch even from a sticky hint.
    if rw_hits >= 2 and rw_hits > en_hits:
        return 'rw'
    if en_hits >= 2 and en_hits > rw_hits:
        return 'en'

    # Single weak signal — only override if no hint.
    if hint in ('en', 'rw'):
        return hint
    if rw_hits > en_hits:
        return 'rw'
    if en_hits > rw_hits:
        return 'en'

    return hint or 'en'


def correct_brands(text):
    """Apply BRAND_TYPOS as whole-word case-insensitive replacements."""
    out = (text or '').lower()
    for typo, fix in BRAND_TYPOS.items():
        out = re.sub(rf'\b{re.escape(typo)}\b', fix, out, flags=re.IGNORECASE)
    return out


def expand_synonyms(text):
    """Return a deduplicated list of synonym tokens triggered by `text`."""
    lower = (text or '').lower()
    found = []

    # Multi-word entries first (preserves "smart watch" vs "smartwatch")
    for key, syns in SYNONYMS.items():
        if ' ' in key and key in lower:
            found.extend(syns)

    # Single-word entries: tokenise to avoid substring false positives
    for word in _tokens(lower):
        if word in SYNONYMS:
            found.extend(SYNONYMS[word])

    # Preserve order, de-duplicate
    seen = set()
    unique = []
    for s in found:
        if s not in seen:
            unique.append(s)
            seen.add(s)
    return unique


def expand_query(text, language='en'):
    """Normalise + brand-correct the user's text. Returns (cleaned, corrected).

    `corrected` is the corrected form ONLY when it differs from the raw
    input — caller forwards it as `corrected_query` to the frontend so the
    UI can show "Showing results for X".
    """
    raw = (text or '').strip()
    cleaned = re.sub(r'\s+', ' ', raw.lower()).strip()
    corrected = correct_brands(cleaned)
    return cleaned, (corrected if corrected != cleaned else None)
