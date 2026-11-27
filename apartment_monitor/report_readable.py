"""Card markup for report-readable.html; classic rendering is preserved separately."""
import html
import json
import re
import unicodedata

from .contacts import phone_numbers, display_phone, whatsapp_url
from .post_links import permalink_url, source_label
from .telegram_import import telegram_message
from .listing_dates import found_date_html
from .listing_status import render as render_status
from .hebrew import label as he_label


def _e(value):
    return html.escape(str(value or ''), quote=True)


def _interest_keys(group):
    keys = {'listing:' + str(row['id']) for row in group}
    keys.update('property:' + str(row['property_id']) for row in group if row.get('property_id'))
    return _e(json.dumps(sorted(keys)))


def _contacts(row):
    numbers = phone_numbers(row['raw_text'])
    return ''.join(f'<a class="contact" href="{_e(whatsapp_url(n))}" target="_blank" rel="noopener noreferrer" aria-label="וואטסאפ {_e(display_phone(n))}">'
                   f'וואטסאפ <bdi dir="ltr">{_e(display_phone(n))}</bdi></a>' for n in numbers)


def _favorite(group):
    row = group[0]
    bot = row.get('favorite_bot')
    if not bot:
        return '<button type="button" class="save local-favorite-toggle" aria-pressed="false" title="שמירה בדפדפן הזה בלבד; ללא מעקב או התראות בטלגרם" hidden>☆ למועדפים</button>'
    saved = any(r.get('favorite') for r in group)
    action, label = ('unfav', '★ נשמרה') if saved else ('fav', '☆ למועדפים')
    return (f'<a class="save{" saved" if saved else ""}" href="https://t.me/{_e(bot)}?start={action}_{row["id"]}" '
            f'target="_blank" rel="noopener" title="{"הסרה מהמועדפים" if saved else "שמירה למועדפים"} דרך טלגרם">{label}</a>')


def _sources(group):
    if len(group) == 1 and group[0]['post_url'] == permalink_url(group[0]['post_url']):
        return ''
    links = []
    for row in group:
        original, primary = row['post_url'], permalink_url(row['post_url'])
        extra = (f' · <a href="{_e(original)}" target="_blank" rel="noopener noreferrer">קישור מקורי ↗</a>'
                 if primary != original and not telegram_message(original) else '')
        links.append(f'<li><a href="{_e(primary)}" target="_blank" rel="noopener noreferrer">מודעה #{row["id"]} ↗</a>{extra}</li>')
    title = f'{len(group)} פרסומים של אותה דירה · מקורות' if len(group) > 1 else 'קישורים למקור'
    return f'<details class="sources"><summary>{title}</summary><ul>{"".join(links)}</ul></details>'


def _costs(row):
    a, v = row['arnona_monthly_ils'], row['vaad_monthly_ils']
    ad, vd = row['arnona_detail'], row['vaad_detail']
    shared = a is None and v is None and ad and vd and ' '.join(ad.split()).casefold() == ' '.join(vd.split()).casefold()
    details = []
    def field(label, amount, note):
        if amount is not None:
            value = f'<bdi dir="ltr">₪{amount:,}</bdi><small>לחודש</small>'
        else:
            value = 'פירוט נוסף' if note else '<span class="unknown">לא צוין</span>'
        if note:
            details.append(f'<p><strong>{label}:</strong> <bdi>{_e(note)}</bdi></p>')
        return f'<div><dt>{label}</dt><dd>{value}</dd></div>'
    if shared:
        fees = '<div><dt>ארנונה + ועד בית</dt><dd>חיוב משולב <small>· פירוט נוסף</small></dd></div>'
        details.append(f'<p><strong>חיוב משולב:</strong> <bdi>{_e(ad)}</bdi></p>')
    else:
        fees = field('ארנונה', a, ad) + field('ועד בית', v, vd)
    entry = _e(he_label(row['entry_date'])) if row['entry_date'] else '<span class="unknown">לא צוין</span>'
    result = f'<dl class="key-facts"><div><dt>כניסה</dt><dd><bdi>{entry}</bdi></dd></div>{fees}</dl>'
    if details:
        result += f'<details class="fee-details"><summary>פירוט התשלומים כפי שפורסם</summary>{"".join(details)}</details>'
    return result


