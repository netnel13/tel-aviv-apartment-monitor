"""Presentation URLs for the same Facebook group post; stored identity is unchanged."""
from __future__ import annotations

import re
from urllib.parse import urlsplit, urlencode


def group_post(url: str):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.netloc.lower() not in {'www.facebook.com','facebook.com','m.facebook.com'}:
        return None
    match = re.fullmatch(r'/groups/([A-Za-z0-9._-]+)/(?:posts|permalink)/([A-Za-z0-9._-]+)/?', parsed.path)
    return match.groups() if match else None


def permalink_url(url: str) -> str:
    from .telegram_import import telegram_message
    message = telegram_message(url)
    if message: return 'https://web.telegram.org/k/#@' + message[0]
    identity = group_post(url)
    if identity is None:
        return url
    group, post = identity
    return f'https://www.facebook.com/groups/{group}/permalink/{post}/'


def mobile_post_url(url: str) -> str:
    from .telegram_import import telegram_message
    message = telegram_message(url)
    if message: return 'https://web.telegram.org/k/#@' + message[0]
    identity = group_post(url)
    if identity is None:
        return url
    group, post = identity
    return f'https://m.facebook.com/groups/{group}?' + urlencode({'view':'permalink','id':post})


def source_label(url):
    from .telegram_import import yad2_url, telegram_message
    if telegram_message(url): return 'Telegram'
    return 'Yad2' if yad2_url(url) else 'Facebook'


def original_url(url):
    """Keep captured external links unchanged; internal Telegram keys open the chat."""
    from .telegram_import import telegram_message
    message = telegram_message(url)
    return 'https://web.telegram.org/k/#@' + message[0] if message else url
