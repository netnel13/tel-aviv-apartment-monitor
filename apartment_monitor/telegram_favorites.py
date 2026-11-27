"""Single long-poll consumer for the owner's favorite actions."""
import fcntl
import os
from pathlib import Path
import re
import time

from . import favorites, telemetry
from .telegram import api_call, send_message


def handle(conn, update):
    owner = os.environ.get('TELEGRAM_CHAT_ID', '')
    callback = update.get('callback_query')
    message = (callback or {}).get('message', {}) if callback else update.get('message', {})
    sender = (callback or message).get('from', {})
    chat = message.get('chat', {})
    if chat.get('type') != 'private' or str(chat.get('id')) != owner or str(sender.get('id')) != owner:
        return None  # Buttons/commands from other users cannot mutate the owner's DB.
    text = (callback.get('data', '') if callback else message.get('text', '')).strip()
    text=re.sub(r'^(/\w+)@\w+(?=\s|$)',r'\1',text)
    if text.startswith('/start '):
        text = text.split(maxsplit=1)[1]
    from .telegram_commands import HELP
    if text in {'/help','/start'}:return {'text':HELP}
    if text=='/report':
        path=Path(conn.execute('PRAGMA database_list').fetchone()[2]).parent/'report.html'
        if not path.is_file():return {'text':'עדיין אין דוח שמור. יש להריץ run או report במחשב ואז לבקש /report שוב.'}
        return {'text':'מכין את הדוח האחרון לשליחה עם תמונות. אין סריקה או בדיקת AI חדשה.','report_path':path}
    contact_command=re.fullmatch(r'(contact|uncontact)_(\d+)|/(contact|uncontact) (\d+)',text)
    if contact_command:
        from .contacted import set_state
        action=contact_command[1] or contact_command[3]
        ident=int(contact_command[2] or contact_command[4])
        try:set_state(conn,ident,action=='contact')
        except ValueError as exc:return {'text':str(exc),'callback':callback}
        return {'text':'נשמר ״שלחתי הודעה״. להצגת הדירות: /contacted' if action=='contact' else 'הסימון ״שלחתי הודעה״ בוטל.',
                'callback':callback,'listing_id':ident,'enabled':bool(favorites.state(conn,ident))}
    interest_command=re.fullmatch(r'(notint|restore)_(\d+)|/(notinterested|interested) (\d+)',text)
    if interest_command:
        from .interest import set_state
        action=interest_command[1] or ('notint' if interest_command[3]=='notinterested' else 'restore')
        ident=int(interest_command[2] or interest_command[4]);dismissed=action=='notint'
        try:set_state(conn,ident,dismissed)
        except ValueError as exc:return {'text':str(exc),'callback':callback}
        return {'text':('סומנה ״לא מעוניין״. הדירה הוסתרה מההמלצות ולא יישלחו עליה התראות.' if dismissed else 'הסימון ״לא מעוניין״ בוטל. יש לרענן את הדוח.'),
                'callback':callback,'listing_id':ident,'enabled':bool(favorites.state(conn,ident)),'rebuild':True}
    from .telegram_quality import handle as handle_quality
    try:
        quality_reply=handle_quality(conn,text,callback)
    except ValueError as exc:
        return {'text':str(exc),'callback':callback}
    if quality_reply:return quality_reply
    outreach_action = re.fullmatch(r'out(yes|no)_([a-f0-9]{32})',text) if callback else None
    if outreach_action:
        return {'text':'שליחת וואטסאפ אוטומטית כבויה. אפשר להעתיק את טיוטת הפנייה ולשלוח בעצמך.','callback':callback}
    inquiry = re.fullmatch(r'(?:inq_|/draft )(\d+)', text)
    if inquiry:
        return {'text':'מכין טיוטת פנייה להעתקה…','callback':callback,'inquiry_listing':int(inquiry[1])}
    command = re.fullmatch(r'(fav|unfav)_(\d+)|/(favorite|unfavorite) (\d+)', text)
    if command:
        action = command[1] or ('fav' if command[3] == 'favorite' else 'unfav')
        listing_id = int(command[2] or command[4])
        try:
            favorites.set_favorite(conn, listing_id, action == 'fav')
        except ValueError:
            return {'text': 'המודעה אינה קיימת במסד הנתונים.', 'callback': callback}
        return {'text': ('★ נשמרה במועדפים' if action == 'fav' else 'הוסרה מהמועדפים') + f' #{listing_id}',
                'callback': callback, 'listing_id': listing_id, 'enabled': action == 'fav', 'rebuild': True}
    if text in {'/favorites','/favorite','/contacted'}:
        from .interest import ids as dismissed_ids
        dismissed=dismissed_ids(conn)
        from .contacted import dates,description
        contacted=dates(conn);contact_view=text=='/contacted'
        cards=[];seen=set()
        table='contacted_listings' if contact_view else 'favorites'
        for item in conn.execute(f'SELECT listing_id FROM {table} ORDER BY created_at DESC').fetchall():
            row=favorites.latest(conn,item['listing_id'])
            if not row or row['id'] in seen or (not contact_view and row['id'] in dismissed):continue
            seen.add(row['id'])
            _,review=favorites.snapshot(conn,row)
            cards.append({'row':dict(row),'review':dict(review) if review is not None else None,
                          'heading':'✉️ דירה ששלחתי לגביה הודעה' if contact_view else '★ דירה מהמועדפים',
                          'check_note':(description(contacted[row['id']])+'\n' if row['id'] in contacted else '')+
                          (favorites.check_description(conn,row['id']) if favorites.state(conn,row['id']) else 'הזמינות לא אומתה')})
        if contact_view:return {'text':f'✉️ שולח {len(cards)} דירות שסימנת שפנית לגביהן:' if cards else 'אין עדיין דירות שסומנו ״שלחתי הודעה״.', 'favorite_cards':cards}
        return {'text':f'★ שולח {len(cards)} דירות מהמועדפים:' if cards else 'אין מועדפים להצגה. אפשר לשמור דרך ☆ למועדפים; מודעות שסומנו ״לא מעוניין״ מוסתרות.',
                'favorite_cards':cards}
    if text.startswith('/'):
        return {'text':'הפקודה לא זוהתה.\n\n'+HELP}
    return None


