"""Targeted, cached area extraction without re-running suitability review."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import re

from .extract import normalize_text
from .review_queue import timestamp

ROOT=Path(__file__).resolve().parents[1]
PROMPT=ROOT/'prompts/area_metadata.md'
SCHEMA=ROOT/'prompts/area_metadata.schema.json'


def version():return hashlib.sha256(PROMPT.read_bytes()+SCHEMA.read_bytes()).hexdigest()


def ensure_table(conn):
    with conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS area_metadata (
            text_hash TEXT NOT NULL,version TEXT NOT NULL,area TEXT NOT NULL,
            evidence TEXT NOT NULL,extracted_at TEXT NOT NULL,PRIMARY KEY(text_hash,version))''')


def supported_area(area,evidence):
    from .report_readable import AREA_NAMES
    from .neighborhoods import resolve_name, normalized
    if area=='Unknown':return True
    text=' '+normalized(evidence)+' '
    key=next((key for key,aliases in AREA_NAMES.items() if normalized(area) in {normalized(key),*(normalized(alias) for alias in aliases)}),None)
    if key:
        aliases=AREA_NAMES[key]
    else:
        # New neighborhood names remain open, but need an explicit neighborhood cue.
        if re.search('[A-Za-z]',area) or (resolve_name(area) is None and not re.search(r"שכונת|בשכונה|שכונה\s*:|שכ[׳\"']\s*|ב?א(?:י)?זור\s+",evidence)):return False
        if re.match(r'^(?:שקטה|נעימה|מבוקשת|יוקרתית|חדשה|מרווחת)(?:\s|$)',area):return False
        aliases=(area,)
    return any(re.search(r'(?:^|\s)[בלמ]?'+re.escape(normalized(alias))+r'(?:\s|$)',text) for alias in aliases)


def source_quote(raw, evidence):
    """Recover the actual quote when an LLM only changes typographic quotes."""
    if not evidence.strip(): return None
    pieces=re.split(r"([\"'׳״‘’“”]|\s+)",evidence.strip())
    pattern=''.join(r"[\"'׳״‘’“”]" if piece in "\"'׳״‘’“”" and len(piece)==1
                    else r'\s+' if piece.isspace() else re.escape(piece) for piece in pieces)
    match=re.search(pattern,raw,re.I)
    return match.group() if match else None


def annotate(conn,rows):
    ensure_table(conn)
    cache={row[0]:(row[1],row[2]) for row in conn.execute('SELECT text_hash,area,evidence FROM area_metadata WHERE version=?',(version(),))}
    result=[]
    for original in rows:
        row=dict(original)
        if (saved:=cache.get(row.get('text_hash'))) and supported_area(*saved):
            row.update(area_metadata=saved[0],area_evidence=saved[1],neighborhood=saved[0])
        result.append(row)
    return result


def extract_areas(conn,listing_ids,*,codex_path=None,runner=subprocess.run):
    from .review import _review_batch
    from .review_batches import pack_batch
    ensure_table(conn)
    if not listing_ids:return 0,[]
    marks=','.join('?' for _ in listing_ids)
    rows=conn.execute(f'''SELECT l.* FROM listings l WHERE id IN ({marks}) AND NOT EXISTS (
        SELECT 1 FROM area_metadata a WHERE a.text_hash=l.text_hash AND a.version=?) ORDER BY id''',(*sorted(listing_ids),version())).fetchall()
    work=list({row['text_hash']:row for row in rows}.values())
    if not work:return 0,[]
    codex_path=codex_path or shutil.which('codex')
    if not codex_path:return 0,['Area extraction requires Codex CLI']
    from .neighborhoods import prompt_vocabulary
    instructions=PROMPT.read_text()+'\n\n'+prompt_vocabulary()
    done=0;errors=[]
    while work:
        batch,_=pack_batch(work,stage='screen',limit=12,rubric=instructions,schema=SCHEMA.read_text(),budget=24000)
        work=work[len(batch):]
        print(f'  Codex extracting area metadata: {len(batch)} unique posts…',flush=True)
        try:
            items=_review_batch(batch,codex_path=codex_path,runner=runner,instructions=instructions,schema_path=SCHEMA)
        except RuntimeError as exc:errors.append(str(exc));break
        by_id={}
        expected={row['id'] for row in batch}
        for item in items:
            if isinstance(item,dict) and type(item.get('id')) is int and item['id'] in expected:by_id.setdefault(item['id'],[]).append(item)
        with conn:
            for row in batch:
                choices=by_id.get(row['id'],[])
                item=choices[0] if len(choices)==1 else {}
                area=item.get('area');evidence=item.get('evidence')
                valid=isinstance(area,str) and 0<len(area.strip())<=100 and '\n' not in area and isinstance(evidence,str) and len(evidence)<=500
                if valid and area!='Unknown':
                    evidence=source_quote(row['raw_text'],evidence) or evidence
                valid=valid and supported_area(area,evidence) and (area=='Unknown' or (bool(evidence.strip()) and normalize_text(evidence) in normalize_text(row['raw_text'])))
                current=conn.execute('SELECT text_hash FROM listings WHERE id=?',(row['id'],)).fetchone()
                if not valid or current is None or current[0]!=row['text_hash']:
                    errors.append(f'Area metadata for #{row["id"]} was invalid or stale; kept existing metadata. Area: {area!r}; evidence: {evidence!r}');continue
                conn.execute('INSERT OR REPLACE INTO area_metadata VALUES(?,?,?,?,?)',
                             (row['text_hash'],version(),area.strip(),evidence,timestamp()))
                done+=1
    return done,errors