def source_tags(group):
    """Show every known source of a grouped apartment, using persisted provenance."""
    from .telegram_import import BOTS
    tags = set()
    for original in group:
        row = dict(original)
        bots = {bot for bot in (row.get('telegram_bots') or '').split(',') if bot in BOTS}
        if (message := telegram_message(row['post_url'])): bots.add(message[0])
        if row.get('source') == 'yad2_feed': tags.add('Yad2')
        if bots: tags.update('Telegram · ' + bot for bot in bots)
        else: tags.add(source_label(row['post_url']))
    return sorted(tags)


AREA_NAMES = {
    'Old North': ('old north', 'הצפון הישן', 'צפון ישן', 'צפון הישן'),
    'New North': ('new north', 'הצפון החדש', 'צפון חדש', 'צפון החדש'),
    'Lev HaIr': ('lev hair', 'lev ha ir', 'לב העיר', 'לב תל אביב'),
    'Florentin': ('florentin', 'פלורנטין'),
    'Kerem HaTeimanim': ('kerem hateimanim', 'kerem ha teimanim', 'כרם התימנים'),
    'Neve Tzedek': ('neve tzedek', 'נווה צדק', 'נוה צדק'),
    'Shapira': ('shapira', 'שפירא'),
    'Hatikva': ('hatikva', 'התקווה', 'התקוה'),
    'Jaffa': ('jaffa', 'yafo', 'יפו'),
    'Central Tel Aviv': ('מרכז תל אביב', 'central tel aviv'),
    'North Tel Aviv': ('צפון תל אביב', 'north tel aviv'),
    'Bavli': ('בבלי', 'bavli'),
    'Yad Eliyahu': ('יד אליהו', 'yad eliyahu'),
}


