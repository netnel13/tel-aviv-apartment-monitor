"""Read visible Facebook Group post bodies with Selenium.

The selectors are deliberately based on semantic roles and message attributes,
not generated CSS class names. Facebook can change its markup at any time.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import time
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .store import capture, permalink_from_browser
from . import scan_state


ARTICLE_ROOTS_SCRIPT = r"""
const postMode = arguments[0] === 'post';
const visible = el => !!el.getClientRects().length;
const dialogs = [...document.querySelectorAll('[role="dialog"], [aria-modal="true"]')].filter(visible);
const scopes = postMode && dialogs.length ? dialogs : [document];
const selector = postMode ? '[role="article"]' : '[role="feed"] [role="article"], main [role="article"], [role="main"] [role="article"]';
const articles = [...new Set(scopes.flatMap(scope => [...scope.querySelectorAll(selector)]))]
  .filter(visible)
  .filter(el => !el.parentElement?.closest('[role="article"]'))
  .filter(el => postMode || !el.closest('[role="dialog"], [aria-modal="true"]'));
"""


EXPAND_SCRIPT = ARTICLE_ROOTS_SCRIPT + r"""
let clicked = 0;
for (const article of articles) {
  const messages = [...article.querySelectorAll(
    '[data-ad-comet-preview="message"], [data-ad-preview="message"], [data-testid="post_message"], [data-ad-rendering-role="story_message"]')]
    .filter(el => el.closest('[role="article"]') === article);
  if (!messages.length) continue;
  const buttons = [...new Set(messages.flatMap(message =>
    [...message.querySelectorAll('button, [role="button"]')]))];
  for (const button of buttons) {
    if (button.closest('[role="article"]') !== article) continue;
    const label = (button.innerText || button.getAttribute('aria-label') || '').trim();
    if (/^(?:…|\.\.\.)?\s*(?:עוד|ראה עוד|הצג עוד|See more)$/i.test(label)) {
      button.click();
      clicked++;
    }
  }
}
return clicked;
"""


DISMISS_CONTENT_INFO_SCRIPT = r"""
const dialogs = [...document.querySelectorAll('[role="dialog"], [aria-modal="true"]')];
for (const dialog of dialogs) {
  if (!dialog.getClientRects().length) continue;
  const text = (dialog.innerText || '').slice(0, 700);
  if (!/(?:מידע על תוכן זה|About this content|Information about this content)/i.test(text)) continue;
  const controls = [...dialog.querySelectorAll('button, [role="button"]')];
  const close = controls.find(control =>
    /^(?:close|סגור|סגירה)$/i.test((control.getAttribute('aria-label') ||
      control.getAttribute('title') || control.innerText || '').trim()));
  if (close) {
    close.click();
    return 'closed';
  }
  return 'present';
}
return '';
"""


POSTS_SCRIPT = ARTICLE_ROOTS_SCRIPT + r"""
const messageSelectors = [
  '[data-ad-comet-preview="message"]',
  '[data-ad-preview="message"]',
  '[data-testid="post_message"]',
  '[data-ad-rendering-role="story_message"]'
];
return articles.map(article => {
  let message = null;
  let extractionMethod = 'message';
  for (const selector of messageSelectors) {
    message = [...article.querySelectorAll(selector)]
      .find(el => el.closest('[role="article"]') === article);
    if (message) break;
  }
  if (!message) {
    extractionMethod = 'text_block';
    const blocks = [...article.querySelectorAll('[dir="auto"]')]
      .filter(el => el.closest('[role="article"]') === article)
      .filter(el => !el.closest('[role="button"], [role="link"]'))
      .filter(el => !el.querySelector('[dir="auto"]'))
      .filter(el => { const size = (el.innerText || '').trim().length;
        return size >= 15 && size <= 30000; });
    blocks.sort((a, b) => b.innerText.length - a.innerText.length);
    message = blocks[0] || '';
  }
  let text = typeof message === 'string' ? message : (message.innerText || '');
  const truncated = /(?:…|\.{3})\s*(?:עוד|ראה עוד|הצג עוד|See more)\s*$/i.test(text)
    || (typeof message !== 'string' && !!message && [...message.querySelectorAll('button, [role="button"]')]
      .some(el => visible(el) && /^(?:…|\.{3})?\s*(?:עוד|ראה עוד|הצג עוד|See more)$/i.test(
        (el.innerText || el.getAttribute('aria-label') || '').trim())));
  const links = [...article.querySelectorAll('a[href]')]
    .filter(a => a.closest('[role="article"]') === article);
  const isPostLink = a => /facebook\.com\/groups\/[^/]+\/(?:posts|permalink)\/[^/?#]+/i.test(a.href)
    || /facebook\.com\/(?:story|permalink)\.php\?/i.test(a.href);
  const postLinks = links.filter(isPostLink);
  // Prefer header/timestamp links over another listing mentioned inside the body.
  const permalink = postLinks.find(a => !message || typeof message === 'string' || !message.contains(a));
  const stamp = (permalink?.matches('time[datetime], abbr[data-utime], [data-utime]') ? permalink : null)
    || permalink?.querySelector('time[datetime], abbr[data-utime], [data-utime]')
    || [...article.querySelectorAll('time[datetime], abbr[data-utime], [data-utime]')]
      .find(el => el.closest('[role="article"]') === article);
  const publishedAt = stamp?.getAttribute('datetime') || stamp?.getAttribute('data-utime') || '';
  const dateLabel = permalink?.getAttribute('aria-label') || permalink?.getAttribute('title')
    || stamp?.getAttribute('title') || stamp?.getAttribute('aria-label')
    || permalink?.innerText || '';
  const imageCandidates = [...article.querySelectorAll('img')]
    .filter(img => img.closest('[role="article"]') === article)
    .map(img => {
      const src = img.currentSrc || img.src || '';
      const width = Math.max(img.naturalWidth || 0, img.width || 0);
      const height = Math.max(img.naturalHeight || 0, img.height || 0);
      const alt = (img.alt || '').toLowerCase();
      return {src, width, height, alt};
    })
    .filter(img => img.width >= 240 && img.height >= 160)
    .filter(img => !/(profile|avatar|תמונת פרופיל)/i.test(img.alt))
    .filter(img => { try {
      const u = new URL(img.src);
      return u.protocol === 'https:' && (u.hostname === 'fbcdn.net' || u.hostname.endsWith('.fbcdn.net')
        || u.hostname === 'facebook.com' || u.hostname.endsWith('.facebook.com'));
    } catch { return false; } });
  imageCandidates.sort((a, b) => b.width * b.height - a.width * a.height);
  const imageUrls = [...new Set(imageCandidates.map(img => img.src))].slice(0, 6);
  // Image-only dialogs must not mistake short interface labels for the body.
  const imageOnly = extractionMethod === 'text_block' && text.trim().length < 40 && imageUrls.length > 0;
  if (imageOnly) { extractionMethod = 'image_only'; text = ''; }
  // A permalink modal can omit its own timestamp hyperlink. Only a unique
  // semantic message or image-only post may use the requested route as identity;
  // Python also verifies the loaded route before accepting any recovered post.
  const routeIdentity = postMode && dialogs.length && articles.length === 1
    && ['message', 'image_only'].includes(extractionMethod) ? (arguments[1] || '') : '';
  return {text: text.trim(), url: permalink?.href || routeIdentity, published_at: publishedAt,
    date_label: dateLabel.trim(), image_url: imageUrls[0] || '', image_urls: imageUrls,
    extraction_method: extractionMethod, truncated: truncated};
}).filter(post => post.text.length <= 30000 && (post.url || post.text.length >= 15));
"""


SCROLL_SCRIPT = ARTICLE_ROOTS_SCRIPT + r"""
const last = articles.at(-1);
let scroller = last?.parentElement;
while (scroller && scroller !== document.body && scroller !== document.documentElement) {
  const style = getComputedStyle(scroller);
  if (/(auto|scroll)/.test(style.overflowY) && scroller.scrollHeight > scroller.clientHeight + 2) break;
  scroller = scroller.parentElement;
}
if (scroller === document.body || scroller === document.documentElement || !scroller) {
  scroller = document.scrollingElement || document.documentElement;
}
const before = scroller.scrollTop;
const height = scroller.clientHeight || innerHeight;
const atEnd = before + height >= scroller.scrollHeight - 24;
// Large jumps can skip Facebook's lazy-load observers. Keep viewport overlap;
// at the bottom, briefly expose the loading edge again on the following pass.
scroller.scrollTop += atEnd ? -height * 0.5 : Math.max(height * 0.8, 240);
return {target: scroller === document.scrollingElement ? 'page' : 'feed',
  moved: Math.abs(scroller.scrollTop - before) > 2,
  loading_edge: atEnd || scroller.scrollTop + height >= scroller.scrollHeight - 24};
"""


def normalize_group_url(url: str) -> str:
    parsed = urlparse(url.strip())
    segments = [part for part in parsed.path.split("/") if part]
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower() not in {"facebook.com", "www.facebook.com", "m.facebook.com"}
        or len(segments) != 2
        or segments[0] != "groups"
        or not segments[1]
    ):
        raise ValueError(f"Expected a Facebook Group URL such as https://www.facebook.com/groups/123: {url}")
    return f"https://www.facebook.com/groups/{segments[1]}"


def load_groups(path: Path) -> list[str]:
    if not path.exists():
        raise ValueError(f"Group list not found: {path}")
    groups = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            group = normalize_group_url(line)
        except ValueError as exc:
            raise ValueError(f"{path}:{line_number}: {exc}") from exc
        if group not in groups:
            groups.append(group)
    if not groups:
        raise ValueError(f"Add at least one Facebook Group URL to {path}")
    return groups


@dataclass
class ScanCounts:
    visible: int = 0
    saved: int = 0
    updated: int = 0
    duplicates: int = 0
    truncated: int = 0
    missing_links: int = 0
    older: int = 0
    unknown_dates: int = 0
    uncertain: int = 0
    fallback_attempts: int = 0
    fallback_recovered: int = 0
    fallback_failed: int = 0
    fallback_budget_skips: int = 0
    fallback_cooldown_skips: int = 0
    known_posts: int = 0
    ignored_image_only: int = 0
    wait_seconds: float = 0.0
    wait_timeouts: int = 0
    stopped_by: str = ""
    chronological_url_retained: bool = False
    scrolls_moved: int = 0
    scroll_target: str = "unknown"
    unknown_date_labels: list[str] = field(default_factory=list)
    eligible_urls: set[str] = field(default_factory=set)
    new_urls: set[str] = field(default_factory=set)


class ImageOnlyPost(RuntimeError):
    """Verified post dialog has photos but no reliable post body; OCR is needed."""
    def __init__(self, post):
        super().__init__('Post contains an image without a readable text body')
        self.post = post


class LoginRequired(RuntimeError):
    """Facebook redirected the scanner to its sign-in page."""


class GroupUnavailable(RuntimeError):
    """This group's feed is unavailable; continue with the other groups."""
    category = 'group_access'


GROUP_ACCESS_SCRIPT = """
return {text: document.body ? document.body.innerText : '',
        buttons: Array.from(document.querySelectorAll('button,[role="button"]'))
          .filter(e => e.getClientRects().length).map(e => e.innerText || e.getAttribute('aria-label') || '')};
"""


def group_access_issue(text, buttons=()):
    text = ' '.join(str(text or '').casefold().split())
    controls = {' '.join(str(button).casefold().split()) for button in buttons}
    pending = {'cancel request', 'cancel join request', 'ביטול בקשה', 'ביטול הבקשה', 'ביטול בקשת הצטרפות', 'ממתין לאישור'}
    if controls & pending or any(phrase in text for phrase in (
        'your request to join is pending', 'your membership request is pending',
        'בקשת ההצטרפות שלך ממתינה', 'בקשתך להצטרף ממתינה', 'בקשת ההצטרפות ממתינה לאישור')):
        return 'Group membership pending: no readable feed yet.'
    private = any(phrase in text for phrase in ('this is a private group', 'private group', 'קבוצה פרטית'))
    join = bool(controls & {'join group', 'request to join', 'הצטרפות לקבוצה', 'הצטרף לקבוצה', 'בקשת הצטרפות'})
    if private and join:
        return 'Group membership required: private feed is not accessible.'
    if any(phrase in text for phrase in ("this content isn't available right now", 'this content is not available right now',
        'this group is no longer available', 'התוכן הזה אינו זמין כרגע', 'התוכן הזה לא זמין כרגע', 'הקבוצה הזו אינה זמינה')):
        return 'Group unavailable: Facebook does not expose this feed.'
    return None


class AccessRestricted(RuntimeError):
    """Facebook requires a security check; automatic collection must stop."""


class BrowserClosed(RuntimeError):
    """The Selenium Chrome window or session was closed."""


def _browser_call(operation, *args):
    try:
        return operation(*args)
    except Exception as exc:
        name = type(exc).__name__
        message = str(exc).lower()
        if name in {"NoSuchWindowException", "InvalidSessionIdException"} or any(
            phrase in message for phrase in (
                "no such window", "invalid session id", "chrome not reachable",
                "disconnected: not connected to devtools", "target window already closed"
            )
        ):
            raise BrowserClosed("The Chrome window was closed; scanner stopped.") from exc
        raise


def _pause(driver, seconds: float) -> None:
    """Wait while noticing a closed browser within roughly two seconds."""
    deadline = time.monotonic() + seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(2.0, remaining))
        try:
            handles = _browser_call(lambda: driver.window_handles)
        except AttributeError:  # Minimal fake drivers used in unit tests.
            return
        if not handles:
            raise BrowserClosed("The Chrome window was closed; scanner stopped.")


