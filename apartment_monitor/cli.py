"""macOS CLI: interactive Selenium browser + user-directed clipboard capture."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import os
import json
import time
from pathlib import Path
import select
import subprocess
import sys
import webbrowser

from .store import connect, capture, pending_alerts, mark_alerted, recent, record_scan_run, scan_stats, scan_daily_stats
from .telegram import send_message, send_photo, send_document, render_listing, find_private_chat_id
from .scanner import AccessRestricted, BrowserClosed, GroupUnavailable, LoginRequired, _pause, load_groups, scan_group
from .review import (review_urls, current_reviews, ensure_review_table, criteria_hash,
                     queue_review_urls, review_queue_stats, batch_run_stats)
from .report import render_report, _group_rows
from .report_images import embed_report_images
from .report_scope import window_urls, remember_scan, latest_new_urls
from . import favorites, telemetry
from .properties import sync_properties, seed_alerts, alert_facts, property_urls

BASE_DIR = Path(__file__).resolve().parent.parent


def setup_env() -> None:
    # Import python-dotenv when installed; the core and unit tests work without it.
    try:
        from dotenv import load_dotenv
        load_dotenv(BASE_DIR / ".env")
    except ImportError:
        pass


def data_dir() -> Path:
    setting = os.environ.get("APARTMENT_MONITOR_DATA_DIR", "").strip()
    return Path(setting).expanduser() if setting else Path.home() / "Library" / "Application Support" / "TelAvivApartmentMonitor"


@contextmanager
def chrome_profile_lock():
    """Keep scheduled and manual sessions from sharing the Chrome profile."""
    lock_path = data_dir() / "chrome-profile.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another monitor browser or scan is already running.") from exc
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def copy_from_clipboard() -> str:
    # macOS native clipboard. No clipboard polling or background collection.
    proc = subprocess.run(["pbpaste"], text=True, capture_output=True, check=True)
    return proc.stdout


def show_result(result) -> None:
    parsed = result.parsed
    print(f"Listing #{result.item_id}: {'SAVED' if result.inserted else 'DUPLICATE'}")
    print(f"  Price: {parsed.price_ils} ILS | Rooms: {parsed.rooms} | "
          f"Area: {parsed.neighborhood} | Broker: {parsed.broker_status}")
    print(f"  Decision: {'MATCH' if parsed.is_match else 'REVIEW / NOT MATCHED'}")
    if parsed.reasons:
        print("  Reasons: " + "; ".join(parsed.reasons))
    if not result.url:
        print("  Note: no individual post permalink saved. Open the post itself before capture to include its link.")


def notify_pending(conn) -> None:
    database = conn.execute('PRAGMA database_list').fetchone()[2]
    with Path(database).with_suffix('.telegram.lock').open('a+') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('  Another Telegram alert sender is active; pending alerts will be picked up later.')
            return
        try:
            _notify_pending(conn)
            if os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID"):
                favorites.notify_updates(conn)
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _notify_pending(conn) -> None:
    ensure_review_table(conn)
    with conn:
        sync_properties(conn)
        seed_alerts(conn)
    pending = pending_alerts(conn)
    if not pending:
        return
    rubric_hash = criteria_hash()
    groups = {}
    favorite_ids = favorites.favorite_ids(conn)
    from .interest import ids as dismissed_ids
    dismissed=dismissed_ids(conn)
    for row in pending:
        if row["id"] in favorite_ids or row["id"] in dismissed:
            continue
        review = conn.execute("""SELECT * FROM ai_reviews WHERE listing_id=?
            AND text_hash=? AND criteria_hash=? AND verdict IN ('match','stretch')""",
            (row["id"], row["text_hash"], rubric_hash)).fetchone()
        if review is not None and review["deal_quality"] not in {"strong", "fair"}:
            continue
        if row["source"] in {"facebook_group_scan", "telegram_yad2", "telegram_alert", "yad2_feed"} and review is None:
            continue
        prop = conn.execute('SELECT property_id FROM property_posts WHERE listing_id=?',
                            (row['id'],)).fetchone()[0]
        groups.setdefault((prop, alert_facts(row, review)), []).append((row, review))
    already_alerted = {row[0] for row in conn.execute(
        "SELECT DISTINCT text_hash FROM listings WHERE alerted_at IS NOT NULL")}
    active = []
    for (prop, facts), copies in groups.items():
        latest = conn.execute("""SELECT l.* FROM listings l JOIN property_posts p ON p.listing_id=l.id
            WHERE p.property_id=? ORDER BY p.content_updated_at DESC,l.id DESC LIMIT 1""", (prop,)).fetchone()
        latest_review = conn.execute("""SELECT * FROM ai_reviews WHERE listing_id=?
            AND text_hash=? AND criteria_hash=?""",
            (latest['id'], latest['text_hash'], rubric_hash)).fetchone()
        if latest['source'] in {'facebook_group_scan','telegram_yad2','telegram_alert','yad2_feed'} and latest_review is None:
            continue
        if latest_review is not None and latest_review['deal_quality'] not in {'strong', 'fair'}:
            continue
        from .listing_status import unavailable_evidence
        from .quality import inspect_rows
        queued_refresh=conn.execute('''SELECT 1 FROM review_refresh_requests q JOIN property_posts p
            ON p.listing_id=q.listing_id WHERE p.property_id=? LIMIT 1''',(prop,)).fetchone()
        if queued_refresh or unavailable_evidence(latest['raw_text']):
            continue
        if latest_review and any(issue['blocking'] for issue in inspect_rows([dict(latest)|dict(latest_review)])[latest['id']]):
            continue
        if not latest['is_match'] or alert_facts(latest, latest_review) != facts:
            continue  # An older ad must not alert outdated terms or override a newer rejection.
        delivered = conn.execute('SELECT 1 FROM property_alerts WHERE property_id=? AND facts_hash=?',
                                 (prop, facts)).fetchone()
        if delivered or any(row['text_hash'] in already_alerted for row, _ in copies):
            for row, _ in copies:
                mark_alerted(conn, row['id'])
            continue
        active.append((prop, facts, copies, latest, latest_review))
    if not active:
        return
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        print(f"  {len(active)} distinct match(es) pending Telegram configuration; run 'retry-alerts' later.")
        return
    for prop, facts, copies, latest, review in active:
        row = dict(latest)
        if not row['image_url']:
            row['image_url'] = next((copy['image_url'] for copy, _ in copies if copy['image_url']), None)
        try:
            send_listing_to_telegram(row, review, reply_markup=favorites.keyboard_for(conn,row))
        except Exception as exc:
            telemetry.error("telegram_alert_failed",exc,listing_id=row["id"])
            print(f"  Telegram alert for #{row['id']} failed: {exc}", file=sys.stderr)
        else:
            with conn:
                now = datetime.now(timezone.utc).isoformat()
                conn.execute("""INSERT OR IGNORE INTO property_alerts
                    (property_id,facts_hash,listing_id,alerted_at) VALUES (?,?,?,?)""",
                    (prop, facts, row['id'], now))
                conn.executemany('UPDATE listings SET alerted_at=? WHERE id=?',
                                 [(now, copy['id']) for copy, _ in copies])
            print(f"  Telegram alert delivered for #{row['id']} ({len(copies)} matching post(s))")


def send_listing_to_telegram(row, review=None, *, reply_markup=None, heading=None, check_note=None) -> None:
    """Deliver a listing with its photo when Telegram can fetch it."""
    message = render_listing(row, review, heading=heading, check_note=check_note)
    if row["image_url"]:
        try:
            send_photo(row["image_url"], message, reply_markup=reply_markup)
            return
        except Exception as exc:
            print(f"  Telegram photo for #{row['id']} unavailable ({exc}); sending text.",
                  file=sys.stderr)
    send_message(message, reply_markup=reply_markup)


def send_listing_preview(conn, listing_id: int | None = None) -> int:
    """Resend one reviewed match without changing its alert status."""
    ensure_review_table(conn)
    query = """SELECT l.id FROM listings l JOIN ai_reviews r ON r.listing_id=l.id
        WHERE r.text_hash=l.text_hash AND r.criteria_hash=?
          AND r.verdict IN ('match','stretch')"""
    params: list = [criteria_hash()]
    if listing_id is not None:
        query += " AND l.id=?"
        params.append(listing_id)
    query += " ORDER BY CASE WHEN l.image_url IS NOT NULL AND l.image_url!='' THEN 0 ELSE 1 END, l.id DESC LIMIT 1"
    found = conn.execute(query, params).fetchone()
    if found is None:
        raise RuntimeError("No current reviewed match found for Telegram preview")
    row = conn.execute("SELECT * FROM listings WHERE id=?", (found[0],)).fetchone()
    review = conn.execute("SELECT * FROM ai_reviews WHERE listing_id=?", (found[0],)).fetchone()
    send_listing_to_telegram(row, review, reply_markup=favorites.keyboard_for(conn,row))
    return int(found[0])


def send_report_to_telegram(path: Path, caption: str) -> None:
    with path.with_suffix('.delivery.lock').open('a+') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError('דוח כבר נמצא בהכנה לשליחה') from None
        attachment, embedded, unavailable = embed_report_images(
            path, path.with_name("report-telegram.html"), cache_dir=data_dir() / "photo-cache",
            include_originals=False, health_source=path.with_name("health.html"))
        send_document(attachment, caption)
        print(f"  Telegram HTML report delivered with {embedded} embedded photo(s)"
              + (f"; {unavailable} could not be embedded." if unavailable else "."))


def capture_text(conn, text: str, url: str = "") -> None:
    result = capture(conn, text, url)
    show_result(result)
    if result.inserted and result.parsed.is_match:
        notify_pending(conn)


def browser_session(conn) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("This browser capture walkthrough is configured for macOS.")
    try:
        from selenium import webdriver
    except ImportError:
        raise RuntimeError("Selenium missing. Run: python -m pip install -r requirements.txt") from None
    profile = data_dir() / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    options = webdriver.ChromeOptions()
    options.add_argument(f"--user-data-dir={profile.resolve()}")
    options.add_argument("--profile-directory=Default")
    options.add_argument("--lang=he-IL")
    print(f"Opening a dedicated Chrome profile at {profile}")
    print("Close any earlier monitor Chrome window before restarting this command.")
    driver = webdriver.Chrome(options=options)  # Selenium Manager finds ChromeDriver.
    try:
        driver.get("https://www.facebook.com/")
        print("\nMANUAL CAPTURE: Log in using the Chrome window yourself.")
        print("1. Browse a rental group manually and open ONE post (click its timestamp).")
        print("2. Select the post's text and press Command+C in Chrome.")
        print("3. Switch to this Terminal and press Enter to save it.")
        print("Nothing scans, scrolls or reads Facebook automatically.")
        while True:
            try:
                command = input("\n[Enter] Capture copied text  |  q Quit > ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                break
            if command == "q":
                break
            if command != "":
                print("Unknown command. Press Enter to capture, or q to quit.")
                continue
            try:
                text = copy_from_clipboard()
                url = driver.current_url
                capture_text(conn, text, url)
            except Exception as exc:
                print(f"Capture failed: {exc}", file=sys.stderr)
    finally:
        driver.quit()


def prompt_while_browser_open(driver, message: str) -> str:
    """Read a Terminal line while noticing if the user closes Chrome."""
    print(message, end="", flush=True)
    while True:
        _pause(driver, 0.01)
        if select.select([sys.stdin], [], [], 2.0)[0]:
            line = sys.stdin.readline()
            if not line:
                raise EOFError("Terminal input closed")
            return line


def scan_with_login(driver, conn, group, *, scrolls, pause_seconds, interactive,
                    max_posts=100, max_age_days=7, assume_newest_first=False,
                    request_newest=True, known_post_streak=8,
                    post_fallback_limit=10, post_fallback_failures=2,
                    prompt=None, progress=None):
    """Give a person time to sign in when a visible scan finds no posts."""
    while True:
        counts = None
        try:
            counts = scan_group(driver, conn, group, scrolls=scrolls,
                                pause_seconds=pause_seconds, max_posts=max_posts,
                                max_age_days=max_age_days,
                                assume_newest_first=assume_newest_first,
                                request_newest=request_newest,
                                known_post_streak=known_post_streak,
                                post_fallback_limit=post_fallback_limit,
                                post_fallback_failures=post_fallback_failures,
                                progress=progress)
        except LoginRequired as exc:
            reason = str(exc)
        else:
            if counts.visible and counts.truncated + counts.uncertain < counts.visible:
                return counts
            if counts.visible:
                reason = "No linked post yielded reliable, complete text within the date cutoff."
            elif counts.missing_links:
                reason = "Posts appeared, but none had a recognizable individual-post link."
            else:
                reason = "No readable posts appeared in the group feed."
            # Only a real login redirect needs a person. Empty/gated/unreadable
            # group feeds must not hold up the remaining configured groups.
            failure = GroupUnavailable(f"Group unavailable: {reason}")
            failure.scan_counts = counts
            raise failure
        if not interactive:
            failure = RuntimeError(f"{reason} Run a visible scan to sign in or check the page layout.")
            failure.scan_counts = counts
            raise failure
        print(f"  {reason} Sign in or wait for the group feed in the Chrome window.")
        read_line = prompt or (lambda message: prompt_while_browser_open(driver, message))
        answer = read_line("  Press Enter when the feed is ready, or q to stop > ").strip().lower()
        if answer == "q":
            raise KeyboardInterrupt


def scan_session(conn, args, *, groups_override=None, collect_only=False,
                 on_group_start=None, on_group_end=None, resume_groups=(),
                 refresh_favorites=True, favorites_key=None) -> set[str] | None:
    if sys.platform != "darwin":
        raise RuntimeError("This Chrome profile is configured for macOS.")
    try:
        from selenium import webdriver
    except ImportError:
        raise RuntimeError("Selenium missing. Run: python -m pip install -r requirements.txt") from None
    groups = list(groups_override) if groups_override is not None else load_groups(args.groups_file)
    profile = data_dir() / "chrome-profile"
    profile.mkdir(parents=True, exist_ok=True)
    options = webdriver.ChromeOptions()
    options.add_argument(f"--user-data-dir={profile.resolve()}")
    options.add_argument("--profile-directory=Default")
    options.add_argument("--lang=he-IL")
    if args.headless:
        options.add_argument("--headless=new")
        options.add_argument('--window-size=1280,1000')
    print(f"Scanning {len(groups)} group(s) with Chrome profile {profile}")
    print("Close any other monitor Chrome window before starting this scan.")
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(45)
    final_urls: set[str] | None = None
    scan_failure = None
    try:
        while True:
            groups = list(groups_override) if groups_override is not None else load_groups(args.groups_file)
            failures = 0
            cycle_urls: set[str] = set()
            cycle_new_urls: set[str] = set()
            cycle_started_at = datetime.now(timezone.utc).isoformat()
            for group in groups:
                if on_group_start:
                    on_group_start(group)
                print(f"Checking {group}")
                telemetry.event("group_scan_started",group_url=group)
                started_at = datetime.now(timezone.utc).isoformat()
                try:
                    counts = scan_with_login(driver, conn, group, scrolls=args.scrolls,
                                             pause_seconds=args.pause_seconds,
                                             max_posts=args.max_posts,
                                             max_age_days=args.max_age_days,
                                             assume_newest_first=args.assume_newest_first,
                                             request_newest=not args.no_request_newest,
                                             known_post_streak=0 if getattr(args, "deep_scan", False) or group in resume_groups else args.known_post_streak,
                                             post_fallback_limit=getattr(args, 'post_fallback_limit', 10),
                                             post_fallback_failures=getattr(args, 'post_fallback_failures', 2),
                                             interactive=not args.headless and sys.stdin.isatty(),
                                             progress=lambda current: print(
                                                 f"  Progress: {current.visible} post(s) seen, "
                                                 f"{current.saved} saved, "
                                                 f"{current.scrolls_moved} scroll(s) moved; "
                                                 f"fallbacks {current.fallback_recovered}/{current.fallback_attempts} recovered.",
                                                 flush=True))
                except GroupUnavailable as exc:
                    record_scan_run(conn, group, started_at, counts=getattr(exc, 'scan_counts', None), error=str(exc))
                    telemetry.error('group_scan_skipped', exc, group_url=group)
                    if on_group_end:
                        on_group_end(group, 'skipped', getattr(exc, 'scan_counts', None), str(exc))
                    failures += 1
                    print(f"  Skipping group: {exc}", flush=True)
                    continue
                except (BrowserClosed, AccessRestricted) as exc:
                    record_scan_run(conn, group, started_at, error=str(exc))
                    raise
                except Exception as exc:
                    record_scan_run(conn, group, started_at,
                                    counts=getattr(exc, 'scan_counts', None), error=str(exc))
                    failures += 1
                    if on_group_end:
                        on_group_end(group, 'failed', getattr(exc, 'scan_counts', None), str(exc))
                    print(f"  Scan failed: {exc}", file=sys.stderr)
                    continue
                record_scan_run(conn, group, started_at, counts=counts)
                if on_group_end:
                    on_group_end(group, 'done', counts, None)
                print(f"  Saw {counts.visible} post(s); saved {counts.saved}, "
                      f"updated {counts.updated}, "
                      f"duplicates {counts.duplicates}, known posts {counts.known_posts}, older than cutoff {counts.older}, "
                      f"unknown dates {counts.unknown_dates}, missing links {counts.missing_links}, "
                      f"still truncated {counts.truncated}. Stopped: {counts.stopped_by}. "
                      f"Scroll target: {counts.scroll_target}; moved {counts.scrolls_moved} time(s). "
                      f"Chronological URL retained: {counts.chronological_url_retained}.")
                print(f"  Extraction: {counts.fallback_recovered}/{counts.fallback_attempts} permalink "
                      f"fallback(s) recovered, {counts.fallback_failed} failed; "
                      f"{counts.uncertain} uncertain post(s) skipped, {counts.ignored_image_only} image-only ignored. "
                      f"Recovery skipped: {counts.fallback_budget_skips} budget, {counts.fallback_cooldown_skips} cooldown. "
                      f"Feed waits: {counts.wait_seconds:.1f}s, {counts.wait_timeouts} timeout(s).")
                if counts.unknown_date_labels:
                    print(f"  Unreadable date label examples: {counts.unknown_date_labels!r}")
                cycle_urls.update(counts.eligible_urls)
                cycle_new_urls.update(counts.new_urls)
            if refresh_favorites:
                if favorites_key and on_group_start:
                    on_group_start(favorites_key)
                try:
                    cycle_urls.update(favorites.refresh(conn, driver, args.pause_seconds))
                    if favorites_key and on_group_end:
                        on_group_end(favorites_key, 'done', None, None)
                except LoginRequired as exc:
                    print("  Favorite refresh needs Facebook login; saved availability is unchanged.", flush=True)
                    if favorites_key and on_group_end:
                        on_group_end(favorites_key, 'failed', None, str(exc))
            if groups and failures == len(groups):
                scan_failure = 'No group yielded readable posts; check login, group access, and page layout.'
                final_urls = cycle_urls
                break
            if not collect_only:
                remember_scan(conn, started_at=cycle_started_at, new_urls=cycle_new_urls)
            if args.interval_minutes == 0:
                final_urls = cycle_urls
                break
            review_and_report(conn, cycle_urls, open_browser=not args.no_open_report,
                              report_days=getattr(args, "report_days", 7))
            print(f"Next scan in {args.interval_minutes:g} minutes. Press Ctrl+C to stop.")
            _pause(driver, args.interval_minutes * 60)
    except KeyboardInterrupt:
        print("\nScanner stopped.")
        if collect_only:
            raise
    except BrowserClosed:
        print("\nScanner stopped because the Chrome window closed.")
        if collect_only:
            raise
    except AccessRestricted as exc:
        print(f"\nScanner stopped: {exc}")
        if collect_only:
            raise
        final_urls = cycle_urls
        scan_failure = str(exc)
    finally:
        try:
            driver.quit()
        except Exception:
            pass  # The window may already have been closed by the user.
    if collect_only:
        return final_urls or set()
    if final_urls is not None:
        review_and_report(conn, final_urls, open_browser=not args.no_open_report,
                          report_days=getattr(args, "report_days", 7))
    if scan_failure:
        raise RuntimeError(scan_failure)


def health_html(conn,days=7):
    from .health import collect,render
    return render(collect(conn,days=days))


def review_and_report(conn, urls: set[str], *, open_browser: bool,
                      report_days: int = 7, limit: int | None = None) -> list[str]:
    selected = window_urls(conn, days=report_days, limit=limit)
    selected |= favorites.urls(conn)
    work_urls = queue_review_urls(conn, property_urls(conn, selected) | urls)
    backlog = len(work_urls - selected)
    print(f"Codex review: {len(selected)} saved post(s) in the last {report_days} days or favorited; "
          f"{len(work_urls)} post(s) selected or queued for review.", flush=True)
    errors: list[str] = []
    reviewed = 0
    try:
        reviewed, errors = review_urls(conn, work_urls, on_batch_complete=lambda: notify_pending(conn))
        print(f"  {reviewed} new AI review(s); {len(errors)} batch error(s).", flush=True)
    except Exception as exc:
        errors = [f"Codex review failed: {exc}"]
    urls = property_urls(conn, selected)
    if reviewed:
        from .post_types import classify_rejections
        _,classification_errors=classify_rejections(conn,current_reviews(conn,urls))
        errors.extend(classification_errors)
    linked = len(urls) - len(selected)
    rows = favorites.annotate(conn, current_reviews(conn, urls))
    notes = ([f'Also processed {backlog} queued/selected post(s) outside the report selection.'] if backlog else [])
    from .coverage import note as coverage_note
    if (coverage:=coverage_note(conn)):notes.append(coverage)
    if linked:
        notes.append(f'Includes {linked} related source post(s), which may be older than the report window.')
    if limit is not None:
        notes.append(f'The initial selection is capped at {limit} saved source posts.')
    report_path = render_report(rows, scanned_count=len(urls), errors=errors,
                                path=data_dir() / "report.html", notes=notes,
                                new_urls=latest_new_urls(conn), window_days=report_days,health_html=health_html(conn,report_days))
    properties = _group_rows(rows)
    from .listing_status import group_status
    from .quality import presented_verdict
    properties=[group for group in properties if group_status(group)['availability']!='unavailable' and not any(r.get('not_interested') for r in group)]
    matches = sum(presented_verdict(group[0]) == 'match' for group in properties)
    stretches = sum(presented_verdict(group[0]) == 'stretch' for group in properties)
    possibles = sum(presented_verdict(group[0]) == 'possible' for group in properties)
    print(f"  Report: {report_path} ({matches} matches, {stretches} stretch picks, "
          f"{possibles} worth checking).")
    for error in errors:
        print(f"  {error}", file=sys.stderr)
    if open_browser and not webbrowser.open(report_path.resolve().as_uri()):
        print("  Could not open a browser automatically; open the report path above.")
    notify_pending(conn)
    return errors


def rebuild_report(conn):
    """Refresh the local HTML from cached judgments without AI or notifications."""
    from .coverage import note as coverage_note
    selected = property_urls(conn, window_urls(conn, days=7) | favorites.urls(conn))
    return render_report(favorites.annotate(conn, current_reviews(conn, selected)),
                         scanned_count=len(selected), errors=[], path=data_dir() / 'report.html',
                         new_urls=latest_new_urls(conn), window_days=7,health_html=health_html(conn),
                         notes=[note] if (note:=coverage_note(conn)) else [])


def main() -> None:
    setup_env()
    parser = argparse.ArgumentParser(description="Tel Aviv local apartment monitor")
    commands = parser.add_subparsers(dest="command", required=True)
    health = commands.add_parser("health",help="Show operational metrics and advisory group productivity")
    health.add_argument("--days",type=int,default=7)
    health.add_argument("--json",action="store_true",help="Print machine-readable diagnostics")
    commands.add_parser("browser", help="Open manual browsing/capture session in separate Chrome profile")
    scan = commands.add_parser("scan", help="Automatically read visible posts in configured Facebook Groups")
    scan.add_argument("--groups-file", type=Path, default=BASE_DIR / "groups.txt")
    scan.add_argument("--scrolls", type=int, default=50, choices=range(0, 201), metavar="0-200",
                      help="Maximum scrolls per group; default 50")
    scan.add_argument("--max-posts", type=int, default=100,
                      help="Maximum distinct linked posts to inspect per group; default 100")
    scan.add_argument("--known-post-streak", type=int, default=8,
                      help="Stop after this many previously saved posts in a row, after one scroll; 0 disables")
    scan.add_argument("--deep-scan", action="store_true",
                      help="Ignore saved-post stopping for a deeper coverage check; existing caps still apply")
    scan.add_argument("--max-age-days", type=int, default=7,
                      help="Skip posts with readable timestamps older than this; default 7")
    scan.add_argument("--assume-newest-first", action="store_true",
                      help="Stop after 3 older posts only if you verified the group is sorted by new posts")
    scan.add_argument("--no-request-newest", action="store_true",
                      help="Do not request Facebook's chronological group URL")
    scan.add_argument("--pause-seconds", type=float, default=20.0,
                      help="Maximum content-loading wait after navigation/scroll; default 20")
    scan.add_argument('--post-fallback-limit', type=int, default=10,
                      help='Maximum incomplete posts to open separately per group; 0 disables, default 10')
    scan.add_argument('--post-fallback-failures', type=int, default=2,
                      help='Stop recovery after this many consecutive failures per group; 0 disables, default 2')
    scan.add_argument("--interval-minutes", type=float, default=0.0,
                      help="Repeat while this process stays open; 0 scans once")
    scan.add_argument("--headless", action="store_true", help="Run Chrome without a visible window")
    scan.add_argument("--no-open-report", action="store_true",
                      help="Write the HTML report without opening it in a browser")
    scan.add_argument("--report-days", type=int, default=7, help="Report window in days; default 7")
    combined = commands.add_parser('run', parents=[scan], add_help=False,
                                   help='Collect Facebook and Yad2, resume interrupted work, then review and open one report')
    combined.add_argument('--fresh', action='store_true', help='Abandon an unfinished run and start a new run; saved listings/reviews are retained')
    combined.add_argument('--no-yad2', action='store_true', help='Leave Yad2 out of a new combined run')
    combined.add_argument('--yad2-max-items', type=int, default=200, help='Yad2 map import cap, 1–200; default 200')
    commands.add_parser('run-status', help='Show saved combined-run steps and unfinished work')
    report = commands.add_parser("report", help="Review recent saved group posts and open the HTML report")
    report.add_argument("--days", type=int, default=7, help="Report window in days; default 7")
    report.add_argument("--limit", type=int, default=None,
                        help="Optional cap on saved source posts within the window; default all")
    report.add_argument("--no-open-report", action="store_true",
                        help="Write the HTML report without opening it in a browser")
    pending_review = commands.add_parser('review-pending', help='Resume queued AI reviews without opening Facebook')
    pending_review.add_argument('--no-open-report', action='store_true', help='Write the report without opening it')
    merge = commands.add_parser('duplicate-merge', help='Manually combine two saved apartment groups; source posts are retained')
    merge.add_argument('first_id',type=int);merge.add_argument('second_id',type=int)
    separate = commands.add_parser('duplicate-separate', help='Detach one source post and remember that it is a different apartment')
    separate.add_argument('id',type=int)
    quality = commands.add_parser('review-issues', help='List review/source inconsistencies without calling AI')
    quality.add_argument('--id',type=int,nargs='+',help='Select specific source listing IDs')
    quality.add_argument('--queue',action='store_true',help='Queue fresh extraction for selected IDs, or only actionable AI inconsistencies')
    quality.add_argument('--review',action='store_true',help='Queue and review those IDs now; other backlog is left untouched')
    imported = commands.add_parser("capture-file", help="Import a post that you copied to a UTF-8 file")
    imported.add_argument("file", type=Path)
    imported.add_argument("--url", default="", help="Optional individual post permalink")
    commands.add_parser("telegram-listen", help="Listen for favorite buttons and bot commands")
    commands.add_parser("favorites", help="List favorite apartments")
    for action in ("favorite", "unfavorite"):
        command = commands.add_parser(action)
        command.add_argument("id", type=int)
    commands.add_parser("list", help="Show recent stored listings")
    commands.add_parser("retry-alerts", help="Send pending matching listings via Telegram")
    commands.add_parser("telegram-chat-id", help="Find your chat ID after messaging your bot")
    commands.add_parser("telegram-test", help="Send a test Telegram notification")
    telegram_preview = commands.add_parser("telegram-preview", help="Resend one reviewed listing without scanning")
    telegram_preview.add_argument("--id", type=int, help="Saved listing ID; default is a recent match with a photo")
    commands.add_parser("telegram-report", help="Send the current HTML report to Telegram")
    commands.add_parser("stats", help="Show saved per-group scan counts for the last seven days")
    issues = commands.add_parser('extraction-issues', help='Show incomplete posts retained for later recovery')
    issues.add_argument('--limit', type=int, default=20)
    commands.add_parser('review-stats', help='Show AI batch latency, invalid responses, and reported token usage')
    benchmark = commands.add_parser('benchmark-reviews', help='Compare batch sizes on saved posts without changing reviews or alerts')
    benchmark.add_argument('--stage', choices=('screen', 'detail', 'rescore'), default='detail')
    benchmark.add_argument('--sizes', type=int, nargs='+', default=[15, 20])
    benchmark.add_argument('--limit', type=int, default=30, help='Common sample size, 1–200; default 30')
    benchmark.add_argument('--dry-run', action='store_true', help='Plan requests and save the sample without calling Codex')
    benchmark.add_argument('--labels', type=Path, help='Optional JSON mapping saved listing IDs to manually checked verdicts')
    benchmark.add_argument('--output', type=Path, help='JSON result path; default is a timestamped file in monitor-data')
    args = parser.parse_args()
    telemetry.configure(data_dir()/"logs",args.command)
    run_started=time.monotonic()
    if args.command=="health" and args.days<1:parser.error("health requires --days >= 1")
    if args.command in {"scan", "run"} and (args.pause_seconds < 2 or args.interval_minutes < 0
                                    or args.max_posts < 1 or args.max_age_days < 1
                                    or args.known_post_streak < 0 or args.post_fallback_limit < 0 or args.post_fallback_failures < 0 or args.report_days < 1):
        parser.error("scan requires --pause-seconds >= 2, --interval-minutes >= 0, "
                     "--max-posts >= 1, --max-age-days >= 1, --known-post-streak >= 0, "
                     "--post-fallback-limit >= 0, --post-fallback-failures >= 0, and --report-days >= 1")
    if args.command == 'run' and (args.interval_minutes != 0 or not 1 <= args.yad2_max_items <= 200):
        parser.error('run requires --interval-minutes 0 and --yad2-max-items 1–200; invoke it again for a new run or to resume')
    if args.command == "extraction-issues" and args.limit < 1:
        parser.error("extraction-issues requires --limit >= 1")
    if args.command == "report" and (args.days < 1 or (args.limit is not None and args.limit < 1)):
        parser.error("report requires --days >= 1 and optional --limit >= 1")
    if args.command == 'benchmark-reviews':
        if not 1 <= args.limit <= 200 or any(not 1 <= size <= 100 for size in args.sizes):
            parser.error('benchmark-reviews requires --limit 1–200 and --sizes 1–100')
        from .benchmark import run_benchmark
        output = args.output or data_dir() / ('benchmark-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.json')
        try:
            result = run_benchmark(data_dir() / 'apartments.sqlite3', stage=args.stage,
                                   sizes=args.sizes, limit=args.limit, output=output,
                                   dry_run=args.dry_run, labels_path=args.labels)
        except (ValueError, OSError, RuntimeError) as exc:
            parser.error(str(exc))
        for experiment in result['experiments']:
            actual = [call['actual_size'] for call in experiment['calls']]
            print(f"Size {experiment['requested_size']}: actual batches {actual}; "
                  f"{experiment['valid']} valid, {experiment['invalid']} invalid; "
                  f"{experiment['elapsed_seconds']:.1f}s")
            if experiment['reference_compared']:
                print(f"  {result['reference_kind']}: {experiment['reference_agreed']}/"
                      f"{experiment['reference_compared']} verdicts agree")
        print(f'Benchmark saved: {output}')
        if result.get('stopped_early'):
            last = result['experiments'][-1]['calls'][-1]
            print(f"Benchmark stopped after a CLI failure: {last.get('error', 'unknown error')}", file=sys.stderr)
            raise SystemExit(1)
        return

    if args.command == "telegram-chat-id":
        chat_id = find_private_chat_id()
        if chat_id:
            print(f"Telegram private chat ID: {chat_id}\nSet TELEGRAM_CHAT_ID={chat_id} in .env")
        else:
            print("No private chat update found. Send /start or a message to your bot, then retry.")
        return
    if args.command == "telegram-test":
        send_message("✅ Tel Aviv Apartment Monitor: Telegram is connected.")
        print("Telegram test message delivered.")
        return
    if args.command == "telegram-report":
        path = data_dir() / "report.html"
        if not path.is_file():
            parser.error("No HTML report exists yet; run scan or report first")
        send_report_to_telegram(path, "דוח דירות מעודכן — כולל מצב המערכת והקבוצות")
        return

    conn = None
    outcome="ok"
    try:
        conn = connect(data_dir() / "apartments.sqlite3")
        if args.command == 'health':
            from .health import collect
            data=collect(conn,days=args.days)
            if args.json:print(json.dumps(data,ensure_ascii=False,indent=2))
            else:
                print(f"{data['scan_attempts']} group attempts; {data['scan_errors']} errors; {data['backlog']} AI jobs outstanding")
                print('Group | useful/min | new contribution/min | evidence')
                for group in data['groups']:
                    useful=f"{group['useful_per_minute']:.3f}" if group['useful_per_minute'] is not None else 'unknown'
                    novel=f"{group['contribution_per_minute']:.3f}" if group['contribution_per_minute'] is not None else 'unknown'
                    print(f"{group['url']} | {useful} | {novel} | {group['evidence']}")
        elif args.command == "telegram-listen":
            from .telegram_favorites import listen
            listen(conn)
        elif args.command in {"favorite", "unfavorite"}:
            with conn:
                favorites.set_favorite(conn, args.id, args.command == "favorite")
            rebuild_report(conn)
            print("Favorites updated.")
        elif args.command == "favorites":
            for item in conn.execute("SELECT listing_id FROM favorites"):
                row = favorites.latest(conn, item[0])
                print(f"★ #{row['id']} {row['post_url']}")
        elif args.command == "browser":
            with chrome_profile_lock():
                browser_session(conn)
        elif args.command == 'extraction-issues':
            from .scan_state import ensure
            ensure(conn)
            issues = conn.execute('SELECT * FROM scan_extraction_issues ORDER BY last_seen_at DESC LIMIT ?', (args.limit,)).fetchall()
            if not issues:
                print('No incomplete posts recorded.')
            for issue in issues:
                print(f"{issue['post_url']} · {issue['issue']} · retry after: {issue['retry_after'] or 'next scan budget'}")
        elif args.command in {'duplicate-merge','duplicate-separate'}:
            from .property_controls import merge,separate
            with conn:
                changed=(merge(conn,args.first_id,args.second_id) if args.command=='duplicate-merge' else separate(conn,args.id))
            rebuild_report(conn)
            print('Duplicate decision saved; report rebuilt.' if changed else 'No change needed.')
        elif args.command == 'review-issues':
            from .quality import request_refresh
            urls=window_urls(conn,days=7)|favorites.urls(conn)
            if args.id:
                urls={r['post_url'] for r in conn.execute('SELECT id,post_url FROM listings') if r['id'] in args.id}
                if len(urls)!=len(set(args.id)):raise ValueError('One or more requested listing IDs do not exist')
            rows=current_reviews(conn,property_urls(conn,urls))
            chosen=set(args.id or [])
            for row in rows:
                for issue in row.get('quality_issues',[]):
                    if not args.id or row['id'] in args.id:
                        print(f"#{row['id']} · {issue['label']} · {json.dumps(issue['details'],ensure_ascii=False)}")
                        if issue['reviewable'] and not args.id:chosen.add(row['id'])
            if args.queue or args.review:
                selected=set()
                with conn:
                    for ident in sorted(chosen):selected.add(request_refresh(conn,ident))
                print(f'{len(selected)} targeted fresh review(s) queued; no other reviews were invalidated.')
                if args.review and selected:
                    done,errors=review_urls(conn,selected,only_selected=True)
                    print(f'{done} fresh review(s); {len(errors)} errors.')
                    if errors:print('\n'.join(errors),file=sys.stderr)
                rebuild_report(conn)
        elif args.command == "scan":
            with chrome_profile_lock():
                scan_session(conn, args)
        elif args.command == 'run':
            from .workflow import run
            with chrome_profile_lock():
                run(conn, args)
        elif args.command == 'run-status':
            from .workflow import print_status
            print_status(conn)
        elif args.command == "report":
            review_and_report(conn, set(), open_browser=not args.no_open_report,
                              report_days=args.days, limit=args.limit)
        elif args.command == 'review-pending':
            urls = queue_review_urls(conn, set())
            if urls:
                review_and_report(conn, urls, open_browser=not args.no_open_report)
            else:
                print('No unfinished AI reviews in the queue.')
        elif args.command == "capture-file":
            capture_text(conn, args.file.read_text(encoding="utf-8"), args.url)
        elif args.command == "retry-alerts":
            notify_pending(conn)
        elif args.command == "telegram-preview":
            sent_id = send_listing_preview(conn, args.id)
            print(f"Telegram listing preview delivered for #{sent_id}; alert status unchanged.")
        elif args.command == 'review-stats':
            rows = batch_run_stats(conn)
            if not rows:
                print('No recorded AI batches yet. History starts with the next review run.')
            for row in rows:
                usage = (f"{row['input_tokens']} input / {row['output_tokens']} output tokens"
                         if row['calls_with_usage'] else 'token usage unavailable')
                print(f"{row['stage']} ({row['model']}/{row['effort']}): {row['calls']} calls, "
                      f"{row['posts']} post attempts, {row['invalid']} invalid/error attempts, "
                      f"{row['errors']} failed calls, {row['avg_seconds']:.1f}s average; {usage} "
                      f"({row['calls_with_usage']}/{row['calls']} calls reported input usage)")
        elif args.command == "stats":
            statuses = review_queue_stats(conn)
            print('AI review queue: ' + ', '.join(f'{statuses.get(status, 0)} {status}'
                  for status in ('pending', 'reviewing', 'failed', 'completed')))
            identities = conn.execute('SELECT COUNT(*),COUNT(DISTINCT property_id) FROM property_posts').fetchone()
            print(f'Property records: {identities[1]} likely apartments across {identities[0]} captured posts.')
            since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
            stats = scan_stats(conn, since)
            if not stats:
                print("No recorded scans in the last seven days. Run scan to start tracking.")
            for row in stats:
                rate = row['saved'] / row['successful'] if row['successful'] else 0
                print(f"{row['group_url']}: {row['runs']} runs, {row['successful']} succeeded, "
                      f"{row['saved']} new posts ({rate:.1f} per successful scan), "
                      f"{row['updated']} updated, {row['duplicates']} duplicates, "
                      f"{row['cap_hits']} hit the post cap, {row['scroll_cap_hits']} hit the scroll cap, {row['failures']} failed")
                print(f"    Extraction: {row['fallback_recovered']}/{row['fallback_attempts']} "
                      f"fallbacks recovered, {row['uncertain']} uncertain skipped; "
                      f"{row['wait_seconds']:.1f}s loading waits; {row['known_posts']} known posts seen; "
                      f"recovery skipped {row['fallback_budget_skips']} budget / {row['fallback_cooldown_skips']} cooldown; "
                      f"{row['ignored_image_only']} image-only ignored")
            if stats:
                print("Daily new posts (UTC):")
                for row in scan_daily_stats(conn, since):
                    print(f"  {row['utc_day']} {row['group_url']}: {row['saved']} new in {row['runs']} run(s)")
        elif args.command == "list":
            ensure_review_table(conn)
            rubric_hash = criteria_hash()
            for row in recent(conn):
                if row["source"] in {"facebook_group_scan", "telegram_yad2", "telegram_alert", "yad2_feed"}:
                    review = conn.execute("""SELECT verdict FROM ai_reviews
                        WHERE listing_id=? AND text_hash=? AND criteria_hash=?""",
                        (row["id"], row["text_hash"], rubric_hash)).fetchone()
                    status = review["verdict"].upper() if review else "PENDING"
                else:
                    status = "MATCH" if row["is_match"] else "REVIEW"
                alerted = "sent" if row["alerted_at"] else "not sent"
                print(f"#{row['id']:3} {status:8}  ₪{row['price_ils'] or '?'} "
                      f"{row['rooms'] or '?'} rooms | {row['neighborhood'] or 'unknown area'} "
                      f"| broker: {row['broker_status']} | Telegram: {alerted}")
                if row["post_url"]:
                    print(f"      {row['post_url']}")
    except KeyboardInterrupt:
        outcome="interrupted"
        raise SystemExit(130) from None
    except Exception as exc:
        outcome="error"
        telemetry.error("run_failed",exc)
        raise
    finally:
        telemetry.event("run_finished",command=args.command,status=outcome,elapsed_seconds=round(time.monotonic()-run_started,3))
        if conn is not None:conn.close()
        telemetry.close()


if __name__ == "__main__":
    main()
