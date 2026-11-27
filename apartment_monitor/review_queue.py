"""Durable review jobs and a single-worker lock shared by manual and scheduled runs."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from pathlib import Path
import sqlite3


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_queue(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS review_jobs (
        listing_id INTEGER PRIMARY KEY REFERENCES listings(id),
        text_hash TEXT NOT NULL, criteria_hash TEXT NOT NULL DEFAULT '',
        stage TEXT NOT NULL DEFAULT 'screen' CHECK(stage IN ('screen','detail')),
        status TEXT NOT NULL DEFAULT 'pending'
          CHECK(status IN ('pending','reviewing','completed','failed')),
        attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT,
        queued_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    conn.execute('''CREATE TABLE IF NOT EXISTS review_refresh_requests (
        listing_id INTEGER PRIMARY KEY,text_hash TEXT NOT NULL,requested_at TEXT NOT NULL)''')
    conn.execute("CREATE INDEX IF NOT EXISTS idx_review_jobs_status ON review_jobs(status)")


def enqueue(conn: sqlite3.Connection, listing_id: int, text_hash: str,
            criteria_hash: str = '') -> None:
    """Called in the same transaction that saves a new or edited post."""
    now = timestamp()
    conn.execute("""INSERT INTO review_jobs
        (listing_id,text_hash,criteria_hash,queued_at,updated_at) VALUES (?,?,?,?,?)
        ON CONFLICT(listing_id) DO UPDATE SET text_hash=excluded.text_hash,
        criteria_hash=excluded.criteria_hash,stage='screen',status='pending',
        attempts=0,last_error=NULL,queued_at=excluded.queued_at,updated_at=excluded.updated_at
        WHERE review_jobs.text_hash != excluded.text_hash
          OR (excluded.criteria_hash != '' AND review_jobs.criteria_hash != excluded.criteria_hash)""",
        (listing_id, text_hash, criteria_hash, now, now))


def transition(conn, row, rubric_hash: str, status: str, *, stage: str | None = None,
               error: str | None = None) -> None:
    conn.execute("""UPDATE review_jobs SET status=?,stage=COALESCE(?,stage),last_error=?,
        attempts=attempts+?,updated_at=? WHERE listing_id=? AND text_hash=? AND criteria_hash=?""",
        (status, stage, error, int(status == 'reviewing'), timestamp(), row['id'],
         row['text_hash'], rubric_hash))


@contextmanager
def worker_lock(conn):
    database = conn.execute('PRAGMA database_list').fetchone()[2]
    if not database:
        raise RuntimeError('Review queue requires a persistent SQLite database')
    path = Path(database).with_suffix('.review.lock')
    with path.open('a+') as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError('Another AI review worker is already running; jobs remain queued') from exc
        try:
            # An exclusive lock proves any previously marked worker has stopped.
            with conn:
                conn.execute("UPDATE review_jobs SET status='pending', updated_at=? WHERE status='reviewing'",
                             (timestamp(),))
            yield
        finally:
            with conn:
                conn.execute("UPDATE review_jobs SET status='pending', updated_at=? WHERE status='reviewing'",
                             (timestamp(),))
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