def _dismiss_content_info_dialog(driver) -> None:
    """Close the Facebook content-info popup before it blocks feed scrolling."""
    state = _browser_call(driver.execute_script, DISMISS_CONTENT_INFO_SCRIPT)
    if state not in ("closed", "present"):
        return
    if state == "closed":
        _pause(driver, 0.2)
        state = _browser_call(driver.execute_script, DISMISS_CONTENT_INFO_SCRIPT)
        if state not in ("closed", "present"):
            return
    from selenium.webdriver.common.keys import Keys
    _browser_call(lambda: driver.switch_to.active_element.send_keys(Keys.ESCAPE))
    _pause(driver, 0.3)
    if _browser_call(driver.execute_script, DISMISS_CONTENT_INFO_SCRIPT) in ("closed", "present"):
        raise RuntimeError("Facebook content-info popup blocked the group feed.")


def _post_quality_issue(post: dict) -> str | None:
    text = str(post.get('text') or '').strip()
    if post.get('extraction_method') == 'image_only':
        return 'image_only'
    if post.get('truncated') or re.search(
            r'(?:…|\.{3})\s*(?:עוד|ראה עוד|הצג עוד|See more)\s*$', text, re.I):
        return 'truncated'
    if not 15 <= len(text) <= 30000 or post.get('extraction_method') == 'text_block':
        return 'uncertain'
    return None


