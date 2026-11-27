#!/usr/bin/env python3
"""Direct Yad2 importer. Use --production for the main report; no Telegram sends."""
import argparse
from pathlib import Path
import json
import sqlite3
import sys
import time
import webbrowser

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from apartment_monitor.cli import setup_env,data_dir
from apartment_monitor.store import connect
from apartment_monitor.yad2_import import fetch_page,import_page,FeedError


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pages',type=int,default=1,help='Bounded search pages, 1–3')
    parser.add_argument('--max-items',type=int,default=40,help='Maximum distinct listings: 1–120 legacy, 1–200 map')
    parser.add_argument('--min-price',type=int,default=0)
    parser.add_argument('--max-price',type=int,default=8000)
    parser.add_argument('--min-rooms',type=float,default=2)
    parser.add_argument('--max-rooms',type=float,default=12)
    parser.add_argument('--input-json',type=Path,help='Import a saved feed response instead of making network requests')
    parser.add_argument('--review',action='store_true')
    parser.add_argument('--production',action='store_true',help='Import into the main database and report')
    parser.add_argument('--promote-saved',action='store_true',help='Copy saved experiment listings and current reviews into production; no fetching or AI')
    parser.add_argument('--endpoint',choices=('legacy','map'),default='legacy',help='Map endpoint has summary fields only and a 200-marker cap')
    parser.add_argument('--transport',choices=('urllib','axios'),default='urllib',help='HTTP client; Axios requires Node.js and npm ci --prefix scripts/yad2-http')
    parser.add_argument('--no-open-report',action='store_true')
    args=parser.parse_args()
    if not 1<=args.pages<=3 or not 1<=args.max_items<=(200 if args.endpoint=='map' else 120) or not 0<=args.min_price<=args.max_price<=50000 or not .5<=args.min_rooms<=args.max_rooms<=30:
        parser.error('Invalid bounds: pages 1–3, max items 1–120 (map: 1–200), ordered price/room ranges')
    if args.input_json and args.pages!=1:parser.error('Saved responses support one page only')
    if args.endpoint=='map' and args.pages!=1:parser.error('The map endpoint has no pagination; use --pages 1')
    setup_env()
    if args.promote_saved:
        from apartment_monitor.yad2_promote import promote
        from apartment_monitor.cli import rebuild_report
        experiment=data_dir()/'yad2-import-test'/'apartments.sqlite3'
        if not experiment.exists():parser.error('No saved Yad2 experiment exists')
        with sqlite3.connect(experiment.resolve().as_uri()+'?mode=ro',uri=True) as src:
            src.row_factory=sqlite3.Row
            target=connect(data_dir()/'apartments.sqlite3')
            try:
                print('Promoted Yad2: '+json.dumps(promote(src,target)))
                report=rebuild_report(target)
                print(f'Report: {report}')
                if not args.no_open_report:webbrowser.open(report.resolve().as_uri())
            finally:target.close()
        return
    root=data_dir() if args.production else data_dir()/'yad2-import-test'
    root.mkdir(parents=True,exist_ok=True);db=root/'apartments.sqlite3'
    if not args.production and not db.exists():
        production=data_dir()/'apartments.sqlite3'
        if production.exists():
            with sqlite3.connect(production.resolve().as_uri()+'?mode=ro',uri=True) as src,sqlite3.connect(db) as dest:src.backup(dest)
    conn=connect(db);urls=set();errors=[];totals=dict(saved=0,updated=0,duplicates=0,skipped=0)
    filters=dict(min_price=args.min_price,max_price=args.max_price,min_rooms=args.min_rooms,max_rooms=args.max_rooms)
    before={r[0] for r in conn.execute('SELECT post_url FROM listings WHERE post_url IS NOT NULL')}
    notes=['דוח ניסיוני של ייבוא ישיר מיד2. מסד נפרד; אין שליחת התראות. מועדפים נשמרים בדפדפן בלבד, ללא מעקב בטלגרם. הפיד אינו API מתועד. זמינות ופרטי קשר לא נבדקו.']
    try:
        for page in range(1,args.pages+1):
            try:
                if args.input_json:
                    if args.input_json.stat().st_size>8_000_000:raise FeedError('Saved response exceeds size limit')
                    payload=json.loads(args.input_json.read_bytes())
                elif args.endpoint=='map':
                    from apartment_monitor.yad2_map import fetch_map
                    payload=fetch_map(**filters)
                else:payload=fetch_page(page,transport=args.transport,**filters)
                if args.endpoint=='map':
                    from apartment_monitor.yad2_map import import_map
                    counts,found,capped=import_map(conn,payload,limit=args.max_items,**filters)
                    actual=last=1
                    notes.append('מקור המפה מציג פרטים חלקיים בלבד, ללא תיאור או אימות שהשכירות ארוכת טווח.')
                    if capped:
                        notes.append('התקבלו 200 רשומות — מגבלת המפה. הכיסוי עשוי להיות חלקי; אין להסיק שמודעות חסרות אינן זמינות.')
                        print('Warning: map returned 200 markers; coverage may be truncated.',flush=True)
                else:counts,found,actual,last=import_page(conn,payload,limit=args.max_items-len(urls),**filters)
                urls|=found
                for key in totals:totals[key]+=counts[key]
                print(f'Yad2 page {actual}/{last}: '+', '.join(f'{k}={v}' for k,v in counts.items()),flush=True)
                if len(urls)>=args.max_items or page>=last:break
                time.sleep(3)
            except (FeedError,OSError,ValueError) as exc:
                errors.append(str(exc));print('Yad2 import stopped: '+str(exc),flush=True);break
        from apartment_monitor.review import review_urls,current_reviews
        if args.review and urls:
            done,issues=review_urls(conn,urls,only_selected=True)
            errors+=issues;print(f'AI: {done} reviews; {len(issues)} batch errors',flush=True)
        from apartment_monitor.report_scope import window_urls
        from apartment_monitor.properties import property_urls
        from apartment_monitor import favorites
        from apartment_monitor.report import render_report
        from apartment_monitor.health import collect,render
        selected=property_urls(conn,window_urls(conn)|favorites.urls(conn));ids=favorites.favorite_ids(conn)
        if args.review:
            from apartment_monitor.post_types import classify_rejections
            _,issues=classify_rejections(conn,current_reviews(conn,selected))
            errors+=issues
        rows=(favorites.annotate(conn,current_reviews(conn,selected)) if args.production else
              [dict(row,favorite=row['id'] in ids,favorite_bot=None) for row in current_reviews(conn,selected)])
        if args.production:notes=[note for note in notes if not note.startswith('דוח ניסיוני')]
        report=render_report(rows,scanned_count=len(selected),errors=errors,path=root/'report.html',window_days=7,new_urls=urls-before,
            health_html=render(collect(conn)),notes=notes)
        (root/'last-import.json').write_text(json.dumps(dict(counts=totals,urls=sorted(urls),errors=errors),ensure_ascii=False,indent=2))
        print('Yad2 totals: '+', '.join(f'{k}={v}' for k,v in totals.items()),flush=True)
        print(f'Report: {report}',flush=True)
        if not args.no_open_report:webbrowser.open(report.resolve().as_uri())
    finally:conn.close()
    if errors:raise SystemExit(1)


if __name__=='__main__':main()
