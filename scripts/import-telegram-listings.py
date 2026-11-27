#!/usr/bin/env python3
"""Isolated Telegram import experiment; never sends bot notifications."""
import argparse
import asyncio
from pathlib import Path
import sqlite3
import sys
import webbrowser

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from apartment_monitor.cli import setup_env, data_dir
from apartment_monitor.store import connect
from apartment_monitor.telegram_import import import_messages, BOTS
from apartment_monitor.telegram_client import fetch_messages, credentials, require_source_fetch_enabled


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--max-messages',type=int,default=50,help='Maximum messages per bot')
    parser.add_argument('--bot',action='append',choices=tuple(BOTS),help='Import only this bot; repeat to select several (default: both)')
    parser.add_argument('--login',action='store_true',help='Allow a one-time Telegram account QR login')
    parser.add_argument('--days',type=int,default=7)
    parser.add_argument('--review',action='store_true',help='Review imported alerts using the configured Codex model')
    parser.add_argument('--no-open-report',action='store_true')
    args=parser.parse_args()
    if not 1<=args.max_messages<=200 or args.days<1:parser.error('Invalid scan limits')
    setup_env()
    require_source_fetch_enabled()
    credentials();root=data_dir()/'telegram-import-test';root.mkdir(parents=True,exist_ok=True)
    db=root/'apartments.sqlite3'
    if not db.exists():
        # SQLite backup includes WAL safely, rather than copying a live DB file.
        production=data_dir()/'apartments.sqlite3'
        if production.exists():
            with sqlite3.connect(production.resolve().as_uri()+'?mode=ro',uri=True) as source, sqlite3.connect(db) as dest:source.backup(dest)
    conn=connect(db)
    try:
        messages=asyncio.run(fetch_messages(data_dir()/'telegram-api',bots=args.bot,max_messages=args.max_messages,days=args.days,login=args.login))
        before={row[0] for row in conn.execute('SELECT post_url FROM listings WHERE post_url IS NOT NULL')}
        counts,urls=import_messages(conn,messages,days=args.days)
        print('Telegram import: '+', '.join(f'{key}={value}' for key,value in counts.items()),flush=True)
        from apartment_monitor.review import review_urls,current_reviews
        errors=[]
        if args.review and urls:
            # Review only this experiment's work, not unfinished production jobs in the snapshot.
            with conn:conn.execute("DELETE FROM review_jobs WHERE listing_id NOT IN (SELECT id FROM listings WHERE source IN ('telegram_yad2','telegram_alert'))")
            done,errors=review_urls(conn,urls)
            print(f'AI: {done} new reviews; {len(errors)} batch errors',flush=True)
        from apartment_monitor.report_scope import window_urls
        from apartment_monitor.properties import property_urls
        from apartment_monitor import favorites
        selected=property_urls(conn,window_urls(conn,days=args.days)|favorites.urls(conn))
        if args.review:
            from apartment_monitor.post_types import classify_rejections
            _,issues=classify_rejections(conn,current_reviews(conn,selected))
            errors+=issues
        favorite_ids=favorites.favorite_ids(conn)
        rows=[dict(row,favorite=row['id'] in favorite_ids,favorite_bot=None) for row in current_reviews(conn,selected)]
        from apartment_monitor.report import render_report
        from apartment_monitor.health import collect,render
        report=render_report(rows,scanned_count=len(selected),errors=errors,path=root/'report.html',window_days=args.days,
            health_html=render(collect(conn,days=args.days)),notes=['Telegram import TEST: separate database; no alerts; favorites are browser-local only, without Telegram tracking. Telegram alerts have not been checked for current availability. Some alerts omit original listing links and exact addresses.'],new_urls=urls-before)
        print(f'Test report: {report}',flush=True)
        print('Production database and Telegram notifications unchanged.',flush=True)
        if not args.no_open_report:webbrowser.open(report.resolve().as_uri())
    finally:conn.close()


if __name__=='__main__':
    try:main()
    except (RuntimeError,ValueError) as exc:raise SystemExit(str(exc)) from None
