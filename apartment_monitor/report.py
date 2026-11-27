"""Render the latest Codex decisions into a reusable local HTML template."""
from __future__ import annotations

from datetime import datetime, timezone
from difflib import SequenceMatcher
import html
import json
import os
from pathlib import Path
import re
from string import Template
import unicodedata
from uuid import uuid4
from .properties import photo_key
from .post_links import permalink_url
from .listing_dates import newest_listing_key, found_date_html


TEMPLATE_PATH = Path(__file__).resolve().parent.parent / "templates" / "report-readable.html"
CLASSIC_TEMPLATE_PATH = TEMPLATE_PATH.with_name("report.html")
TAG_NAMES = {
    "balcony": "Balcony", "pets_allowed": "Pets welcome",
    "pets_not_allowed": "No pets", "safe_room": "Safe room",
    "parking": "Parking", "elevator": "Elevator", "furnished": "Furnished",
    "garden": "Garden", "roof_terrace": "Roof terrace", "storage": "Storage",
    "air_conditioning": "Air conditioning", "renovated": "Renovated",
    "immediate_entry": "Available now", "accessible": "Accessible",
}
QUALITY_NAMES = {"strong": "Strong fit", "fair": "Fair fit",
                 "uncertain": "Needs checking", "weak": "Weak fit"}


def _canonical_text(value: str) -> str:
    return re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", value).casefold())


def _same_property(a, b) -> bool:
    if ('property_id' in a.keys() and 'property_id' in b.keys()
            and a['property_id'] is not None and b['property_id'] is not None):
        return a['property_id'] == b['property_id']
    first, second = _canonical_text(a["raw_text"]), _canonical_text(b["raw_text"])
    if first == second and len(first) >= 30:
        return True
    if min(len(first), len(second)) < 100:
        return False
    if any(a[field] is None or a[field] != b[field]
           for field in ("price_ils", "rooms", "neighborhood")):
        return False
    return SequenceMatcher(None, first, second, autojunk=False).ratio() >= .92


def _group_rows(rows) -> list[list]:
    groups: list[list] = []
    for row in rows:
        group = next((group for group in groups if _same_property(row, group[0])), None)
        if group is None:
            groups.append([row])
        else:
            group.append(row)
    for group in groups:
        group.sort(key=lambda row: (row['content_updated_at'] or '', row['id'])
                   if 'content_updated_at' in row.keys() else ('', row['id']), reverse=True)
    return groups


def _property_note(group, *, language="en") -> str:
    if len(group) < 2:
        return ''
    fields = ('verdict','price_ils','rooms','entry_date','arnona_monthly_ils','vaad_monthly_ils','tags_json')
    sizes = sorted({match.group(1) for row in group
                    if (match := re.search(r'(\d{2,3})\s*(?:מ["״]?ר|מטר|sqm|sq\s*m)', row['raw_text'], re.I))})
    if not any(len({row[field] for row in group}) > 1 for field in fields) and len(sizes) < 2:
        return ''
    prices = sorted({row['price_ils'] for row in group if row['price_ils'] is not None})
    detail = ((' שכר דירה: ' if language == 'he' else ' Rent: ') + ' / '.join(f'₪{price:,}' for price in prices) + '.') if len(prices) > 1 else ''
    if len(sizes) > 1:
        detail += (' שטח בפרסומים: ' if language == 'he' else ' Advertised size: ') + ' / '.join(sizes) + (' מ״ר.' if language == 'he' else ' m².')
    message = 'בפרסומים השונים מופיעים פרטים שונים.' if language == 'he' else 'Source posts contain different details.'
    ending = ' מוצגת הגרסה האחרונה שנשמרה; יש לוודא את הפרטים מול המקור.' if language == 'he' else ' Showing the most recently captured version; check the original posts.'
    return '<p class="source-change">' + message + detail + ending + '</p>'


def _source_links(row, *, single=False) -> str:
    original = row['post_url']
    primary = permalink_url(original)
    from .post_links import source_label
    label = f'Open original on {source_label(original)} ↗' if single else f'Post #{row["id"]} ↗'
    action = ' class="action"' if single else ''
    links = (f'<a{action} href="{html.escape(primary, quote=True)}" target="_blank" '
             f'rel="noopener noreferrer">{label}</a>')
    from .telegram_import import telegram_message
    if original != primary and not telegram_message(original):
        links += (f'<details class="source-url"><summary>Other link</summary>'
                  f'<a href="{html.escape(original, quote=True)}" target="_blank" '
                  'rel="noopener noreferrer">Original URL ↗</a></details>')
    return links


