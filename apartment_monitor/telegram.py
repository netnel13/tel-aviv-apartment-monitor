"""Telegram notifications using the official Bot HTTP API."""
from __future__ import annotations

import json
import os
import time
from . import telemetry
from pathlib import Path
from uuid import uuid4
from .contacts import phone_numbers, whatsapp_url
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class TelegramAPIError(RuntimeError):
    def __init__(self,method,status=None,*,network=False,retry_after=None):
        self.http_status=status;self.retry_after=retry_after
        self.category=('network' if network else {401:'authentication',403:'access_denied',409:'consumer_conflict',429:'rate_limit'}.get(status,'upstream' if status and status>=500 else 'api_error'))
        super().__init__(f'Telegram {method}: {self.category}' + (f' (HTTP {status})' if status else ''))


def api_call(token: str, method: str, payload: dict | None = None) -> dict:
    if not token:raise ValueError('TELEGRAM_BOT_TOKEN is not configured')
    request=Request(f'https://api.telegram.org/bot{token}/{method}',
        data=json.dumps(payload or {}).encode('utf-8'),
        headers={'Content-Type':'application/json; charset=utf-8'},method='POST')
    started=time.monotonic()
    try:
        try:
            with urlopen(request,timeout=max(15,(payload or {}).get('timeout',0)+10)) as response:
                result=json.load(response)
        except HTTPError as exc:
            retry=None
            if exc.code==429:
                try:retry=int(json.load(exc).get('parameters',{}).get('retry_after',0)) or None
                except (ValueError,TypeError,OSError):pass
            raise TelegramAPIError(method,exc.code,retry_after=retry) from None
        except (URLError,TimeoutError,ConnectionError) as exc:
            raise TelegramAPIError(method,network=True) from None
        if not result.get('ok'):
            raise TelegramAPIError(method,result.get('error_code'),retry_after=result.get('parameters',{}).get('retry_after'))
    except TelegramAPIError as exc:
        telemetry.error('telegram_api_error',exc,method=method,elapsed_seconds=round(time.monotonic()-started,3))
        raise
    if method!='getUpdates':
        telemetry.event('telegram_api_completed',method=method,status='ok',elapsed_seconds=round(time.monotonic()-started,3))
    return result


