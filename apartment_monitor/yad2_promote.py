"""Move experimental Yad2 captures into the main store without copying IDs."""
import json

from .store import capture
from .review import ensure_review_table, criteria_hash, _screen_version, _cached_decision, _save_decision


def promote(source, destination):
    """Copy missing Yad2 URLs and valid decisions; existing production records win.

    Captures retain their observation dates. No network, AI, or notifications run.
    Repeating promotion never overwrites a production edit or user preference.
    """
    ensure_review_table(destination)
    destination.execute('''CREATE TABLE IF NOT EXISTS listing_map_points (
        listing_id INTEGER PRIMARY KEY, longitude REAL NOT NULL,
        latitude REAL NOT NULL, source TEXT NOT NULL)''')
    from .area_metadata import ensure_table
    ensure_table(destination)
    tables={r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    rubric=criteria_hash(); screen=_screen_version()
    counts=dict(imported=0,existing=0,reviews=0)
    for row in source.execute("SELECT * FROM listings WHERE source='yad2_feed' ORDER BY id"):
        if destination.execute('SELECT 1 FROM listings WHERE post_url=?',(row['post_url'],)).fetchone():
            counts['existing']+=1
            continue
        result=capture(destination,row['raw_text'],row['post_url'],source='yad2_feed',
                       defer_match=True,image_urls=json.loads(row['image_urls_json'] or '[]'))
        new_id=result.item_id
        with destination:
            destination.execute('UPDATE listings SET created_at=?,last_seen_at=? WHERE id=?',
                                (row['created_at'],row['last_seen_at'],new_id))
            destination.execute('UPDATE listing_versions SET captured_at=? WHERE listing_id=?',
                                (row['created_at'],new_id))
            metadata=source.execute('SELECT * FROM yad2_import_items WHERE listing_id=?',(row['id'],)).fetchone()
            if metadata:
                destination.execute('INSERT INTO yad2_import_items VALUES (?,?,?,?,?)',
                    (new_id,metadata['token'],metadata['published_at'],metadata['updated_at'],metadata['observed_at']))
            if 'listing_map_points' in tables:
                point=source.execute('SELECT * FROM listing_map_points WHERE listing_id=?',(row['id'],)).fetchone()
                if point:
                    destination.execute('INSERT INTO listing_map_points VALUES (?,?,?,?)',
                                        (new_id,point['longitude'],point['latitude'],point['source']))
            if 'area_metadata' in tables:
                for area in source.execute('SELECT * FROM area_metadata WHERE text_hash=?',(row['text_hash'],)):
                    destination.execute('INSERT OR IGNORE INTO area_metadata VALUES (?,?,?,?,?)',tuple(area))
            if 'ai_reviews' in tables:
                review=source.execute('SELECT * FROM ai_reviews WHERE listing_id=?',(row['id'],)).fetchone()
                if (review and review['text_hash']==row['text_hash'] and review['criteria_hash']==rubric
                        and review['screen_hash'] in (None,screen)):
                    target=destination.execute('SELECT * FROM listings WHERE id=?',(new_id,)).fetchone()
                    _save_decision(destination,target,_cached_decision(review),rubric,
                                   review['reviewed_at'],screen_hash=review['screen_hash'])
                    counts['reviews']+=1
        counts['imported']+=1
    return counts