def _post_links(group) -> str:
    if len(group) == 1:
        return _source_links(group[0], single=True)
    links = ''.join('<div>' + _source_links(row) + '</div>' for row in group)
    return (f'<div class="duplicate-links"><strong>{len(group)} likely reposts</strong>'
            f'<div>{links}</div></div>')


def _fees(row) -> str:
    def fee(label, amount, detail):
        if amount is not None:
            value = f'₪{amount:,}/month'
        elif detail:
            value = html.escape(detail)
        else:
            value = 'Not stated'
        return f'<div><span>{label}</span><strong>{value}</strong></div>'
    return ('<div class="fees">' +
            fee('Arnona', row["arnona_monthly_ils"], row["arnona_detail"]) +
            fee('ועד בית', row["vaad_monthly_ils"], row["vaad_detail"]) + '</div>')


def _entry(row) -> str:
    if not row["entry_date"]:
        return ""
    return f'<div class="entry"><span>Entry</span><strong>{html.escape(row["entry_date"])}</strong></div>'


def _assessment(row) -> str:
    if not row["fit_summary"]:
        return ""
    quality = QUALITY_NAMES.get(row["deal_quality"], "AI assessment")
    return (f'<div class="assessment"><strong>{html.escape(quality)}</strong>'
            f'<p>{html.escape(row["fit_summary"])}</p></div>')


def _images(group, *, language="en") -> str:
    urls = []
    photo_keys = set()
    for row in group:
        candidates = json.loads(row["image_urls_json"] or "[]")
        if row["image_url"]:
            candidates.insert(0, row["image_url"])
        for url in candidates:
            if photo_key(url) not in photo_keys:
                urls.append(url)
                photo_keys.add(photo_key(url))
            if len(urls) >= 6:
                break
        if len(urls) >= 6:
            break
    if not urls:
        return ""
    photos = "".join(
        f'<img class="post-image" src="{html.escape(url, quote=True)}" '
        f'alt="Apartment photo {number} of {len(urls)}" loading="lazy" referrerpolicy="no-referrer">'
        for number, url in enumerate(urls, 1))
    controls = (f'<div class="photo-controls"><button type="button" data-photo-step="-1" '
                f'aria-label="Previous photo">‹</button><span class="photo-count">1 / {len(urls)}</span>'
                f'<button type="button" data-photo-step="1" aria-label="Next photo">›</button></div>'
                if len(urls) > 1 else "")
    hint = (f'<div class="photo-hint">{len(urls)} photos · Swipe or scroll sideways</div>'
            if len(urls) > 1 else '')
    if language == 'he':
        photos=re.sub(r'alt="Apartment photo (\d+) of (\d+)"',r'alt="תמונה \1 מתוך \2"',photos)
        controls=controls.replace('Previous photo','התמונה הקודמת').replace('Next photo','התמונה הבאה')
        hint=hint.replace('photos · Swipe or scroll sideways','תמונות · החליקו לצדדים')
    return f'<div class="photo-gallery" data-gallery><div class="photo-track">{photos}</div>{hint}{controls}</div>'


def _tags(row) -> str:
    labels: list[tuple[str, str]] = []
    if row["broker"] == "yes":
        labels.append(("Broker", "broker"))
    elif row["broker"] == "no":
        labels.append(("No broker", ""))
    elif row["broker"] == "unknown":
        labels.append(("Broker unclear", ""))
    for tag in json.loads(row["tags_json"] or "[]"):
        if tag in TAG_NAMES:
            labels.append((TAG_NAMES[tag], ""))
    return '<div class="tags">' + "".join(
        f'<span class="{css_class}">{html.escape(label)}</span>' for label, css_class in labels
    ) + '</div>' if labels else ""


def _location(row) -> str:
    city = row["city"] or "City not stated"
    neighborhood = row["neighborhood"] if row["neighborhood"] not in (None, "Unknown") else "Area unclear"
    detail = row["location_detail"] or ""
    return (f'<div class="location"><strong>{html.escape(neighborhood)}</strong>'
            f'<span>{html.escape(city)}</span>'
            f'{f"<span>{html.escape(detail)}</span>" if detail else ""}</div>')