def filter_area(row):
    """Use every reviewed neighborhood; aliases combine names, never whitelist them."""
    def normalize(value):
        value = unicodedata.normalize('NFKC', value or '').casefold()
        value = re.sub(r'[\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', value)
        value = re.sub(r'[^\w]+', ' ', value).strip()
        # The city name is not evidence that an apartment is in Jaffa.
        return re.sub(r'(?:tel aviv yafo|תל אביב יפו)', '', value).strip()
    def area(value):
        text = ' ' + normalize(value) + ' '
        if re.search(r'(?:^|\s)(?:not|לא)(?:\s|$)', text): return None
        matches = {name for name, aliases in AREA_NAMES.items()
                   if any(re.search(r'(?:^|\s)' + ('[בלמ]?' if re.search('[א-ת]', alias) else '') + re.escape(normalize(alias)) + r'(?:\s|$)', text) for alias in aliases)}
        specific=matches-{'Central Tel Aviv','North Tel Aviv'}
        if specific: matches=specific
        return next(iter(matches)) if len(matches) == 1 else None
    def explicit_name(value, *, compound=False):
        # Only call on a neighborhood field or a labeled neighborhood/area line,
        # never on arbitrary location_detail (which can be a street or landmark).
        name = re.sub(r'[\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', value or '')
        name = re.sub(r'\s+', ' ', name).strip(' .:;,־-!')
        for opening,closing in (('(',')'),('[',']')):
            while name.endswith(closing) and name.count(closing)>name.count(opening):name=name[:-1].rstrip()
            if name.startswith(opening) and name.endswith(closing) and name.count(opening)==1:name=name[1:-1].strip()
        name = re.split(r'\s+[—–-]\s*(?:להשכרה|למכירה)\b|\s+קו (?:ראשון|שני|שלישי)\b',name,maxsplit=1)[0].strip()
        name = re.sub(r'^(?:שכונת\s+|שכונה\s*:\s*|neighborhood\s*:\s*)', '', name, flags=re.I)
        if not name or len(name) > 100 or re.search(r'\d|[;/]|https?://', name) or (',' in name and not compound): return None
        if re.match(r'^(?:שקטה|שקט|נעימה|נעימ[הות]|מבוקשת|יוקרתית|חדשה|מרווחת)(?:\s|$)',name): return None
        if re.match(r'^(?:שדרות|רחוב|סמטת|סמטה|street|boulevard|avenue)(?:\s|$)',name,re.I): return None
        if normalize(name) in {'other','unknown','not stated','area not stated','אחר','אזור אחר','לא ידוע','לא צוין','האזור לא צוין','האזור טרם זוהה','תל אביב','tel aviv',''}: return None
        if re.search(r'(?:^|\s)(?:not|near|ליד|סמוך|לא|רחוב|רח׳|street)(?:\s|$)', name, re.I): return None
        text = ' ' + normalize(name) + ' '
        if sum(any(' ' + normalize(alias) + ' ' in text for alias in aliases) for aliases in AREA_NAMES.values()) > 1 and not compound: return None
        if re.search(r'(?:^|\s)(?:or|and|או)(?:\s|$)|[&+]', name, re.I): return None
        from .neighborhoods import resolve_name
        return resolve_name(name) or area(name) or name
    if 'area_metadata' in row:
        return explicit_name(row['area_metadata'],compound=True) or 'Area not stated'
    if (name := explicit_name(row.get('source_neighborhood'), compound=True)): return name
    neighborhood = row.get('neighborhood')
    if (name := explicit_name(neighborhood)): return name
    if row.get('map_area'): return row['map_area']
    if (name := area(row.get('location_detail'))): return name
    # Do not infer from unrelated mentions such as "not Florentin" in the full post.
    for line in (row.get('raw_text') or '').splitlines():
        line = re.sub(r'[\u200e\u200f]', '', line)
        if (match := re.match(r'^\s*(?:[^\w\s]+\s*)?(Location|Area|Neighborhood|אזור|שכונה)\s*:\s*(.+)', line, re.I)):
            if (name := area(match[2])): return name
            # Location can contain a street or city; it is not a neighborhood label.
            if match[1].casefold() != 'location':
                if (name := explicit_name(match[2])): return name
    # Recover explicit location headlines/sentences from rejected posts too.
    # Do not classify wanted posts, exclusions, or multiple target-area lists.
    raw = row.get('raw_text') or ''
    headline = next((line.strip() for line in raw.splitlines() if line.strip()), '')
    if not re.search(r'(?:מחפש(?:ת|ים|ות)?|דרוש(?:ה|ים|ות)?|looking for)', headline, re.I):
        found = set()
        for line in raw.splitlines():
            if re.search(r'נכסים נוספים|מחפשים דירה אחרת|more (?:rental )?properties', line, re.I): break
            if re.search(r'(?<![א-ת])(?:לא|חוץ|למעט)(?![א-ת])|\b(?:not|except)\b', line, re.I): continue
            if (match := re.search(r'(?:ב?שכונת|בשכונה)\s+(.{1,80}?)(?=[!,.:\n]|\s+(?:המבוקש[הת]?|הקסומה|החדשה|בתל|בת["״]א|תל אביב)|$)', line)):
                if (name := explicit_name(match[1])): found.add(name)
            if re.match(r'^\s*(?:ה?צפון (?:החדש|הישן)|לב העיר|פלורנטין)\b', line) or re.search(r'להשכרה|בשכונ[הת]|ממוקמת|נמצאת|מיקום|בלוקיישן|דירה.*(?:שקטה|ברחוב)', line):
                if (name := area(line)): found.add(name)
        if len(found) == 1: return found.pop()
    return 'Other area' if neighborhood == 'Other' else 'Area not stated'


def filter_tags(row, *, group=None):
    """Use the same representative post as the visible card; unknown is not a yes."""
    from .report import TAG_NAMES
    tags = [TAG_NAMES[tag] for tag in json.loads(row['tags_json'] or '[]') if tag in TAG_NAMES]
    broker = {'yes': 'Broker', 'no': 'No broker', 'unknown': 'Broker unclear'}.get(row['broker'])
    if broker: tags.append(broker)
    if group:
        from .listing_status import group_status
        info=group_status(group)
        if any(r.get('not_interested') for r in group):tags.append('Not interested')
        if info['stale']:tags.append('לא נצפתה לאחרונה')
        if info['availability']=='unavailable':tags.append('סומנה כלא זמינה')
        if row.get('review_refresh_pending') or row.get('quality_issues'):tags.append('דורשת בירור')
    return sorted(set(tags))


