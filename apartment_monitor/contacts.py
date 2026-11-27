"""Extract stated telephone contacts; never infer contacts from listing facts."""
from functools import lru_cache
import re
import unicodedata
from urllib.parse import unquote

import phonenumbers


@lru_cache(maxsize=2048)
def phone_numbers(text: str) -> tuple[str, ...]:
    """Valid national Israeli or explicit international numbers, in source order.

    Ignore arbitrary URLs (post IDs are not contacts), but support tel: and
    WhatsApp's wa.me URLs. No external lookup or AI call is performed.
    """
    text = unicodedata.normalize('NFKC', text or '')
    text = ''.join(c for c in text if unicodedata.category(c) != 'Cf')
    text = re.sub(r'https?://(?:www\.)?wa\.me/(\+?\d+)(?:\?[^\s]*)?',
                  lambda m: '+' + m[1].lstrip('+'), text, flags=re.I)
    text = re.sub(r'\btel:([^\s<>]+)', lambda m: unquote(m[1]), text, flags=re.I)
    text = re.sub(r'https?://\S+', ' ', text)
    result = []
    for match in phonenumbers.PhoneNumberMatcher(text, 'IL', max_tries=200):
        number = match.number
        value = phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)
        if value not in result:
            result.append(value)
    return tuple(result)


def display_phone(number: str) -> str:
    parsed = phonenumbers.parse(number, None)
    style = (phonenumbers.PhoneNumberFormat.NATIONAL if parsed.country_code == 972
             else phonenumbers.PhoneNumberFormat.INTERNATIONAL)
    return phonenumbers.format_number(parsed, style)


def whatsapp_url(number: str) -> str:
    """WhatsApp click-to-chat needs the international number as digits only."""
    parsed = phonenumbers.parse(number, None)
    normalized = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    return 'https://wa.me/' + normalized.lstrip('+')