def _new_badge(group, *, language="en") -> str:
    if any(row.get('new_this_run', False) for row in group):
        title = 'פרסום מקור שנשמר לראשונה בסריקה האחרונה.' if language == 'he' else 'A source post was first saved in the latest scan.'
        text = 'מקור חדש בסריקה' if language == 'he' else 'New this run'
        from .listing_dates import first_found,parse_date
        dates=[parsed for row in group if row.get('new_this_run') and (parsed:=parse_date(row.get('created_at')))]
        first=first_found(group)
        if dates and first and first<min(dates):
            title='פרסום נוסף לדירה שכבר נמצאה בעבר.' if language=='he' else 'A new source post for an apartment already discovered earlier.'
            text='פרסום חוזר בסריקה' if language=='he' else 'Repost this run'
        return f'<span class="tag new-this-run" title="{title}">{text}</span>'
    return ''


def _favorite_button(group):
    row = group[0]
    username = row.get('favorite_bot', '')
    if not username:
        return ''
    selected = any(r.get('favorite', False) for r in group)
    action = 'unfav' if selected else 'fav'
    label = '★ Remove favorite' if selected else '☆ Favorite'
    url = f"https://t.me/{username}?start={action}_{row['id']}"
    status = ''
    if selected:
        status = '<p class="section-note">Favorite check: ' + html.escape(row.get('favorite_status') or 'not checked')
        if row.get('favorite_checked_at'):
            status += ' · ' + html.escape(row['favorite_checked_at'][:16].replace('T', ' ')) + ' UTC'
        status += '</p>'
    return (status + f'<p><a class="favorite-button" href="{html.escape(url)}" target="_blank" rel="noopener">'
            f'{label}</a><small> · Save through Telegram</small></p>')


def _card(group, kind: str) -> str:
    row = group[0]
    escape = html.escape
    price = f"₪{row['price_ils']:,}" if row["price_ils"] is not None else "Price unclear"
    rooms = f"{row['rooms']:g} rooms" if row["rooms"] is not None else "Rooms unclear"
    label = {"match": "Within budget", "stretch": "Stretch pick", "possible": "Check details"}[kind]
    over_budget = (f'<span>₪{row["price_ils"] - 7500:,} above target</span>'
                   if kind == "stretch" and row["price_ils"] is not None else "")
    return (f'<article class="{kind}">'
            f'{_images(group)}<span class="tag">{label}</span>{_new_badge(group)}{found_date_html(group)}'
            f'<div class="price">{escape(price)}</div>'
            f'{_location(row)}'
            f'<div class="facts"><span>{escape(rooms)}</span>{over_budget}</div>'
            f'{_tags(row)}'
            f'{_entry(row)}{_fees(row)}{_assessment(row)}'
            f'<p class="reason">{escape(row["reason"])}</p>'
            f'{_favorite_button(group)}{_property_note(group)}{_post_links(group)}'
            f'<details><summary>Read captured post</summary>'
            f'<p class="post-text">{escape(row["raw_text"])}</p></details></article>')


def _original_card(group) -> str:
    row = group[0]
    escape = html.escape
    verdict = {"match": "Match", "stretch": "Stretch pick", "possible": "Worth checking",
               "reject": "Excluded", None: "Awaiting review"}[row["verdict"]]
    details = (_location(row) + _tags(row) + _entry(row) + _fees(row) + _assessment(row)) if row["verdict"] not in (None, 'reject') else ""
    reason = row["reason"] or "No current Codex review is available for this post."
    return (f'<article class="original">'
            f'{_images(group)}<span class="tag">{verdict} · Post #{row["id"]}</span>{_new_badge(group)}{found_date_html(group)}'
            f'{details}<p class="reason">Codex: {escape(reason)}</p>'
            f'{_favorite_button(group)}{_property_note(group)}{_post_links(group)}'
            f'<p class="post-text">{escape(row["raw_text"])}</p>'
            + (f'<details><summary>Read {len(group)-1} other captured version(s)</summary>' +
               ''.join(f'<p class="post-text">Post #{other["id"]}: {escape(other["raw_text"])}</p>'
                       for other in group[1:]) + '</details>' if len(group) > 1 else '') +
            '</article>')


