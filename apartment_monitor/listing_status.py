"""Source-backed availability and observation age; sightings do not prove availability."""
from datetime import datetime, timezone
import html
import re

from .listing_dates import parse_date

# Only a stand-alone closure line or a closure headline is strong enough.
# Do not confuse a rented parking spot, a question, or "not rented yet" with closure.
CLOSURE = re.compile(r'^(?:(?:עדכון|update)\s*[:!—-]\s*)?(?:(?:(?:הדירה|המודעה)\s+(?:כבר\s+)?)?(?:הושכרה|הושכר|אינה\s+רלוונטית|לא\s+רלוונטי[ת]?|כבר\s+לא\s+רלוונטי[ת]?|לא\s+אקטואלי[ת]?)|(?:the\s+apartment\s+(?:is\s+)?)?(?:already\s+rented|rented|no\s+longer\s+available|no\s+longer\s+relevant))(?=$|[\s!.,—:;*\-])',re.I)


def unavailable_evidence(raw):
    for line in (raw or '').splitlines():
        clean=re.sub(r'^[\W_]+','',line.strip())
        match=CLOSURE.match(clean)
        if match and re.match(r'\s*(?:חניה|מחסן|חדר|parking|room)\b',clean[match.end():],re.I):continue
        if match and re.match(r'\s+(?:ל[א-ת]+|אם|עבור)\b',clean[match.end():]):continue
        if match and not re.search(r'[?？]|(?:עדיין לא|טרם|not yet|is it|האם)',clean,re.I):
            return clean[:200]
    return None


def status(row, *, now=None):
    now=now or datetime.now(timezone.utc)
    evidence=unavailable_evidence(row.get('raw_text'))
    seen=parse_date(row.get('last_seen_at'))
    age=(now-seen).total_seconds()/86400 if seen else None
    return dict(availability='unavailable' if evidence else 'unknown',availability_evidence=evidence,
                last_seen_at=row.get('last_seen_at'),stale=age is not None and age>=3,
                observation_age_days=max(0,int(age)) if age is not None else None)


def group_status(group, *, now=None):
    # Report representatives are ordered by content edit/capture, not by a bump.
    result=status(dict(group[0]),now=now)
    sightings=[parsed for row in group if (parsed:=parse_date(dict(row).get('last_seen_at')))]
    if sightings:
        newest=max(sightings)
        result.update(last_seen_at=newest.isoformat())
        delta=((now or datetime.now(timezone.utc))-newest).total_seconds()/86400
        result.update(stale=delta>=3,observation_age_days=max(0,int(delta)))
    return result


def render(group):
    info=group_status(group)
    from .hebrew import format_date
    seen=parse_date(info['last_seen_at'])
    label='סומנה כלא זמינה במקור' if info['availability']=='unavailable' else 'הזמינות טרם אומתה'
    title=info['availability_evidence'] or 'צפייה חוזרת בפרסום אינה אישור שהדירה עדיין זמינה.'
    kind=' unavailable' if info['availability']=='unavailable' else ''
    text=f'<p class="availability{kind}" title="{html.escape(title,quote=True)}">{label}</p>'
    if seen:
        text+=f'<p class="last-seen">נצפתה לאחרונה: <time datetime="{seen.isoformat()}">{format_date(seen)}</time>'
        if info['stale']:text+=f' · לא נצפתה {info["observation_age_days"]} ימים'
        text+='</p>'
    return text