def consume(conn, updates):
    """Commit each action and cursor together before best-effort acknowledgement."""
    token = os.environ['TELEGRAM_BOT_TOKEN']
    for update in sorted(updates, key=lambda u:u['update_id']):
        current = conn.execute('SELECT offset FROM telegram_cursor WHERE id=1').fetchone()
        if current and update['update_id'] < current[0]:
            continue
        with conn:
            reply = handle(conn, update)
            conn.execute('INSERT INTO telegram_cursor(id,offset) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET offset=excluded.offset',
                         (update['update_id'] + 1,))
        if not reply:
            continue
        if reply.get('rebuild'):
            try:
                from .cli import rebuild_report
                rebuild_report(conn)
            except Exception as exc:
                print(f'Report refresh failed: {type(exc).__name__}', flush=True)
        try:
            callback = reply.get('callback')
            if callback:
                api_call(token, 'answerCallbackQuery', {'callback_query_id':callback['id'], 'text':reply['text'][:180]})
                if reply.get('reply_markup') or reply.get('followup'):
                    send_message(reply['text'],reply_markup=reply.get('reply_markup'))
                if 'listing_id' in reply:
                    row = favorites.latest(conn, reply['listing_id'])
                    api_call(token, 'editMessageReplyMarkup', {
                        'chat_id': os.environ['TELEGRAM_CHAT_ID'],
                        'message_id': callback['message']['message_id'],
                        'reply_markup': favorites.keyboard_for(conn,row)})
            else:
                # Keep each message within Telegram's length limit.
                text = reply['text']
                for start in range(0, len(text), 4000):
                    markup = reply.get('reply_markup')
                    if 'listing_id' in reply:
                        row = favorites.latest(conn, reply['listing_id'])
                        markup = favorites.keyboard_for(conn,row)
                    send_message(text[start:start+4000], reply_markup=markup)
        except Exception as exc:
            print(f'Favorite saved; Telegram acknowledgement failed: {type(exc).__name__}', flush=True)
        cards=reply.get('favorite_cards',[])
        for index,card in enumerate(cards):
            if index:time.sleep(1)  # Avoid sending a burst to the same private chat.
            row=card['row']
            try:
                from .cli import send_listing_to_telegram
                send_listing_to_telegram(row,card['review'],
                    reply_markup=favorites.keyboard_for(conn,row),
                    heading=card['heading'],check_note=card['check_note'])
            except Exception as exc:
                telemetry.error('telegram_favorite_card_failed',exc,listing_id=row['id'])
                send_message(f'לא ניתן היה לשלוח את מודעה #{row["id"]}. אפשר לבקש את הרשימה שוב.')
        if reply.get('report_path'):
            from .telegram_commands import start_report_delivery
            if not start_report_delivery(reply['report_path']):
                send_message('דוח כבר נמצא בהכנה לשליחה; אין צורך לבקש שוב.')
        if reply.get('inquiry_listing'):
            from .inquiries import deliver_inquiry
            try:
                deliver_inquiry(conn,reply['inquiry_listing'])
            except Exception as exc:
                telemetry.error('inquiry_failed',exc,listing_id=reply['inquiry_listing'])
                print(f'Inquiry draft failed: {type(exc).__name__}',flush=True)
                send_message('לא ניתן היה להכין את הפנייה. אפשר לנסות שוב: /draft ' + str(reply['inquiry_listing']))



