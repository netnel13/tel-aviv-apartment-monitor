"""Copy-only inquiry drafts and retained, disabled WhatsApp test outbox."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid

import phonenumbers

BASE = Path(__file__).resolve().parent.parent


def settings():
    # Keep outreach credentials/settings independent of the working monitor.
    values = {}
    from dotenv import dotenv_values
    values.update(dotenv_values(BASE / '.env.outreach'))
    values.update({k:v for k,v in os.environ.items() if k.startswith('OUTREACH_')})
    return values


def test_phone():
    value = settings().get('OUTREACH_TEST_PHONE')
    if not value:
        raise ValueError('Configure OUTREACH_TEST_PHONE in .env.outreach')
    number = phonenumbers.parse(value, None)
    if not phonenumbers.is_valid_number(number):
        raise ValueError('Invalid outreach test phone')
    return phonenumbers.format_number(number,phonenumbers.PhoneNumberFormat.E164)


def root():
    value = settings().get('OUTREACH_DATA_DIR')
    return Path(value).expanduser() if value else BASE / 'monitor-data/outreach-test'


def connect():
    folder=root();folder.mkdir(parents=True,exist_ok=True,mode=0o700)
    conn=sqlite3.connect(folder/'outbox.sqlite3',timeout=10)
    conn.row_factory=sqlite3.Row
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, recipient TEXT NOT NULL, context TEXT NOT NULL,
            created_at TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS drafts (
            id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, message TEXT NOT NULL,
            digest TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'proposed',
            created_at TEXT NOT NULL, approved_at TEXT, expires_at TEXT,
            approved_by TEXT, sent_at TEXT, receipt TEXT);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY, draft_id TEXT, event TEXT NOT NULL,
            created_at TEXT NOT NULL);
    ''')
    (folder/'outbox.sqlite3').chmod(0o600)
    return conn


def now():
    return datetime.now(timezone.utc).isoformat()


def event(conn,draft_id,kind):
    conn.execute('INSERT INTO events(draft_id,event,created_at) VALUES(?,?,?)',(draft_id,kind,now()))


def create_test(conn):
    conversation=uuid.uuid4().hex
    context={'mode':'test','property':'דירת בדיקה בלבד','city':'תל אביב',
        'rent_ils':7000,'rooms':2,'entry_date':None,'arnona':None,'vaad_bayit':None,
        'pets':None,'visit_availability':[],
        'instructions':'Fictional apartment. Ask availability first, then only missing questions. Never confirm a visit without owner availability.'}
    with conn:
        conn.execute('INSERT INTO conversations(id,recipient,context,created_at) VALUES(?,?,?,?)',
                     (conversation,test_phone(),json.dumps(context,ensure_ascii=False),now()))
    return conversation


def conversation(conn,identifier):
    row=conn.execute('SELECT * FROM conversations WHERE id=?',(identifier,)).fetchone()
    if row is None or row['revoked']:
        raise ValueError('Unknown or revoked conversation')
    if json.loads(row['context']).get('mode') == 'copy':
        if row['recipient']:
            raise ValueError('Copy-only conversations cannot have a recipient')
        return row
    if row['recipient'] != test_phone():
        raise ValueError('Conversation destination no longer matches the test allowlist')
    if json.loads(row['context']).get('mode') != 'test':
        raise ValueError('Only fictional test conversations are enabled')
    return row


def digest(recipient,message,context):
    return hashlib.sha256(json.dumps([recipient,message,context],ensure_ascii=False).encode()).hexdigest()


def propose(conn,identifier,message):
    if not isinstance(message,str) or not message.strip() or len(message)>1800:
        raise ValueError('Message must contain 1–1800 characters')
    conn.execute('BEGIN IMMEDIATE')
    try:
        row=conversation(conn,identifier)
        if json.loads(row['context']).get('mode') == 'copy':
            message=message.strip()
            if len(message.encode('utf-16-le'))//2 > 256:
                raise ValueError('Copy inquiry must fit 256 characters; shorten it')
        else:
            message='[בדיקה בלבד]\n'+message.removeprefix('[בדיקה בלבד]\n').strip()
        existing=conn.execute("SELECT id FROM drafts WHERE conversation_id=? AND message=? AND state IN ('proposed','approved','sending','sent','unknown') ORDER BY created_at DESC LIMIT 1",(identifier,message)).fetchone()
        if existing:
            conn.commit();return existing[0]
        identifier_draft=uuid.uuid4().hex
        conn.execute("UPDATE drafts SET state='superseded' WHERE conversation_id=? AND state IN ('proposed','approved')",(identifier,))
        conn.execute('INSERT INTO drafts(id,conversation_id,message,digest,created_at) VALUES(?,?,?,?,?)',
            (identifier_draft,identifier,message,digest(row['recipient'],message,row['context']),now()))
        event(conn,identifier_draft,'proposed')
        conn.commit()
        return identifier_draft
    except Exception:
        conn.rollback();raise


def get_draft(conn,identifier):
    row=conn.execute('SELECT * FROM drafts WHERE id=?',(identifier,)).fetchone()
    if row is None:
        raise ValueError('Unknown draft')
    return row


def approve(conn,identifier,owner):
    expected=os.environ.get('TELEGRAM_CHAT_ID','')
    if not expected or str(owner)!=expected:
        raise ValueError('Only the configured Telegram owner can approve')
    conn.execute('BEGIN IMMEDIATE')
    try:
        draft=get_draft(conn,identifier)
        row=conversation(conn,draft['conversation_id'])
        if json.loads(row['context']).get('mode') == 'copy':
            raise ValueError('Copy-only drafts cannot be approved or sent')
        if draft['digest'] != digest(row['recipient'],draft['message'],row['context']):
            raise ValueError('Draft changed; a fresh approval is required')
        if draft['state']=='approved':
            conn.commit();return
        if draft['state']!='proposed':
            raise ValueError('Draft is no longer awaiting approval')
        expires=(datetime.now(timezone.utc)+timedelta(minutes=30)).isoformat()
        conn.execute("UPDATE drafts SET state='approved',approved_at=?,expires_at=?,approved_by=? WHERE id=?",(now(),expires,str(owner),identifier))
        event(conn,identifier,'owner_approved');conn.commit()
    except Exception:
        conn.rollback();raise


def reject(conn,identifier):
    with conn:
        changed=conn.execute("UPDATE drafts SET state='rejected' WHERE id=? AND state IN ('proposed','approved')",(identifier,)).rowcount
        if changed:event(conn,identifier,'owner_rejected')


def revoke(conn,identifier):
    with conn:
        conn.execute('UPDATE conversations SET revoked=1 WHERE id=?',(identifier,))
        conn.execute("UPDATE drafts SET state='revoked' WHERE conversation_id=? AND state IN ('proposed','approved')",(identifier,))


def send(conn,identifier,transport=None):
    """Claim an exact approved draft once; the model never supplies a destination."""
    if settings().get('OUTREACH_LIVE_ENABLED')!='1' and transport is None:
        raise ValueError('Live test sending is disabled')
    conn.execute('BEGIN IMMEDIATE')
    try:
        draft=get_draft(conn,identifier)
        if draft['state']=='sent':
            conn.commit();return 'already sent'
        if draft['state']!='approved' or not draft['expires_at'] or draft['expires_at']<=now():
            raise ValueError('An unexpired owner approval is required')
        if draft['approved_by'] != os.environ.get('TELEGRAM_CHAT_ID'):
            raise ValueError('Approval owner no longer matches')
        row=conversation(conn,draft['conversation_id'])
        if json.loads(row['context']).get('mode') == 'copy':
            raise ValueError('Copy-only drafts cannot be approved or sent')
        if draft['digest'] != digest(row['recipient'],draft['message'],row['context']):
            raise ValueError('Message or context changed after approval')
        conn.execute("UPDATE drafts SET state='sending' WHERE id=?",(identifier,))
        event(conn,identifier,'send_claimed');conn.commit()
    except Exception:
        conn.rollback();raise
    try:
        receipt=(transport or hermes_send)(row['recipient'],draft['message'])
    except Exception:
        # A timeout may follow successful delivery. Never automatically resend.
        with conn:
            conn.execute("UPDATE drafts SET state='unknown' WHERE id=?",(identifier,))
            event(conn,identifier,'delivery_unknown')
        raise RuntimeError('Delivery is uncertain; check WhatsApp before any retry') from None
    with conn:
        conn.execute("UPDATE drafts SET state='sent',sent_at=?,receipt=? WHERE id=?",(now(),str(receipt)[:1000],identifier))
        event(conn,identifier,'sent')
    return 'sent'


def hermes_send(recipient,message):
    # Recheck at the transport boundary, including for direct Python callers.
    if settings().get('OUTREACH_LIVE_ENABLED')!='1' or recipient!=test_phone():
        raise ValueError('WhatsApp test destination is blocked')
    from .outreach_hermes import deliver
    return deliver(recipient,message)


def request_approval(conn,identifier):
    from .telegram import send_message
    from .contacts import display_phone
    draft=get_draft(conn,identifier)
    row=conversation(conn,draft['conversation_id'])
    if draft['state']!='proposed':raise ValueError('Only pending drafts can be submitted')
    message=(f"🧪 WhatsApp test — approval required\nRecipient: {display_phone(row['recipient'])}\n"
             f"Fictional apartment; only your configured test number can receive this.\n\n{draft['message']}\n\n"
             'Approve sends this exact message once. Approval expires after 30 minutes.')
    send_message(message,reply_markup={'inline_keyboard':[[
        {'text':'Approve test send','callback_data':'outyes_'+identifier},
        {'text':'Reject','callback_data':'outno_'+identifier}]]})


def owner_callback(identifier,owner,enabled):
    with connect() as conn:
        if enabled:
            approve(conn,identifier,owner)
        else:
            if str(owner)!=os.environ.get('TELEGRAM_CHAT_ID'):raise ValueError('Owner required')
            reject(conn,identifier)


def dispatch(identifier):
    with connect() as conn:return send(conn,identifier)


def main():
    from .cli import setup_env
    setup_env()
    parser=argparse.ArgumentParser(description='Isolated, owner-approved WhatsApp outreach test')
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('new-test')
    sub.add_parser('status')
    for name in ('show','request-approval','send','revoke'):
        cmd=sub.add_parser(name);cmd.add_argument('id')
    proposal=sub.add_parser('propose');proposal.add_argument('conversation');proposal.add_argument('--file',required=True,type=Path)
    args=parser.parse_args()
    with connect() as conn:
        if args.command=='new-test':print(create_test(conn))
        elif args.command=='propose':print(propose(conn,args.conversation,args.file.read_text()))
        elif args.command=='request-approval':request_approval(conn,args.id);print('Owner approval requested in Telegram.')
        elif args.command=='send':print(send(conn,args.id))
        elif args.command=='revoke':revoke(conn,args.id);print('Conversation revoked.')
        elif args.command=='show':
            draft=get_draft(conn,args.id);row=conversation(conn,draft['conversation_id'])
            print(json.dumps(dict(draft,recipient=row['recipient']),ensure_ascii=False,indent=2))
        elif args.command=='status':
            for row in conn.execute('SELECT id,conversation_id,state,created_at FROM drafts ORDER BY created_at DESC LIMIT 20'):print(dict(row))


if __name__=='__main__':main()