def _tags(row):
    from .report import TAG_NAMES
    labels = []
    if row['broker'] == 'yes':
        labels.append(('Broker','broker'))
    elif row['broker'] == 'no':
        labels.append(('No broker',''))
    elif row['broker'] == 'unknown':
        labels.append(('Broker unclear',''))
    tags = json.loads(row['tags_json'] or '[]')
    # Put pet/safety information ahead of cosmetic amenities.
    tags.sort(key=lambda tag: (tag not in {'pets_allowed','pets_not_allowed','safe_room'},tag))
    labels += [(he_label(TAG_NAMES[t]),'') for t in tags if t in TAG_NAMES]
    def pills(items):
        return ''.join(f'<span class="amenity {css}">{_e(he_label(label))}</span>' for label,css in items)
    shown = f'<div class="amenities">{pills(labels[:4])}</div>' if labels else ''
    if len(labels) > 4:
        shown += f'<details class="more-amenities"><summary>+{len(labels)-4} מאפיינים נוספים</summary><div class="amenities">{pills(labels[4:])}</div></details>'
    return shown


def _review_checks(row):
    issues=row.get('quality_issues') or []
    bot=row.get('favorite_bot')
    pending=row.get('review_refresh_pending')
    if not issues and not pending:return ''
    def detail(item):
        values=item.get('details') or {}
        if 'source' in values:return 'במקור: '+str(values['source'])+' · בבדיקת AI: '+str(values['review'])
        if 'prices' in values:return 'מחירים: '+' / '.join(f'₪{value:,}' for value in values['prices'])
        if 'addresses' in values:return 'כתובות: '+' / '.join(values['addresses'])
        return values.get('evidence','')
    lines=''.join('<li>'+_e(issue['label'])+' <bdi>'+_e(detail(issue))+'</bdi></li>' for issue in issues)
    action=(f'<a href="https://t.me/{_e(bot)}?start=recheck_{row["id"]}" target="_blank" rel="noopener">בקשת בדיקה ממוקדת בטלגרם</a>' if bot and not pending else '')
    note='בדיקה ממוקדת ממתינה בתור. ההערכה הישנה מוצגת להקשר בלבד.' if pending else 'הבדלים בין פרסומים עשויים להיות עדכון אמיתי. פרטים חסרים דורשים בירור מול המפרסם; AI אינו יכול להמציא אותם.'
    return '<aside class="review-checks"><strong>פרטים שדורשים בירור</strong><ul>'+lines+'</ul><p>'+note+'</p>'+action+'</aside>'


def _duplicate_controls(group):
    row=group[0];bot=row.get('favorite_bot')
    if not bot:return ''
    sources=''.join(f'<li>מקור #{other["id"]} · <a href="https://t.me/{_e(bot)}?start=split_{other["id"]}" target="_blank" rel="noopener">זו דירה אחרת — הפרדת המקור</a></li>' for other in group) if len(group)>1 else ''
    return (f'<details class="duplicate-tools"><summary>ניהול כפילויות · מודעה #{row["id"]}</summary>'
            '<p>החלטות נשמרות אחרי אישור בטלגרם, גם בדוחות ובסריקות הבאים. המקורות אינם נמחקים.</p>'
            '<button type="button" class="filter-clear duplicate-picker" hidden>איחוד עם מודעה אחרת</button>'
            f'<a href="https://t.me/{_e(bot)}?start=duplicates_{row["id"]}" target="_blank" rel="noopener">ניהול בטלגרם</a><ul>{sources}</ul></details>')


