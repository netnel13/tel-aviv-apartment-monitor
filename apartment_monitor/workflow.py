"""Durable coordination of Yad2, Facebook collection, and the existing AI queue."""
from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import uuid4

from . import telemetry
from .report_scope import remember_scan
from .review_queue import timestamp

FAVORITES = 'facebook:favorites'
REVIEW = 'review:report'
YAD2 = 'yad2:map'
SCAN_SETTINGS = ('scrolls', 'max_posts', 'known_post_streak', 'deep_scan', 'max_age_days',
                 'assume_newest_first', 'no_request_newest', 'pause_seconds',
                 'post_fallback_limit', 'post_fallback_failures', 'report_days')
TERMINAL = {'done', 'skipped'}


def ensure(conn):
    with conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS collection_runs (
            id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
            status TEXT NOT NULL, settings_json TEXT NOT NULL)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS collection_steps (
            run_id TEXT NOT NULL, position INTEGER NOT NULL, key TEXT NOT NULL,
            kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0, started_at TEXT, finished_at TEXT,
            error TEXT, summary_json TEXT, PRIMARY KEY(run_id,key))''')


def latest(conn, *, unfinished=False):
    ensure(conn)
    clause = "WHERE status IN ('running','interrupted','needs_retry')" if unfinished else ''
    return conn.execute(f'SELECT * FROM collection_runs {clause} ORDER BY started_at DESC,rowid DESC LIMIT 1').fetchone()


def steps(conn, run_id):
    return conn.execute('SELECT * FROM collection_steps WHERE run_id=? ORDER BY position', (run_id,)).fetchall()


def begin(conn, settings, *, fresh=False):
    previous = latest(conn, unfinished=True)
    if previous and not fresh:
        with conn:
            conn.execute("UPDATE collection_runs SET status='running' WHERE id=?", (previous['id'],))
        return previous['id'], json.loads(previous['settings_json']), True
    run_id = uuid4().hex
    plan = ([(YAD2, 'yad2')] if settings['yad2'] else [])
    plan += [(group, 'facebook') for group in settings['groups']]
    plan += [(FAVORITES, 'favorites'), (REVIEW, 'review')]
    with conn:
        if previous:
            conn.execute("UPDATE collection_runs SET status='abandoned',finished_at=? WHERE id=?", (timestamp(), previous['id']))
        conn.execute('INSERT INTO collection_runs VALUES (?,?,NULL,?,?)',
                     (run_id, timestamp(), 'running', json.dumps(settings)))
        conn.executemany('INSERT INTO collection_steps(run_id,position,key,kind) VALUES (?,?,?,?)',
                         [(run_id, position, key, kind) for position, (key, kind) in enumerate(plan)])
    return run_id, settings, False


def start_step(conn, run_id, key):
    with conn:
        conn.execute('''UPDATE collection_steps SET status='running',attempts=attempts+1,
            started_at=?,finished_at=NULL,error=NULL WHERE run_id=? AND key=?''', (timestamp(), run_id, key))


def finish_step(conn, run_id, key, status, counts=None, error=None):
    fields = ('visible','saved','updated','duplicates','stopped_by','scrolls_moved')
    summary = ({field: getattr(counts, field, None) for field in fields}
               if counts is not None and not isinstance(counts, dict) else counts or {})
    with conn:
        conn.execute('''UPDATE collection_steps SET status=?,finished_at=?,error=?,summary_json=?
            WHERE run_id=? AND key=?''',
            (status, timestamp(), telemetry.redact(error) if error else None,
             json.dumps(summary), run_id, key))


def remember_progress(conn, run_id):
    run = conn.execute('SELECT started_at FROM collection_runs WHERE id=?', (run_id,)).fetchone()
    new_urls = {row[0] for row in conn.execute('''SELECT post_url FROM listings
        WHERE source IN ('facebook_group_scan','yad2_feed') AND post_url IS NOT NULL
        AND julianday(created_at)>=julianday(?)''', (run['started_at'],))}
    remember_scan(conn, started_at=run['started_at'], new_urls=new_urls)


def import_yad2(conn, *, limit):
    from .yad2_map import fetch_map, import_map
    counts, urls, capped = import_map(conn, fetch_map(), limit=limit)
    print('Yad2: ' + ', '.join(f'{key}={value}' for key, value in counts.items()), flush=True)
    if capped:
        print('Yad2 returned the 200-marker cap; coverage may be partial.', flush=True)
    return dict(counts, capped=capped), urls


def run(conn, args, *, collector=None, importer=None, reviewer=None, cached_reporter=None):
    # Imports here keep the CLI's legacy Facebook-only path independent.
    from .cli import scan_session, review_and_report, rebuild_report
    from .scanner import load_groups
    collector = collector or scan_session
    importer = importer or import_yad2
    reviewer = reviewer or review_and_report
    cached_reporter = cached_reporter or rebuild_report
    saved = latest(conn, unfinished=True) if not args.fresh else None
    if saved:
        settings = json.loads(saved['settings_json'])
    else:
        settings = {key: getattr(args, key) for key in SCAN_SETTINGS}
        settings.update(groups=load_groups(args.groups_file), yad2=not args.no_yad2, yad2_limit=args.yad2_max_items)
    run_id, settings, resumed = begin(conn, settings, fresh=args.fresh)
    print(f"{'Resuming' if resumed else 'Starting'} combined run {run_id[:8]}", flush=True)
    if resumed:
        print('Using the saved group list and scan limits. Completed steps will be skipped.', flush=True)
    snapshot = steps(conn, run_id)
    remaining = {row['key']: row for row in snapshot if row['status'] not in TERMINAL}
    scan_args = SimpleNamespace(**{key: settings[key] for key in SCAN_SETTINGS},
                                groups_file=args.groups_file, headless=args.headless,
                                interval_minutes=0, no_open_report=True)

    def started(key):
        start_step(conn, run_id, key)

    def finished(key, status, counts, error):
        finish_step(conn, run_id, key, status, counts, error)
        remember_progress(conn, run_id)

    try:
        if YAD2 in remaining:
            started(YAD2)
            try:
                counts, _ = importer(conn, limit=settings['yad2_limit'])
            except Exception as exc:
                finished(YAD2, 'failed', None, str(exc))
                print(f'Yad2 failed; Facebook collection will continue: {telemetry.redact(exc)}', flush=True)
            else:
                finished(YAD2, 'done', counts, None)
        groups = [key for key, row in remaining.items() if row['kind'] == 'facebook']
        if groups or FAVORITES in remaining:
            # Reopen only unfinished groups. A partial group's freshly stored posts
            # must not trigger the normal known-post stop on its recovery attempt.
            recovering = {key for key in groups if remaining[key]['attempts'] > 0}
            if recovering:
                print(f'Recovering {len(recovering)} partial/failed group(s) with known-post stopping disabled; normal caps remain.', flush=True)
            collector(conn, scan_args, groups_override=groups, collect_only=True,
                      on_group_start=started, on_group_end=finished,
                      resume_groups=recovering, refresh_favorites=FAVORITES in remaining,
                      favorites_key=FAVORITES)
        remember_progress(conn, run_id)
        # Re-run the report/review step when earlier failed collection steps have
        # now succeeded. The existing review queue reuses completed AI decisions.
        started(REVIEW)
        try:
            errors = reviewer(conn, set(), open_browser=not args.no_open_report,
                              report_days=settings['report_days'])
        except Exception as exc:
            finished(REVIEW, 'failed', None, str(exc))
            raise
        finished(REVIEW, 'failed' if errors else 'done', None, '; '.join(errors or []))
        unfinished = [row for row in steps(conn, run_id) if row['status'] not in TERMINAL]
        with conn:
            conn.execute('UPDATE collection_runs SET status=?,finished_at=? WHERE id=?',
                         ('needs_retry' if unfinished else 'completed', timestamp(), run_id))
        if unfinished:
            raise RuntimeError(f'Combined run saved with {len(unfinished)} unfinished step(s). Run the same command again to resume; use run-status for details.')
        print('Combined run complete. Facebook and Yad2 share the main database, review queue and report.', flush=True)
        return run_id
    except BaseException:
        # A hard kill may leave 'running' behind, which begin() also resumes.
        # Never mark the in-progress group complete after a browser close/Ctrl+C.
        with conn:
            conn.execute("UPDATE collection_runs SET status='interrupted' WHERE id=? AND status='running'", (run_id,))
        remember_progress(conn, run_id)
        state=conn.execute('SELECT status FROM collection_runs WHERE id=?',(run_id,)).fetchone()[0]
        if state=='interrupted':
            try:cached_reporter(conn)
            except Exception as exc:print(f'Could not rebuild the partial report: {telemetry.redact(exc)}',flush=True)
        print('Progress saved. Run .venv/bin/python -m apartment_monitor run to resume.', flush=True)
        raise


def print_status(conn):
    run = latest(conn)
    if run is None:
        print('No combined run recorded yet. Start with: .venv/bin/python -m apartment_monitor run')
        return
    print(f"Run {run['id'][:8]}: {run['status']} · started {run['started_at']}")
    for step in steps(conn, run['id']):
        message = f"  {step['status']:8} {step['key']} · {step['attempts']} attempt(s)"
        if step['error']:
            message += ' · ' + step['error']
        print(message)
