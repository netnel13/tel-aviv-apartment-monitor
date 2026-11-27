#!/usr/bin/env python3
"""Backfill only unresolved area metadata; preserve reviews and captured posts."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from apartment_monitor.cli import setup_env
from apartment_monitor.store import connect
from apartment_monitor.review import current_reviews, _model_settings
from apartment_monitor.report_facts import source_facts
from apartment_monitor.report_readable import filter_area
from apartment_monitor.area_metadata import extract_areas


def review_fingerprint(conn):
    return hashlib.sha256(repr([tuple(row) for row in conn.execute('SELECT * FROM ai_reviews ORDER BY listing_id')]).encode()).hexdigest()


def unresolved(rows):
    return [row for row in rows
            if not (row.get('post_type')=='non_listing' and row.get('verdict')=='reject')
            and filter_area(source_facts(row)) in {'Area not stated','Other area'}]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,required=True)
    args=parser.parse_args()
    if not args.database.is_file():parser.error('Database does not exist')
    setup_env()
    stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup=args.database.with_name('before-area-backfill-'+stamp+'.sqlite3')
    conn=connect(args.database)
    try:
        with sqlite3.connect(backup) as destination:conn.backup(destination)
        urls={row[0] for row in conn.execute('SELECT post_url FROM listings WHERE post_url IS NOT NULL')}
        before=unresolved(current_reviews(conn,urls))
        fingerprint=review_fingerprint(conn)
        print(f'Area-only backfill: {len(before)} unresolved source posts; {len({r["text_hash"] for r in before})} unique texts.',flush=True)
        print(f'Model/effort: {_model_settings()}; backup: {backup}',flush=True)
        done,errors=extract_areas(conn,{row['id'] for row in before})
        after=unresolved(current_reviews(conn,urls))
        if fingerprint!=review_fingerprint(conn):raise RuntimeError('Review records unexpectedly changed')
        remaining={row['id'] for row in after}
        resolved=[row['id'] for row in before if row['id'] not in remaining]
        summary=dict(before_unresolved=len(before),after_unresolved=len(after),resolved_posts=len(resolved),
                     resolved_ids=resolved,new_metadata=done,errors=errors,review_decisions_unchanged=True,
                     backup=str(backup),model=_model_settings())
        path=args.database.with_name('area-backfill-'+stamp+'.json')
        path.write_text(json.dumps(summary,ensure_ascii=False,indent=2))
        print(json.dumps(summary,ensure_ascii=False,indent=2),flush=True)
        print(f'Audit: {path}',flush=True)
    finally:conn.close()


if __name__=='__main__':main()
