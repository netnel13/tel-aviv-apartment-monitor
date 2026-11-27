"""Hebrew owner commands and nonblocking export of the latest saved report."""
from pathlib import Path
import threading

from .telegram import send_message
from . import telemetry

COMMANDS=[('contacted','הדירות שסימנתי ששלחתי לגביהן הודעה'),('contact','סימון שלחתי הודעה: מספר מודעה'),('uncontact','ביטול סימון שלחתי הודעה: מספר מודעה'),('help','כל הפקודות והסבר על בדיקות ומועדפים'),('favorites','שליחת מודעות המועדפים עם תמונות וכפתורים'),
 ('report','שליחת הדוח האחרון ללא סריקה או AI'),('favorite','שמירת מודעה למועדפים: מספר מודעה'),
 ('unfavorite','הסרה מהמועדפים: מספר מודעה'),('notinterested','סימון לא מעוניין: מספר מודעה'),
 ('interested','ביטול לא מעוניין: מספר מודעה'),('draft','ניסוח פנייה להעתקה: מספר מודעה'),
 ('merge','איחוד דירות: שני מספרי מודעות'),('separate','הפרדת פרסום: מספר מודעה'),
 ('recheck','בקשת בדיקת AI ממוקדת: מספר מודעה'),('start','פתיחת העזרה או פעולה מהדוח')]
HELP='''פקודות מעקב הדירות
/help — כל הפקודות וההסברים
/contacted — הצגת הדירות שסימנת ששלחת לגביהן הודעה, כהודעות עם תמונה וכפתורים
/contact ID — סימון ״שלחתי הודעה״; מעקב בלבד, ללא שליחה למפרסם
/uncontact ID — ביטול הסימון
/favorites — כל דירה במועדפים כהודעה עם תמונה, פרטים, כפתורים ומצב הבדיקה החוזרת
/favorite — ללא מספר: זהה ל-/favorites
/report — הדוח האחרון שנוצר, עם תמונות וללא ״כל הפרסומים״; ללא סריקה או בדיקת AI חדשה
/favorite ID — שמירת דירה למועדפים
/unfavorite ID — הסרה מהמועדפים
/notinterested ID — הסתרת הדירה מההמלצות והפסקת התראות עליה
/interested ID — ביטול הסימון ״לא מעוניין״
/draft ID — הכנת טיוטת פנייה להעתקה; אין שליחה למפרסם
/merge ID ID — בקשת איחוד שתי קבוצות פרסומים, לאחר אישור
/separate ID — הפרדת פרסום מקבוצת כפילויות, לאחר אישור
/recheck ID — בקשת בדיקת AI חדשה לפרסום אחד, לאחר אישור; היא תבוצע ב-run או review-pending
/start — הצגת העזרה

ID הוא מספר המודעה בדוח או בהודעת הטלגרם.
״טרם בוצעה בדיקה חוזרת״ מתייחס לפתיחה חוזרת של הפרסום מאז השמירה למועדפים, בנפרד מהערכת ה-AI. מועדפי פייסבוק נבדקים במהלך סריקה, לכל היותר פעם ב-24 שעות. מקור קריא אינו אישור שהדירה זמינה; מקור שלא נקרא אינו הוכחה שהושכרה. למקורות יד2/טלגרם אין בדיקה חוזרת דרך פייסבוק.

סימוני ״לא מעוניין״ בטלגרם נשמרים במסד הנתונים, גם אחרי סריקות ובדוחות הבאים. אפשר לבטל בהודעה המקורית או בכל הפרסומים בדוח.
המאזין וה-Mac צריכים לפעול כדי שהפקודות יעבדו. /report לא מפעיל AI; /draft ובדיקת /recheck בעת ביצועה משתמשים במודל שהוגדר.'''

_report_lock=threading.Lock()


def _deliver_report(path):
    try:
        from .cli import send_report_to_telegram
        send_report_to_telegram(path,'דוח הדירות האחרון — מועדפים והמלצות, תמונות ומצב המערכת')
    except Exception as exc:
        telemetry.error('telegram_report_failed',exc)
        send_message('שליחת הדוח נכשלה. אפשר לנסות /report שוב. הדוח המקומי והמודעות השמורות לא שונו.')
    finally:
        _report_lock.release()


def start_report_delivery(path):
    # Export/photo downloads must not block favorite/dismissal callbacks.
    if not _report_lock.acquire(blocking=False):return False
    try:threading.Thread(target=_deliver_report,args=(Path(path),),daemon=True,name='telegram-report').start()
    except BaseException:
        _report_lock.release();raise
    return True
