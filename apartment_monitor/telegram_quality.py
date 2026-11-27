"""Owner-only confirmations, invoked after the Telegram listener's auth check."""
import re
from . import property_controls


def handle(conn,text,callback=None):
    if text=='dupcancel':return dict(text='הבקשה בוטלה.',callback=callback)
    tools=re.fullmatch(r'duplicates_(\d+)',text)
    if tools:
        ident=int(tools[1])
        return dict(followup=True,text=property_controls.describe(conn,ident)+f'\n\nלאיחוד עם מודעה אחרת שלחו:\n/merge {ident} ID\nלהפרדת הפרסום הזה מהקבוצה:\n/separate {ident}\nלבדיקת AI חדשה רק לפרסום הזה:\n/recheck {ident}',callback=callback,reply_markup={'inline_keyboard':[[{'text':'בקשת בדיקה ממוקדת','callback_data':f'recheck_{ident}'}]]})
    merge=re.fullmatch(r'(?:merge_|/merge )(\d+)[_ ](\d+)',text)
    split=re.fullmatch(r'(?:split_|/separate )(\d+)',text)
    review=re.fullmatch(r'(?:recheck_|/recheck )(\d+)',text)
    if merge:
        a,b=int(merge[1]),int(merge[2])
        details=property_controls.describe(conn,a)+'\n\n'+property_controls.describe(conn,b)
        return dict(text='לאחד את שתי קבוצות הפרסומים לדירה אחת? המקורות נשמרים.\n\n'+details,
                    callback=callback,reply_markup={'inline_keyboard':[[{'text':'אישור איחוד','callback_data':f'dupmerge_{a}_{b}'},{'text':'ביטול','callback_data':'dupcancel'}]]})
    if split or review:
        ident=int((split or review)[1]);details=property_controls.describe(conn,ident)
        label,action=('הפרדת הפרסום מהדירה המאוחדת','dupsplit') if split else ('בדיקת AI חדשה לפרסום הזה בלבד','dupreview')
        suffix=' ההפרדה תישמר גם בסריקות הבאות.' if split else ' הבדיקה תיכנס לתור ותשתמש במנוי רק כשמריצים run או review-pending.'
        return dict(text=label+'?'+suffix+'\n\n'+details,callback=callback,
                    reply_markup={'inline_keyboard':[[{'text':'אישור','callback_data':f'{action}_{ident}'},{'text':'ביטול','callback_data':'dupcancel'}]]})
    confirmed=re.fullmatch(r'dup(merge|split|review)_(\d+)(?:_(\d+))?',text) if callback else None
    if confirmed:
        action,ident=confirmed[1],int(confirmed[2])
        if action=='merge' and confirmed[3]:
            changed=property_controls.merge(conn,ident,int(confirmed[3]))
            text='הפרסומים אוחדו. יש לרענן את הדוח.' if changed else 'הפרסומים כבר מאוחדים.'
        elif action=='split':
            changed=property_controls.separate(conn,ident)
            text='הפרסום הופרד. ההחלטה נשמרה לסריקות הבאות. יש לרענן את הדוח.' if changed else 'הפרסום כבר מוצג בנפרד.'
        elif action=='review':
            from .quality import request_refresh
            request_refresh(conn,ident)
            text='נוספה בדיקה ממוקדת לתור. להרצה: review-pending או run.'
        else:return None
        return dict(text=text,callback=callback,rebuild=True)
    return None
