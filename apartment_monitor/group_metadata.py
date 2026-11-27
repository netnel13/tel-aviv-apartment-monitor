"""Cache public group names from the already loaded Facebook page."""
import re
from datetime import datetime, timezone
from .health import group_url


def remember(conn, url, title):
    if not isinstance(title, str): return
    name=re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", title).strip()
    name=re.sub(r"^\(\d+\)\s*", "", name)
    name=re.sub(r"\s*[|–-]\s*Facebook\s*$", "", name, flags=re.I).strip()
    url=group_url(url)
    if not url or not name or name.lower() in {'facebook','log in to facebook','facebook – log in or sign up'}: return
    with conn:
        conn.execute('INSERT INTO group_metadata VALUES(?,?,?) ON CONFLICT(group_url) DO UPDATE SET name=excluded.name,updated_at=excluded.updated_at',
                     (url,name,datetime.now(timezone.utc).isoformat()))
