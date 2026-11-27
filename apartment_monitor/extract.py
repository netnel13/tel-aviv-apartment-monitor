"""Conservative, explainable Hebrew/English listing extraction."""
from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata

MAX_RENT = 7500
MIN_ROOMS = 2.0
NEIGHBORHOODS = ("Lev HaIr", "Old North", "New North", "Florentin")

_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d{4,5}|\d{1,2}(?:[.,]\d)?\s*[kK])"
_CURRENCY = r'(?:₪|ש[\s"״\']*ח|שקלים?|שקל|nis|ils)'
_PRICE_PATTERNS = [
    re.compile(rf"(?:מחיר|שכירות|שכר\s+דירה|rent)\s*[:\-]?\s*₪?\s*({_NUM})", re.I),
    re.compile(rf"₪\s*({_NUM})", re.I),
    re.compile(rf"({_NUM})\s*{_CURRENCY}", re.I),
]
_ROOMS_PATTERNS = [
    re.compile(r"(?<!\d)(\d{1,2}(?:[.,]\d)?)(?:\s*(וחצי))?\s*(?:חדרים|חדר|חד[׳']?|rooms?|rm)\b", re.I),
    re.compile(r"(?:חדרים|rooms?)\s*[:\-]?\s*(\d{1,2}(?:[.,]\d)?)", re.I),
]
_AREAS = {
    "Lev HaIr": [r"לב\s+העיר", r"לב\s+תל\s*אביב", r"lev\s+ha[ '\-]?ir", r"lev\s+hair"],
    "Old North": [r"ה?צפון\s+ה?ישן", r"old\s+north"],
    "New North": [r"ה?צפון\s+ה?חדש", r"new\s+north"],
    "Florentin": [r"פלורנטין", r"florentin"],
}
_NO_BROKER = [
    r"ללא\s+תיווך", r"בלי\s+תיווך", r"ללא\s+דמי\s+תיווך",
    r"ישירות\s+מבעל(?:י)?\s+הדירה", r"מתווכים?\s+לא\s+לפנות",
    r"no\s+brokers?", r"no\s+(?:brokerage|agent\s+fee)",
    r"direct\s+from\s+(?:the\s+)?owner",
]
_YES_BROKER = [
    r"בתיווך", r"דמי\s+תיווך", r"משרד\s+תיווך", r"מתווכ(?:ת|ים|ות)?",
    r"broker\s+fee", r"through\s+(?:an?\s+)?agent", r"brokerage\s+fee",
]
_WANTED = re.compile(
    r"(?:^|\n)\s*(?:מחפש(?:ת|ים|ות)?\s+(?:דירה|דירת)|דרוש(?:ה|ים|ות)?\s+(?:דירה|דירת)|looking\s+for\s+(?:an?\s+)?(?:apartment|flat))",
    re.I,
)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[\u200e\u200f\u202a-\u202e]", "", text)
    return " ".join(text.lower().split())


def _price_number(value: str) -> int | None:
    value = re.sub(r"\s", "", value).lower()
    try:
        if value.endswith("k"):
            amount = round(float(value[:-1].replace(",", ".")) * 1000)
        else:
            amount = int(value.replace(",", ""))
    except ValueError:
        return None
    return amount if 1000 <= amount <= 50000 else None


def parse_price(text: str) -> int | None:
    for pattern in _PRICE_PATTERNS:
        for match in pattern.finditer(text):
            price = _price_number(match.group(1))
            if price is not None:
                return price
    return None


def parse_rooms(text: str) -> float | None:
    for pattern in _ROOMS_PATTERNS:
        match = pattern.search(text)
        if match:
            rooms = float(match.group(1).replace(",", "."))
            if match.lastindex and match.lastindex >= 2 and match.group(2):
                rooms += 0.5
            return rooms if 0.5 <= rooms <= 12 else None
    return None


def parse_neighborhood(text: str) -> str | None:
    matches = {
        name for name, expressions in _AREAS.items()
        if any(re.search(expression, text, re.I) for expression in expressions)
    }
    # Don't guess if multiple different areas are mentioned.
    return next(iter(matches)) if len(matches) == 1 else None


def parse_broker_status(text: str) -> str:
    # Treat contradictory indicators as unknown rather than alerting.
    negatives = any(re.search(p, text, re.I) for p in _NO_BROKER)
    reduced = text
    for p in _NO_BROKER:
        reduced = re.sub(p, " ", reduced, flags=re.I)
    positives = any(re.search(p, reduced, re.I) for p in _YES_BROKER)
    if negatives and not positives:
        return "no"
    if positives and not negatives:
        return "yes"
    return "unknown"


@dataclass(frozen=True)
class ParsedListing:
    price_ils: int | None
    rooms: float | None
    neighborhood: str | None
    broker_status: str  # no, yes, unknown
    is_match: bool
    reasons: tuple[str, ...]


def extract_listing(text: str) -> ParsedListing:
    normalized = unicodedata.normalize("NFKC", text)
    normalized = re.sub(r"[\u200e\u200f\u202a-\u202e]", "", normalized)
    price = parse_price(normalized)
    rooms = parse_rooms(normalized)
    area = parse_neighborhood(normalized)
    broker = parse_broker_status(normalized)
    reasons: list[str] = []
    if _WANTED.search(normalized):
        reasons.append("wanted post, not an apartment offer")
    if price is None:
        reasons.append("price unknown")
    elif price > MAX_RENT:
        reasons.append(f"rent above ₪{MAX_RENT}")
    if rooms is None:
        reasons.append("rooms unknown")
    elif rooms < MIN_ROOMS:
        reasons.append(f"fewer than {MIN_ROOMS:g} rooms")
    if area not in NEIGHBORHOODS:
        reasons.append("neighborhood unknown or outside target areas")
    return ParsedListing(price, rooms, area, broker, not reasons, tuple(reasons))