def _post_signature(posts):
    return tuple((post.get('url'), post.get('text'), post.get('truncated'),
                  post.get('extraction_method'), post.get('published_at'), post.get('date_label'),
                  tuple(post.get('image_urls') or [])) for post in posts)


def _wait_for_posts(driver, timeout: float, *, previous_urls=None, target_url=None):
    """Wait for linked content to stabilize; image-only dialogs get a loading grace.

    The deadline bounds loading, not how long a Facebook request itself can take.
    A changed URL set works even when Facebook removes older cards from the DOM.
    """
    start = time.monotonic()
    stable_since = start
    signature = None
    posts = []
    while True:
        try:
            if not _browser_call(lambda: driver.window_handles):
                raise BrowserClosed('The Chrome window was closed; scanner stopped.')
        except AttributeError:  # Minimal test drivers.
            pass
        current_url = _browser_call(lambda: driver.current_url)
        route = urlparse(current_url).path.rstrip('/')
        if route in {'/checkpoint','/challenge'} or route.startswith(('/checkpoint/','/challenge/')):
            raise AccessRestricted('Facebook requires a security check; resolve it manually before rerunning.')
        if 'facebook.com/login' in current_url:
            raise LoginRequired('Facebook redirected to its sign-in page.')
        _dismiss_content_info_dialog(driver)
        args = ('post', target_url) if target_url else ()
        expanded = _browser_call(driver.execute_script, EXPAND_SCRIPT, *args)
        posts = _browser_call(driver.execute_script, POSTS_SCRIPT, *args) or []
        if target_url:
            posts = [post for post in posts if scan_state.post_id(post.get('url', ''))
                     and scan_state.post_id(post.get('url', '')) == scan_state.post_id(target_url)]
        now = time.monotonic()
        current_signature = _post_signature(posts)
        if signature != current_signature or expanded:
            signature = current_signature
            stable_since = now
        links = {permalink_from_browser(post.get('url', '')) for post in posts} - {None, ''}
        ready = bool(links if previous_urls is None else links - previous_urls)
        if target_url:
            ready = ready and any(_post_quality_issue(post) in (None, 'image_only') for post in posts)
        image_only = bool(target_url and posts and
                          all(_post_quality_issue(post) == 'image_only' for post in posts))
        stable_seconds, minimum_seconds = (3.0, 5.0) if image_only else (1.0, 2.0)
        if ready and now - stable_since >= stable_seconds and now - start >= minimum_seconds:
            return posts, now - start, False
        if now - start >= timeout:
            return posts, now - start, True
        _pause(driver, min(0.5, timeout - (now - start)))