def card(group, kind=None):
    from .report import _images, _new_badge, _property_note, QUALITY_NAMES
    row = group[0]
    verdict = row['verdict']
    kind = kind or verdict or 'pending'
    from .listing_status import group_status
    if group_status(group)['availability']=='unavailable':kind='unavailable'
    label = {'match':'בתקציב','stretch':'חריגה מוצדקת','possible':'כדאי לבדוק',
             'reject':'לא מתאימה','unavailable':'לא זמינה','pending':'ממתינה לבדיקה'}.get(kind,'ממתינה לבדיקה')
    above_target = row['price_ils'] is not None and row['price_ils'] > 7500
    if above_target and kind in {'match','stretch'}:
        label = ('חריגה מוצדקת' if kind == 'stretch' else 'מעל התקציב') + f" · +₪{row['price_ils']-7500:,}"
    title = row['location_detail'] or he_label(row['neighborhood']) or 'המיקום לא צוין'
    area = ' · '.join(he_label(v) for v in (row['neighborhood'],row['city']) if v and v != title and v != 'Unknown')
    price = f'₪{row["price_ils"]:,}' if row['price_ils'] is not None else 'המחיר לא צוין'
    rooms = f'{row["rooms"]:g} חדרים' if row['rooms'] is not None else 'מספר החדרים לא צוין'
    assessment = ''
    if row['fit_summary'] or row['reason']:
        summary = row['fit_summary'] or row['reason']
        quality = QUALITY_NAMES.get(row['deal_quality'],'AI assessment')
        assessment = (f'<details class="assessment"><summary><span class="assessment-label">{_e(he_label(quality))}</span>'
                      f'<span class="assessment-preview"><bdi>{_e(summary)}</bdi></span><span class="expand-label">לקריאת ההערכה</span></summary>'
                      f'<div class="assessment-full"><p><bdi>{_e(summary)}</bdi></p>' +
                      (f'<p class="reason"><bdi>{_e(row["reason"])}</bdi></p>' if row['reason'] and row['reason'] != summary else '') + '</div></details>')
    sources = _sources(group)
    if row.get('area_from_map'):
        sources = '<p class="source-change">האזור זוהה לפי סיכת המפה וגבולות העירייה; הסיכה עשויה להיות משוערת. לא צוין אזור במודעה.</p>' + sources
    source_badge = ''.join(f'<span class="tag">{_e(he_label(tag))}</span>' for tag in source_tags(group))
    if (message := telegram_message(row['post_url'])):
        sources = f'<p class="source-change">קישור למודעה המקורית וכתובת מדויקת אינם זמינים בהתראה החינמית. המקור: @{_e(message[0])}, הודעה {message[1]}.</p>' + sources
    captured = (f'<details class="captured"><summary>הטקסט המקורי · #{row["id"]}</summary>'
                f'<p class="post-text" dir="auto">{_e(row["raw_text"])}</p>')
    for other in group[1:]:
        captured += f'<details><summary>מקור נוסף #{other["id"]}</summary><p class="post-text" dir="auto">{_e(other["raw_text"])}</p></details>'
    captured += '</details>'
    check = ''
    if any(r.get('favorite') for r in group):
        checked = row.get('favorite_checked_at')
        check = '<p class="favorite-status">★ במעקב · ' + _e(he_label(row.get('favorite_status') or 'טרם נבדקה'))
        if checked:
            check += ' · ' + _e(checked[:16].replace('T',' ')) + ' UTC'
        check += '</p>'
    restore_interest=(f'<a href="https://t.me/{_e(row.get("favorite_bot"))}?start=restore_{row["id"]}" target="_blank" rel="noopener">ביטול ״לא מעוניין״ בטלגרם</a>' if any(r.get('not_interested') for r in group) and row.get('favorite_bot') else '')
    favorite_keys = _e(json.dumps(sorted({r['post_url'] for r in group if r.get('post_url')})))
    return (f'<article class="listing {kind}" data-favorite-keys="{favorite_keys}" data-interest-keys="{_interest_keys(group)}" data-listing-id="{row["id"]}" data-server-dismissed="{str(any(r.get("not_interested") for r in group)).lower()}" data-duplicate-members="{_e(json.dumps([r["id"] for r in group]))}" data-duplicate-bot="{_e(row.get("favorite_bot"))}" data-filter-sources="{_e(json.dumps(source_tags(group),ensure_ascii=False))}" data-filter-tags="{_e(json.dumps(filter_tags(row,group=group),ensure_ascii=False))}" data-filter-area="{_e(filter_area(row))}">{_images(group,language='he')}<div class="card-body">'
            f'<div class="card-badges"><span class="tag{" over-target" if above_target else ""}">{label}</span><span class="tag not-interested"{"" if any(r.get("not_interested") for r in group) else " hidden"}>לא מעוניין</span>{source_badge}{_new_badge(group,language='he')}</div>{found_date_html(group,language='he')}{render_status(group)}'
            f'<div class="price-line"><strong class="price"><bdi dir="ltr">{price}</bdi></strong><span>{rooms}</span></div>'
            f'<h3 class="street"><bdi>{_e(title)}</bdi></h3><p class="area"><bdi>{_e(area)}</bdi></p>'
            f'{_tags(row)}{_costs(row)}{_review_checks(row)}{assessment}{_property_note(group,language='he')}'
            f'<div class="actions"><a class="action" href="{_e(permalink_url(row["post_url"]))}" target="_blank" rel="noopener noreferrer">{"לפתיחת השיחה בטלגרם" if telegram_message(row["post_url"]) else "למודעה ב" + he_label(source_label(row["post_url"]))} ↗</a>'
            f'{_contacts(row)}{_favorite(group)}{restore_interest}<button type="button" class="interest-toggle" aria-pressed="false" hidden>לא מעוניין</button></div>{check}'
            f'<div class="secondary">{_duplicate_controls(group)}{sources}{captured}</div></div></article>')


