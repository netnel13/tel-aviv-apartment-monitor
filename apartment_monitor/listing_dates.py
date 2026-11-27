"""Stable discovery dates for listing cards; independent of reruns and AI reviews."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import html


def parse_date(value):
    if not value: return None
    try: result = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError: return None
    return (result if result.tzinfo else result.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def first_found(group):
    dates = [date for row in group if (date := parse_date(dict(row).get('found_at') or dict(row).get('created_at')))]
    return min(dates) if dates else None


def listing_date(group):
    dates = [date for row in group if (date := parse_date(dict(row).get('source_published_at')))]
    if (found := first_found(group)): dates.append(found)
    return min(dates) if dates else None


def newest_listing_key(group):
    # Bulk-imported history and later reposts must not make an older listing look new.
    return listing_date(group) or datetime.min.replace(tzinfo=timezone.utc), max(row['id'] for row in group)


def found_date_html(group, *, language="en"):
    def time_tag(date):
        label = date.astimezone(ZoneInfo('Asia/Jerusalem')).strftime('%d %b %Y, %H:%M')
        if language == 'he':
            from .hebrew import format_date
            label = format_date(date)
        return f'<time datetime="{html.escape(date.isoformat(), quote=True)}">{label}</time>'
    date = first_found(group)
    found = time_tag(date) if date else ('התאריך אינו ידוע' if language == 'he' else 'date unavailable')
    title = 'מועד האיתור הראשון נשמר גם בפרסומים חוזרים. שעון ישראל.' if language == 'he' else 'First captured by the monitor. Reposts keep the earliest discovery date. Israel time.'
    now = datetime.now(timezone.utc)
    days = max(0,(now.astimezone(ZoneInfo('Asia/Jerusalem')).date()-date.astimezone(ZoneInfo('Asia/Jerusalem')).date()).days) if date else None
    age = ((' · נמצאה היום' if days == 0 else f' · נמצאה לפני {days} ימים') if language == 'he' and days is not None else '')
    found_label = 'נמצאה לראשונה:' if language == 'he' else 'Found'
    result = f'<p class="found-at" title="{title}">{found_label} {found}{age}</p>'
    # The original alert may be older than the import. Keep it distinct from discovery.
    for direct in (False,True):
        dates = [date for row in group if (dict(row).get('source') == 'yad2_feed') == direct and (date := parse_date(dict(row).get('source_published_at')))]
        if dates:
            label = ('פרסום ראשון ביד2: ' if direct else 'התראה ראשונה בטלגרם: ') if language == 'he' else ('First published on Yad2 ' if direct else 'First Telegram alert ')
            result += '<p class="source-date">' + label + time_tag(min(dates)) + '</p>'
    updates = [date for row in group if (date := parse_date(dict(row).get('yad2_updated_at')))]
    if updates:
        result += '<p class="source-date">' + ('עדכון במקור ביד2: ' if language == 'he' else 'Updated on Yad2 ') + time_tag(max(updates)) + '</p>'
    return result