def _read_permalink(driver, url, timeout):
    """Read only the requested post in a temporary tab; preserve the feed DOM."""
    feed = _browser_call(lambda: driver.current_window_handle)
    detail = None
    try:
        _browser_call(lambda: driver.switch_to.new_window('tab'))
        detail = _browser_call(lambda: driver.current_window_handle)
        _browser_call(driver.get, url)
        posts, _, _ = _wait_for_posts(driver, timeout, target_url=url)
        # Both the loaded route and the extracted post link must identify the target.
        if scan_state.post_id(_browser_call(lambda: driver.current_url)) != scan_state.post_id(url):
            return None
        complete = next((post for post in posts if _post_quality_issue(post) is None), None)
        if complete:
            return complete
        photo_post = next((post for post in posts if _post_quality_issue(post) == 'image_only'), None)
        if photo_post:
            raise ImageOnlyPost(photo_post)
        return None
    finally:
        handles = _browser_call(lambda: driver.window_handles)
        if feed not in handles:
            raise BrowserClosed('The group Chrome tab was closed; scanner stopped.')
        try:
            if detail and detail != feed and detail in handles:
                _browser_call(lambda: driver.switch_to.window(detail))
                _browser_call(driver.close)
        finally:
            _browser_call(lambda: driver.switch_to.window(feed))