def overview(groups):
    """A quick comparison of the saved shortlist, without duplicating source tools."""
    from .report import QUALITY_NAMES
    cards = []
    for index, group in enumerate(groups,1):
        row = group[0]
        title = row['location_detail'] or he_label(row['neighborhood']) or 'המיקום לא צוין'
        area = ' · '.join(he_label(v) for v in (row['neighborhood'],row['city']) if v and v != title and v != 'Unknown')
        photo = None
        for source in group:
            images = json.loads(source['image_urls_json'] or '[]')
            photo = source['image_url'] or (images[0] if images else None)
            if photo:
                break
        image = (f'<img class="post-image" src="{_e(photo)}" alt="דירה ב{_e(title)}" '
                 'loading="lazy" referrerpolicy="no-referrer">' if photo else
                 '<div class="highlight-no-photo">לא נשמרה תמונה</div>')
        price = f'₪{row["price_ils"]:,}' if row['price_ils'] is not None else 'המחיר לא צוין'
        rooms = f'{row["rooms"]:g} חדרים' if row['rooms'] is not None else 'מספר החדרים לא צוין'
        quality = QUALITY_NAMES.get(row['deal_quality'],'Needs checking')
        note = row['fit_summary'] or row['reason'] or 'ההערכה טרם הושלמה.'
        entry = he_label(row['entry_date']) or 'לא צוין'
        cards.append(
            f'<article class="highlight" data-interest-keys="{_interest_keys(group)}"><div class="highlight-photo">{image}'
            f'<span class="highlight-rank" aria-label="בחירה {index}">{index:02d}</span></div>'
            f'<div class="highlight-body"><span class="highlight-quality">{_e(he_label(quality))}</span>{found_date_html(group,language='he')}{render_status(group)}'
            f'<h3><bdi>{_e(title)}</bdi></h3><p class="highlight-area"><bdi>{_e(area)}</bdi></p>'
            f'<div class="highlight-price"><strong><bdi dir="ltr">{price}</bdi></strong><span>{rooms}</span></div>'
            f'<p class="highlight-entry"><span>כניסה</span> <bdi>{_e(entry)}</bdi></p>'
            f'<details class="highlight-note"><summary><span class="highlight-preview"><bdi>{_e(note)}</bdi></span>'
            '<span class="highlight-expand">למה הדירה מתאימה</span></summary>'
            f'<p dir="auto">{_e(note)}</p></details>'
            f'<div class="actions"><a class="action" href="{_e(permalink_url(row["post_url"]))}" '
            f'target="_blank" rel="noopener noreferrer">{"לפתיחת השיחה בטלגרם" if telegram_message(row["post_url"]) else "למודעה ב" + he_label(source_label(row["post_url"]))} ↗</a></div></div></article>')
    return '<div class="highlight-grid">' + ''.join(cards) + '</div>' if cards else '<p>אין עדיין הערכות זמינות.</p>'