def render_report(rows, *, scanned_count: int, errors: list[str], path: Path,
                  notes: list[str] | None = None, new_urls: set[str] | None = None,
                  window_days: int | None = None, template_style: str | None = None,
                  health_html: str | None = None) -> Path:
    style = template_style or os.environ.get('APARTMENT_REPORT_TEMPLATE', 'readable')
    if style not in {'classic', 'readable'}:
        raise ValueError('APARTMENT_REPORT_TEMPLATE must be classic or readable')
    if style == 'readable':
        from .report_readable import card
        render_card, render_original = card, card
    else:
        render_card, render_original = _card, _original_card
    rows = [dict(row, new_this_run=row["post_url"] in (new_urls or set())) for row in rows]
    hidden_nonlistings=sum(row.get('post_type')=='non_listing' and row.get('verdict')=='reject' for row in rows)
    rows=[row for row in rows if not (row.get('post_type')=='non_listing' and row.get('verdict')=='reject')]
    scanned_count=max(0,scanned_count-hidden_nonlistings)
    from .report_facts import source_facts
    from .quality import presented_verdict
    rows = [dict(row,verdict=presented_verdict(row)) for row in rows]
    rows = [source_facts(row) for row in rows]
    if style == 'readable':
        from .hebrew import load_translations,localize_row
        from .report_readable import filter_area
        for row in rows:
            if row.get('neighborhood') in {None,'','Unknown','Other'}:
                area=filter_area(row)
                if area not in {'Other area','Area not stated'}:
                    row['neighborhood']=area
                    if row.get('map_area') == area: row['area_from_map']=True
        translations=load_translations()
        rows=[localize_row(row,translations) for row in rows]
    reviewed = [row for row in rows if row["verdict"] is not None]
    originals = sorted(_group_rows(rows), key=newest_listing_key, reverse=True)
    favorites = [group for group in originals if any(r.get('favorite', False) for r in group) and not any(r.get('not_interested') for r in group)]
    from .listing_status import group_status
    eligible = [group for group in originals if group_status(group)['availability'] != 'unavailable' and not any(r.get('not_interested') for r in group)]
    matches = [group for group in eligible if group[0]['verdict'] == 'match']
    stretches = [group for group in eligible if group[0]['verdict'] == 'stretch']
    possibles = [group for group in eligible if group[0]['verdict'] == 'possible']
    rejects = [group for group in originals if group[0]['verdict'] == 'reject']
    brokered_count = sum(row["broker"] == "yes" for row in reviewed)
    no_broker_count = sum(row["broker"] == "no" for row in reviewed)
    unknown_broker_count = sum(row["broker"] == "unknown" for row in reviewed)
    missing = max(scanned_count - len(reviewed), 0)
    notices = []
    if missing:
        notices.append(f"{missing} saved source posts have no completed Codex review.")
    notices.extend(errors)
    notices.extend(notes or [])
    if hidden_nonlistings:
        notices.append(f'הוסתרו {hidden_nonlistings} פרסומי מקור שה-AI זיהה כחיפושי דירה, שירותים או פרסומים שאינם הצעות דיור. הם נשמרים במסד הנתונים. הצעות דיור שנפסלו לפי ההעדפות עדיין מופיעות בכל הפרסומים.')
    notice = (f'<div class="notice">{html.escape(" ".join(notices))}</div>' if notices else "")
    empty_match = '<div class="empty">' + ('לא נמצאו התאמות מאושרות בדוח.' if style == 'readable' else 'No confirmed matches in this report.') + '</div>'
    empty_stretch = '<div class="empty">' + ('אין כרגע הצעות לחריגה מהתקציב.' if style == 'readable' else 'No stretch picks in this report.') + '</div>'
    empty_possible = '<div class="empty">' + ('אין כרגע מודעות נוספות לבדיקה.' if style == 'readable' else 'No other plausible listings in this report.') + '</div>'
    highlights = sorted(matches + stretches + possibles,
                        key=lambda group: ({"strong": 0, "fair": 1, "uncertain": 2, "weak": 3}
                                           .get(group[0]["deal_quality"], 4),
                                           {"match": 0, "stretch": 1, "possible": 2}[group[0]["verdict"]]))[:3]
    highlights.sort(key=newest_listing_key, reverse=True)
    overview = "".join(
        f'<div><strong>{html.escape(QUALITY_NAMES.get(group[0]["deal_quality"], "AI assessment"))}'
        f' · {html.escape(group[0]["location_detail"] or group[0]["neighborhood"] or "Location unclear")}'
        f'</strong><p>{html.escape(group[0]["fit_summary"] or group[0]["reason"])}</p>'
        f'{_post_links(group)}</div>' for group in highlights)
    if style == 'readable':
        from .report_readable import overview as readable_overview
        overview = readable_overview(highlights)
    if not overview:
        overview = '<p>אין עדיין הערכות AI עדכניות.</p>' if style == 'readable' else '<p>No current AI assessments are available yet.</p>'
    template = Template((CLASSIC_TEMPLATE_PATH if style == "classic" else TEMPLATE_PATH).read_text(encoding="utf-8"))
    from .hebrew import LABELS,format_date
    document = template.substitute(
        virtual_list_js=(TEMPLATE_PATH.parent / 'virtual-list.js').read_text(encoding='utf-8'),
        report_interest_js=(TEMPLATE_PATH.parent / 'report-interest.js').read_text(encoding='utf-8'),
        report_duplicates_js=(TEMPLATE_PATH.parent / 'report-duplicates.js').read_text(encoding='utf-8'),
        report_favorites_js=(TEMPLATE_PATH.parent / 'report-favorites.js').read_text(encoding='utf-8'),
        ui_labels_json=json.dumps(LABELS,ensure_ascii=False),
        listings_href=html.escape(path.name, quote=True),
        health_html=health_html or '<div class="empty">נתוני המערכת זמינים כשהדוח נוצר ממסד הנתונים של היישום.</div>',
        scope_note=(f'מודעות שנצפו ב־{window_days} הימים האחרונים, וכל המועדפים.' if window_days else 'מודעות הדירות שנשמרו.') if style == 'readable' else (f'Listings observed in the last {window_days} days, plus all favorites.' if window_days else 'Saved apartment listings.'),
        generated_at=html.escape(format_date(datetime.now(timezone.utc)) if style == 'readable' else datetime.now().astimezone().strftime('%d %b %Y, %H:%M')),
        scanned_count=scanned_count, reviewed_count=len(reviewed),
        unique_count=len(originals), overview=overview,
        favorite_count=len(favorites),
        favorite_cards=''.join(render_card(group, group[0]['verdict']) if group[0]['verdict'] in {'match','stretch','possible'} else render_original(group) for group in favorites) or ('<div class="empty">אין עדיין מועדפים. אפשר לשמור דירה באמצעות כפתור המועדפים.</div>' if style == 'readable' else '<div class="empty">No favorites yet. Use ☆ Favorite on any listing.</div>'),
        match_count=len(matches), stretch_count=len(stretches),
        possible_count=len(possibles), reject_count=len(rejects),
        brokered_count=brokered_count, no_broker_count=no_broker_count,
        unknown_broker_count=unknown_broker_count,
        notice=notice,
        delivery_note='תמונות פייסבוק נטענות כשהן זמינות; תמונות טלגרם נשמרות בדוח. יש לרענן ידנית כדי לראות עדכונים.' if style == 'readable' else 'Facebook photos load when available; Telegram photos are saved with the report. Reopen or manually refresh to see later updates.',
        match_cards="".join(render_card(group, "match") for group in matches) or empty_match,
        stretch_cards="".join(render_card(group, "stretch") for group in stretches) or empty_stretch,
        possible_cards="".join(render_card(group, "possible") for group in possibles) or empty_possible,
        original_cards="".join(render_original(group) for group in originals) or
                       ('<div class="empty">אין עדיין מודעות בדוח.</div>' if style == 'readable' else '<div class="empty">No reviewed posts are available yet.</div>'),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{uuid4().hex}.tmp")
    temporary.write_text(document, encoding="utf-8")
    temporary.replace(path)
    health_document = Template((TEMPLATE_PATH.parent / 'health.html').read_text(encoding='utf-8')).substitute(
        listings_href=html.escape(path.name, quote=True),
        generated_at=html.escape(format_date(datetime.now(timezone.utc))),
        health_html=health_html or '<p>אין נתוני מערכת להצגה.</p>')
    health_path = path.with_name('health.html')
    health_temporary = health_path.with_name(health_path.name + f'.{uuid4().hex}.tmp')
    health_temporary.write_text(health_document, encoding='utf-8')
    health_temporary.replace(health_path)
    return path
