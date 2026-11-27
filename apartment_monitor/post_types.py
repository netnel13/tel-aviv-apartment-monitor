"""Cached semantic metadata for rejected posts; never discard the original data."""
import hashlib
from pathlib import Path
import shutil
import subprocess

from .review_queue import timestamp

ROOT=Path(__file__).resolve().parents[1]
PROMPT=ROOT/'prompts/post_types.md'
SCHEMA=ROOT/'prompts/post_types.schema.json'
KINDS={'housing_offer','non_listing','unknown'}


def ensure_table(conn):
    with conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS post_type_cache (
            reason_key TEXT PRIMARY KEY, post_type TEXT NOT NULL
            CHECK(post_type IN ('housing_offer','non_listing','unknown')),
            classified_at TEXT NOT NULL)''')


def reason_key(reason):
    version=PROMPT.read_bytes()+SCHEMA.read_bytes()
    return hashlib.sha256(version+' '.join((reason or '').split()).encode()).hexdigest()


def annotate(conn,rows):
    ensure_table(conn)
    cache=dict(conn.execute('SELECT reason_key,post_type FROM post_type_cache'))
    result=[]
    for original in rows:
        row=dict(original)
        kind='housing_offer' if row.get('source')=='yad2_feed' else 'unknown'
        if row.get('verdict')=='reject' and kind=='unknown':
            kind=cache.get(reason_key(row.get('reason')),'unknown')
        result.append(dict(row,post_type=kind))
    return result


def classify_rejections(conn,rows,*,codex_path=None,runner=subprocess.run,batch_size=60):
    from .review import _review_batch
    ensure_table(conn)
    known={row[0] for row in conn.execute('SELECT reason_key FROM post_type_cache')}
    pending={}
    for original in rows:
        row=dict(original)
        if row.get('source')=='yad2_feed' or row.get('verdict')!='reject' or not row.get('reason'):continue
        key=reason_key(row['reason'])
        if key not in known:pending.setdefault(key,row['reason'])
    if not pending:return 0,[]
    if not 1<=batch_size<=100:raise ValueError('Post-type batch size must be 1–100')
    codex_path=codex_path or shutil.which('codex')
    if not codex_path:return 0,['Post-type classification needs Codex CLI; unclassified records remain visible.']
    work=list(pending.items());done=0;errors=[]
    for start in range(0,len(work),batch_size):
        batch=work[start:start+batch_size]
        print(f'  Codex classifying post types {start+1}–{start+len(batch)}/{len(work)} unique rejection reasons…',flush=True)
        inputs=[dict(id=start+i+1,raw_text=reason) for i,(_,reason) in enumerate(batch)]
        try:
            items=_review_batch(inputs,codex_path=codex_path,runner=runner,
                                instructions=PROMPT.read_text(),schema_path=SCHEMA)
        except RuntimeError as exc:
            errors.append(f'Post-type classification stopped: {exc}');break
        expected={row['id']:key for row,(key,_) in zip(inputs,batch)}
        candidates={}
        for item in items:
            if isinstance(item,dict) and type(item.get('id')) is int and item['id'] in expected:
                candidates.setdefault(item['id'],[]).append(item)
        with conn:
            for ident,key in expected.items():
                choices=candidates.get(ident,[])
                if len(choices)!=1 or not isinstance(choices[0].get('post_type'),str) or choices[0]['post_type'] not in KINDS:
                    errors.append(f'Invalid post-type response for item {ident}; retained in report.');continue
                conn.execute('INSERT OR REPLACE INTO post_type_cache VALUES(?,?,?)',(key,choices[0]['post_type'],timestamp()))
                done+=1
    return done,errors