def parse_post_time(post: dict, now: datetime) -> datetime | None:
    raw = str(post.get("published_at") or "").strip()
    if raw:
        try:
            if re.fullmatch(r"\d{10}(?:\d{3})?", raw):
                value = int(raw)
                return datetime.fromtimestamp(value / (1000 if len(raw) == 13 else 1), timezone.utc)
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed.astimezone(timezone.utc)
        except (ValueError, OverflowError):
            pass
    label = str(post.get("date_label") or "").strip().lower()
    label = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", label)
    match = re.search(r"\b(\d+)\s*(minutes?|mins?|hours?|hrs?|days?|weeks?|[mhdw])\b", label)
    if match:
        units = match.group(2)[0]
        minutes = {"m": 1, "h": 60, "d": 1440, "w": 10080}[units]
        return now - timedelta(minutes=int(match.group(1)) * minutes)
    match = re.search(
        r"(?:לפני\s*)?(\d+)\s*(דקה|דקות|שעה|שעות|יום|ימים|שבוע|שבועות|חודש|חודשים)(?!\w)",
        label,
    )
    if match:
        word = match.group(2)
        minutes = (1 if word in {"דקה", "דקות"} else
                   60 if word in {"שעה", "שעות"} else
                   1440 if word in {"יום", "ימים"} else
                   10080 if word in {"שבוע", "שבועות"} else 43200)
        return now - timedelta(minutes=int(match.group(1)) * minutes)
    for phrase, minutes in (("לפני דקה", 1), ("לפני שעה", 60),
                            ("לפני יום", 1440), ("לפני שבוע", 10080)):
        if phrase in label:
            return now - timedelta(minutes=minutes)
    if label in {"yesterday", "אתמול"}:
        return now - timedelta(days=1)
    return None