def listen(conn):
    token = os.environ.get('TELEGRAM_BOT_TOKEN')
    if not token or not os.environ.get('TELEGRAM_CHAT_ID'):
        raise RuntimeError('Configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID first')
    database = conn.execute('PRAGMA database_list').fetchone()[2]
    with Path(database).with_suffix('.bot.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another Telegram favorites listener is already running') from None
        from .telegram_commands import COMMANDS
        try:api_call(token,'setMyCommands',{'commands':[{'command':command,'description':description} for command,description in COMMANDS],'scope':{'type':'chat','chat_id':os.environ['TELEGRAM_CHAT_ID']}})
        except Exception as exc:telemetry.error('telegram_commands_failed',exc)
        print('Telegram favorites listener ready.', flush=True)
        telemetry.event('telegram_listener_ready')
        failures=0;last_heartbeat=0.0
        while True:
            try:
                cursor = conn.execute('SELECT offset FROM telegram_cursor WHERE id=1').fetchone()
                updates = api_call(token, 'getUpdates', {'offset':cursor[0] if cursor else 0,
                    'timeout':25, 'allowed_updates':['message','callback_query']})
                if failures:telemetry.event('telegram_listener_recovered',failures=failures)
                failures=0
                if time.monotonic()-last_heartbeat>=60:
                    telemetry.event('telegram_heartbeat',heartbeat=True);last_heartbeat=time.monotonic()
                consume(conn, updates.get('result', []))
            except KeyboardInterrupt:
                return
            except Exception as exc:
                failures+=1
                delay=max(min(60,5*2**min(failures-1,4)),getattr(exc,'retry_after',0) or 0)
                telemetry.error('telegram_listener_retry',exc,failures=failures,delay_seconds=delay)
                from datetime import datetime
                print(f'{datetime.now().astimezone().isoformat()} Telegram retry: {telemetry.category(exc)}; HTTP {getattr(exc,"http_status",None)}; {type(exc).__name__}; next attempt in {delay}s',flush=True)
                time.sleep(delay)