def send_message(message: str, token: str | None = None, chat_id: str | None = None, *, reply_markup: dict | None = None) -> None:
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat_id):
        raise ValueError("Configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
    api_call(token, "sendMessage", {
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": True,
        **({"reply_markup": reply_markup} if reply_markup else {}),
    })


def send_photo(photo_url: str, caption: str, token: str | None = None,
               chat_id: str | None = None, *, reply_markup: dict | None = None) -> None:
    """Send a captured photo with the listing details as its caption."""
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat_id):
        raise ValueError("Configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
    if len(caption) > 1024:
        raise ValueError("Telegram photo caption exceeds 1024 characters")
    api_call(token, "sendPhoto", {
        "chat_id": chat_id,
        "photo": photo_url,
        "caption": caption,
        **({"reply_markup": reply_markup} if reply_markup else {}),
    })


def send_document(path: Path, caption: str = "", token: str | None = None,
                  chat_id: str | None = None) -> None:
    """Deliver a local HTML report as a Telegram document."""
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat_id):
        raise ValueError("Configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
    boundary = f"apartment-monitor-{uuid4().hex}"
    body = bytearray()
    for name, value in (("chat_id", chat_id), ("caption", caption)):
        body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n".encode())
        body.extend(value.encode("utf-8"))
        body.extend(b"\r\n")
    body.extend(f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"report.html\"\r\nContent-Type: text/html\r\n\r\n".encode())
    body.extend(path.read_bytes())
    body.extend(f"\r\n--{boundary}--\r\n".encode())
    request = Request(f"https://api.telegram.org/bot{token}/sendDocument",
                      data=bytes(body), method="POST",
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urlopen(request, timeout=30) as response:
            result = json.load(response)
    except HTTPError as exc:
        raise RuntimeError(f"Telegram API returned HTTP {exc.code} (sendDocument)") from None
    except (URLError, TimeoutError) as exc:
        raise RuntimeError(f"Telegram network error (sendDocument): {type(exc).__name__}") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API rejected sendDocument: {result.get('description', 'unknown error')}")


def find_private_chat_id(token: str | None = None) -> str | None:
    token = token or os.environ.get("TELEGRAM_BOT_TOKEN", "")
    result = api_call(token, "getUpdates", {"limit": 100, "timeout": 0})
    for update in reversed(result.get("result", [])):
        message = update.get("message") or update.get("edited_message") or {}
        chat = message.get("chat", {})
        if chat.get("type") == "private":
            return str(chat["id"])
    return None


def hebrew_value(value, fallback='לא צוין', *, translations=None):
    """Use saved Hebrew presentation; never invent a translation or call AI here."""
    import re
    from .hebrew import label,load_translations,LABELS
    text=str(value or '').strip()
    if not text:return fallback
    translations=load_translations() if translations is None else translations
    text=translations.get(text,label(text))
    if re.search('[א-ת]',text) or not re.search('[A-Za-z]',text):return text
    for source,translated in LABELS.items():
        if source.casefold()==text.casefold():return translated
    return fallback


def render_listing(row, review=None, *, heading=None, check_note=None) -> str:
    from .hebrew import load_translations
    translations=load_translations()
    def short(value, limit):
        text=' '.join(str(value or '').split())
        return text if len(text)<=limit else text[:limit-1].rstrip()+'…'
    def he(value,fallback='לא צוין'):
        return hebrew_value(value,fallback,translations=translations)
    def fee(amount,detail):
        if amount is not None:return f'₪{amount:,} לחודש'
        return short(he(detail,'יש לבדוק פירוט במקור') if detail else 'לא צוין',70)
    tags=set(json.loads(review['tags_json'] or '[]')) if review is not None else set()
    features={'balcony':'מרפסת','safe_room':'ממ״ד','parking':'חניה','elevator':'מעלית',
              'furnished':'מרוהטת','garden':'גינה','roof_terrace':'מרפסת גג','storage':'מחסן',
              'air_conditioning':'מיזוג','renovated':'משופצת','accessible':'נגישה'}
    place=[]
    if review is not None and review['city']:place.append(short(he(review['city'],'העיר לא צוינה'),45))
    area=review['neighborhood'] if review is not None else row['neighborhood']
    if area and area not in {'Unknown','Other'}:place.append(short(he(area,'האזור לא צוין'),45))
    if review is not None and review['location_detail']:
        location=he(review['location_detail'],'')
        if not location:
            from .properties import _location
            location=he(_location(row['raw_text']),'יש לבדוק כתובת במקור')
        place.append(short(location,100))
    price_value=review['price_ils'] if review is not None else row['price_ils']
    rooms_value=review['rooms'] if review is not None else row['rooms']
    price=f'₪{price_value:,}' if price_value is not None else 'מחיר לא צוין'
    rooms=f'{rooms_value:g} חדרים' if rooms_value is not None else 'מספר חדרים לא צוין'
    verdict=review['verdict'] if review is not None else 'match'
    title={'match':'🏠 דירה מתאימה לחיפוש','stretch':'✨ דירה בחריגה מוצדקת מהתקציב',
           'possible':'🔎 דירה שכדאי לבדוק','reject':'דירה שאינה מתאימה לחיפוש'}.get(verdict,'מודעת דירה')
    lines=[heading or title,f"📍 {' · '.join(place) if place else 'המיקום לא צוין'}",f'💰 {price} לחודש · {rooms}']
    if review is not None:
        lines.extend([f"📅 כניסה: {short(he(review['entry_date']),80)}",
                      f"🏛 ארנונה: {fee(review['arnona_monthly_ils'],review['arnona_detail'])}",
                      f"🏢 ועד בית: {fee(review['vaad_monthly_ils'],review['vaad_detail'])}",
                      '🐾 בעלי חיים: '+('מותר' if 'pets_allowed' in tags else 'אסור' if 'pets_not_allowed' in tags else 'לא צוין')])
    amenities=[name for tag,name in features.items() if tag in tags]
    if amenities:lines.append('✨ מאפיינים: '+', '.join(amenities))
    broker=review['broker'] if review is not None else row['broker_status']
    lines.append('🏷 תיווך: '+{'yes':'כן','no':'ללא תיווך'}.get(broker,'לא צוין'))
    numbers=phone_numbers(row['raw_text'] if 'raw_text' in row.keys() else '')
    if numbers:lines.append('💬 וואטסאפ: '+' · '.join(whatsapp_url(n) for n in numbers))
    from .listing_status import status
    info=status(dict(row))
    lines.append('סומנה כלא זמינה במקור' if info['availability']=='unavailable' else 'הזמינות טרם אומתה')
    if info['last_seen_at']:
        from .listing_dates import parse_date
        from .hebrew import format_date
        lines.append('נצפתה לאחרונה: '+format_date(parse_date(info['last_seen_at'])))
    if check_note:lines.append('🔄 '+check_note)
    from .post_links import original_url
    link='🔗 '+original_url(row['post_url']) if row['post_url'] else 'קישור למקור אינו זמין'
    footer=f"{link}\n📚 מודעה שמורה #{row['id']}"
    summary=short(he(review['fit_summary'],''),350) if review is not None else ''
    if summary:
        space=1024-len('\n'.join(lines))-len(footer)-len('\n💡 \n')
        if space>20:lines.append('💡 '+short(summary,min(350,space)))
    return '\n'.join(lines)+'\n'+footer