def scan_group(driver, conn, group_url: str, *, scrolls: int = 50,
               pause_seconds: float = 20.0, max_posts: int = 100,
               max_age_days: int = 7, assume_newest_first: bool = False,
               request_newest: bool = True,
               known_post_streak: int = 8,
               post_fallback_limit: int = 10,
               post_fallback_failures: int = 2,
               progress: Callable[[ScanCounts], None] | None = None) -> ScanCounts:
    """Scan up to max_posts linked posts, with a bounded number of scrolls."""
    counts = ScanCounts()
    scan_state.ensure(conn)
    # Facebook object IDs survive /posts, /permalink, story and group-alias routes.
    # The existing stored URL remains the canonical destination for recaptures.
    known_urls = {scan_state.post_id(row[0]): row[0] for row in conn.execute(
        "SELECT post_url FROM listings WHERE source='facebook_group_scan' AND post_url IS NOT NULL")}
    fallback_failures = 0
    seen_content: set[tuple] = set()
    seen_urls: set[str] = set()
    unlinked_seen: set[str] = set()
    older_urls: set[str] = set()
    unknown_date_urls: set[str] = set()
    truncated_urls: set[str] = set()
    uncertain_urls: set[str] = set()
    fallback_seen: set[str] = set()
    ignored_urls: set[str] = set()
    recovered_posts: dict[str, dict] = {}
    cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
    scan_url = f"{group_url}/?sorting_setting=CHRONOLOGICAL" if request_newest else group_url
    _browser_call(driver.get, scan_url)
    posts, waited, timed_out = _wait_for_posts(driver, pause_seconds)
    counts.wait_seconds += waited
    counts.wait_timeouts += int(timed_out)
    if not any(permalink_from_browser(str(post.get('url') or '')) for post in posts):
        access = _browser_call(driver.execute_script, GROUP_ACCESS_SCRIPT)
        if isinstance(access, dict):
            issue = group_access_issue(access.get('text'), access.get('buttons') or ())
            if issue:
                failure = GroupUnavailable(issue)
                failure.scan_counts = counts
                raise failure
        counts.missing_links = len({str(post.get('text') or '').strip() for post in posts
                                   if 15 <= len(str(post.get('text') or '').strip()) <= 30000})
        counts.stopped_by = 'no linked posts after initial loading timeout'
        return counts
    current_url = _browser_call(lambda: driver.current_url)
    if "facebook.com/login" in current_url:
        raise LoginRequired("Facebook redirected to its sign-in page.")
    from .group_metadata import remember
    remember(conn, group_url, _browser_call(lambda: driver.execute_script('return document.title')))
    counts.chronological_url_retained = (
        parse_qs(urlparse(current_url).query).get("sorting_setting") == ["CHRONOLOGICAL"]
    )
    stale_passes = 0
    loading_edge = True
    stalled_scrolls = 0
    old_streak = 0
    consecutive_known = 0
    recent_seen = False
    for pass_number in range(scrolls + 1):
        newly_seen = 0
        for post in posts:
            text = str(post.get("text", "")).strip()
            url = permalink_from_browser(str(post.get("url", "")))
            if not url:
                if 15 <= len(text) <= 30000 and text not in unlinked_seen:
                    unlinked_seen.add(text)
                    counts.missing_links += 1
                continue
            identifier = scan_state.post_id(url)
            url = known_urls.get(identifier, url)
            previously_ignored = scan_state.ignored(conn, url, post)
            image_url = str(post.get("image_url") or "")
            image_urls = [str(value) for value in (post.get("image_urls") or []) if isinstance(value, str)]
            key = (text, url, tuple(image_urls) if image_urls else (image_url,),
                   post.get('extraction_method'), bool(post.get('truncated')),
                   post.get('published_at'), post.get('date_label'))
            if key in seen_content:
                continue
            seen_content.add(key)
            if url not in seen_urls:
                if counts.visible >= max_posts:
                    counts.stopped_by = f"{max_posts} post limit"
                    return counts
                seen_urls.add(url)
                newly_seen += 1
                counts.visible += 1
                is_known = identifier in known_urls or previously_ignored
                counts.known_posts += int(is_known)
                consecutive_known = consecutive_known + 1 if is_known else 0
                published = parse_post_time(post, datetime.now(timezone.utc))
                if published is None:
                    unknown_date_urls.add(url)
                    counts.unknown_dates = len(unknown_date_urls)
                    label = str(post.get("date_label") or "").strip()
                    example = (label[:80] + "…") if len(label) > 80 else (label or "(empty)")
                    if example not in counts.unknown_date_labels and len(counts.unknown_date_labels) < 5:
                        counts.unknown_date_labels.append(example)
                    old_streak = 0
                elif published < cutoff:
                    counts.older += 1
                    older_urls.add(url)
                    old_streak += 1
                    if assume_newest_first and recent_seen and old_streak >= 3:
                        counts.stopped_by = f"{max_age_days}-day cutoff after 3 older posts"
                        return counts
                else:
                    recent_seen = True
                    old_streak = 0
            if url in older_urls:
                continue
            issue = _post_quality_issue(post)
            if issue == 'image_only' or (issue and previously_ignored):
                scan_state.ignore_image_only(conn, url, post)
                ignored_urls.add(url)
                counts.ignored_image_only = len(ignored_urls)
                truncated_urls.discard(url); uncertain_urls.discard(url)
                counts.truncated = len(truncated_urls); counts.uncertain = len(uncertain_urls)
                continue
            if issue and url in recovered_posts:
                post = recovered_posts[url]
                issue = None
            if issue and url not in fallback_seen:
                fallback_seen.add(url)
                scan_state.record_issue(conn, group_url, url, post, issue)
                if scan_state.cooling_down(conn, url, post):
                    counts.fallback_cooldown_skips += 1
                elif (counts.fallback_attempts >= post_fallback_limit or
                      (post_fallback_failures and fallback_failures >= post_fallback_failures)):
                    counts.fallback_budget_skips += 1
                else:
                    counts.fallback_attempts += 1
                    try:
                        recovered = _read_permalink(driver, url, pause_seconds)
                    except ImageOnlyPost:
                        scan_state.ignore_image_only(conn, url, post)
                        ignored_urls.add(url)
                        counts.ignored_image_only = len(ignored_urls)
                        truncated_urls.discard(url); uncertain_urls.discard(url)
                        counts.truncated = len(truncated_urls); counts.uncertain = len(uncertain_urls)
                        continue
                    except (BrowserClosed, LoginRequired, AccessRestricted):
                        raise
                    except Exception:
                        recovered = None
                    if recovered:
                        counts.fallback_recovered += 1
                        fallback_failures = 0
                        recovered_posts[url] = recovered
                        post = recovered
                        issue = None
                    else:
                        counts.fallback_failed += 1
                        fallback_failures += 1
                        scan_state.record_issue(conn, group_url, url, post, issue, failed=True)
                    if progress:
                        progress(counts)
            if not issue:
                scan_state.resolved(conn, url)
            if url in unknown_date_urls:
                recovered_time = parse_post_time(post, datetime.now(timezone.utc))
                if recovered_time is not None:
                    unknown_date_urls.discard(url)
                    counts.unknown_dates = len(unknown_date_urls)
                    if not unknown_date_urls:
                        counts.unknown_date_labels.clear()
                    if recovered_time < cutoff:
                        older_urls.add(url)
                        counts.older += 1
                    else:
                        recent_seen = True
            if issue:
                (truncated_urls if issue == 'truncated' else uncertain_urls).add(url)
                (uncertain_urls if issue == 'truncated' else truncated_urls).discard(url)
            else:
                truncated_urls.discard(url)
                uncertain_urls.discard(url)
            counts.truncated = len(truncated_urls)
            counts.uncertain = len(uncertain_urls)
            if issue or url in older_urls:
                continue
            text = str(post.get('text') or '').strip()
            # Preserve photos already visible in the feed alongside detail photos.
            image_urls = list(dict.fromkeys(list(post.get('image_urls') or []) + image_urls))[:6]
            image_url = post.get('image_url') or image_url
            counts.eligible_urls.add(url)
            result = capture(conn, text, url, source="facebook_group_scan",
                             update_existing=True, defer_match=True,
                             image_url=image_url, image_urls=image_urls)
            if result.inserted:
                counts.saved += 1
                counts.new_urls.add(url)
            elif result.updated:
                counts.updated += 1
            else:
                counts.duplicates += 1
        if (known_post_streak and counts.chronological_url_retained and pass_number >= 1
                and consecutive_known >= known_post_streak):
            counts.stopped_by = f"{known_post_streak} previously saved posts in a row"
            break
        # Crossing already loaded tall cards does not mean the feed is exhausted.
        stale_passes = stale_passes + 1 if newly_seen == 0 and (loading_edge or stalled_scrolls) else 0
        if stale_passes >= 3:
            counts.stopped_by = ("feed did not move after 3 scrolls" if stalled_scrolls >= 3
                                 else "no new posts after 3 scrolls")
            break
        if pass_number < scrolls:
            _dismiss_content_info_dialog(driver)
            movement = _browser_call(driver.execute_script, SCROLL_SCRIPT)
            if isinstance(movement, dict):
                loading_edge = bool(movement.get('loading_edge', True))
                counts.scroll_target = str(movement.get("target", "unknown"))
                if movement.get("moved"):
                    counts.scrolls_moved += 1
                    stalled_scrolls = 0
                else:
                    stalled_scrolls += 1
            if progress and (pass_number + 1) % 2 == 0:
                progress(counts)
            previous_urls = {permalink_from_browser(post.get('url', '')) for post in posts}
            posts, waited, timed_out = _wait_for_posts(
                driver, pause_seconds, previous_urls=previous_urls if loading_edge else None)
            counts.wait_seconds += waited
            counts.wait_timeouts += int(timed_out)
    if not counts.stopped_by:
        counts.stopped_by = f"{scrolls} scroll limit"
    return counts
