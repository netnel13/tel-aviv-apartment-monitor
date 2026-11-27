"""Bounded JSONL operational logs. Never record post bodies, chats or credentials."""
from datetime import datetime, timezone
import fcntl
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import time
import uuid

_logger = None
_run_id = None
_service = None
_directory = None
_last_maintenance = 0.0
_FIELDS = {'command','group_url','stage','scan_id','elapsed_seconds','visible','saved','updated',
           'known_posts','duplicates','uncertain','ignored_image_only','fallback_attempts',
           'fallback_recovered','fallback_failed','fallback_budget_skips','fallback_cooldown_skips',
           'wait_seconds','wait_timeouts','stopped_by','model','effort','label','requested_posts',
           'valid_posts','invalid_posts','status','error_type','error_category','http_status',
           'retry_after','method','failures','delay_seconds','listing_id','heartbeat','frames'}


def category(error):
    if getattr(error,'category',None):return error.category
    text=str(error).lower()
    if 'usage limit' in text or 'quota' in text:return 'usage_limit'
    if '429' in text or 'rate limit' in text:return 'rate_limit'
    if '409' in text:return 'consumer_conflict'
    if '401' in text or 'login required' in text:return 'authentication'
    if '403' in text:return 'access_denied'
    if 'security check' in text:return 'security_check'
    if any(message in text for message in ('group membership pending', 'group membership required', 'group unavailable')):return 'group_access'
    if 'chrome window closed' in text or 'no such window' in text:return 'browser_closed'
    if 'timeout' in text or 'timed out' in text:return 'timeout'
    if isinstance(error,(ConnectionError,OSError)) or 'network' in text:return 'network'
    if 'invalid' in text or 'json' in text:return 'validation'
    return 'unexpected'


def redact(value):
    text=str(value)
    text=re.sub(r'\d{5,}:[A-Za-z0-9_-]{15,}', '[REDACTED]',text)
    text=re.sub(r'(?i)(bearer\s+|api[_-]?key[=: ]+)[^\s,;]+',r'\1[REDACTED]',text)
    text=re.sub(r'sk-[A-Za-z0-9_-]{12,}','[REDACTED]',text)
    return text[:500]


class LockedHandler(RotatingFileHandler):
    def emit(self,record):
        try:
            with open(self.baseFilename+'.lock','a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                # Another process may have rotated the path since this handle opened.
                if self.stream:
                    self.stream.close();self.stream=None
                super().emit(record)
        except OSError:
            pass  # A log failure must never discard saved listings or stop the listener.


def configure(directory,command,*,max_bytes=2_000_000,backups=4):
    global _logger,_run_id,_service,_directory,_last_maintenance
    close()
    _directory=Path(directory);_directory.mkdir(parents=True,exist_ok=True)
    _last_maintenance=0.0
    _run_id=uuid.uuid4().hex
    _service='telegram' if command=='telegram-listen' else 'monitor'
    _logger=logging.getLogger('apartment_monitor.events')
    _logger.setLevel(logging.INFO);_logger.propagate=False
    handler=LockedHandler(_directory/f'{_service}-events.jsonl',maxBytes=max_bytes,backupCount=backups,encoding='utf-8',delay=True)
    handler.setFormatter(logging.Formatter('%(message)s'));_logger.addHandler(handler)
    event('run_started',command=command)


def close():
    global _logger,_run_id
    if _logger:
        for h in list(_logger.handlers):h.close();_logger.removeHandler(h)
    _logger=None;_run_id=None


def run_id():return _run_id


def event(name,**fields):
    if _logger is None:return
    data={'timestamp':datetime.now(timezone.utc).isoformat(),'run_id':_run_id,'service':_service,'event':name}
    for key,value in fields.items():
        if key in _FIELDS:
            data[key]=redact(value) if isinstance(value,str) else value
    _logger.info(json.dumps(data,ensure_ascii=False))
    maintain_legacy()


def error(name,exc,**fields):
    import traceback
    frames=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name}
            for f in traceback.extract_tb(exc.__traceback__)[-4:]]
    event(name,error_type=type(exc).__name__,error_category=category(exc),
          http_status=getattr(exc,'http_status',None),retry_after=getattr(exc,'retry_after',None),frames=frames,**fields)


def maintain_legacy():
    """Copy/truncate legacy launchd files without invalidating its open descriptors."""
    global _last_maintenance
    if _directory is None or time.monotonic()-_last_maintenance<60:return
    _last_maintenance=time.monotonic()
    try:
        import shutil
        with (_directory/'.legacy-rotation.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            for name in ('favorites-bot.log','favorites-bot-error.log','scheduled-scan.log','scheduled-scan-error.log'):
                path=_directory/name
                if not path.exists() or path.stat().st_size<1_000_000:continue
                older=path.with_name(name+'.1');oldest=path.with_name(name+'.2')
                if older.exists():older.replace(oldest)
                shutil.copyfile(path,older)
                with path.open('r+') as stream:stream.truncate(0)
    except OSError:pass
