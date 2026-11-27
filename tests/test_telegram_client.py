import asyncio
from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image
from telethon.tl import types
from apartment_monitor.telegram_client import credentials, message_urls, resize_photo, read_history, session_lock, authorize, fetch_messages
from apartment_monitor.telegram_import import PEER_ID, photo_data


def image_blob():
    output=BytesIO();Image.new('RGB',(1500,900),'blue').save(output,'JPEG');return output.getvalue()


class TelegramClientTests(unittest.TestCase):
    def test_credentials_validate_without_echoing_values(self):
        with patch.dict(os.environ,{'TELEGRAM_API_ID':'12345','TELEGRAM_API_HASH':'a'*32}):
            self.assertEqual(credentials(),(12345,'a'*32))
        with patch.dict(os.environ,{'TELEGRAM_API_ID':'not-an-id','TELEGRAM_API_HASH':'secret-value'}):
            with self.assertRaises(ValueError) as error:credentials()
        self.assertNotIn('secret-value',str(error.exception))
    def test_unicode_hidden_link_extraction(self):
        message=types.Message(id=1,peer_id=types.PeerUser(int(PEER_ID)),message='🏠 URL: Link',entities=[types.MessageEntityTextUrl(offset=8,length=4,url='https://www.yad2.co.il/realestate/item/test')])
        self.assertEqual(message_urls(message),['https://www.yad2.co.il/realestate/item/test'])
    def test_photo_is_bounded_jpeg(self):
        data=resize_photo(image_blob());self.assertEqual(photo_data(data),data)
        import base64
        with Image.open(BytesIO(base64.b64decode(data.split(',')[1]))) as img:
            self.assertEqual(img.size,(1000,600));self.assertEqual(img.format,'JPEG')
        self.assertIsNone(resize_photo(b'bad image'))
        self.assertIsNone(resize_photo(b'x'*5_000_001))
    def test_session_lock_private_and_exclusive(self):
        with TemporaryDirectory() as tmp:
            directory=Path(tmp)/'api'
            with session_lock(directory):
                with self.assertRaisesRegex(RuntimeError,'already running'):
                    with session_lock(directory):pass
            self.assertEqual(directory.stat().st_mode&0o777,0o700)


class TelegramHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_sources_stop_before_credentials_or_session_creation(self):
        for bot in ('aptapt_finder2_bot', 'Rent_tlv_bot'):
            with self.subTest(bot=bot), TemporaryDirectory() as tmp:
                directory = Path(tmp) / 'api'
                with patch.dict(os.environ, {'TELEGRAM_SOURCE_FETCH_ENABLED': 'false'}), patch('apartment_monitor.telegram_client.credentials') as creds:
                    with self.assertRaisesRegex(RuntimeError, 'source fetching is disabled'):
                        await fetch_messages(directory, bots=[bot], login=True)
                    creds.assert_not_called()
                    self.assertFalse(directory.exists())

    async def test_unauthorized_background_run_requires_explicit_login(self):
        client=SimpleNamespace(is_user_authorized=AsyncMock(return_value=False))
        with self.assertRaisesRegex(RuntimeError,'--login'):await authorize(client,Path('/unused'))
    async def test_identity_mismatch_never_reads_history(self):
        client=SimpleNamespace(get_entity=AsyncMock(return_value=SimpleNamespace(id=42,bot=True)))
        with self.assertRaisesRegex(RuntimeError,'identity'):await read_history(client)
    async def test_history_filters_direction_sender_age_and_downloads_photos(self):
        now=datetime(2026,10,24,12,tzinfo=timezone.utc)
        entity=SimpleNamespace(id=int(PEER_ID),bot=True)
        def message(mid,**changes):
            data=dict(id=mid,date=now,out=False,sender_id=entity.id,chat_id=entity.id,
                      raw_text='Apartment alert 2 rooms ₪7000',buttons=None,
                      get_entities_text=lambda:[(types.MessageEntityTextUrl(offset=0,length=1,url='https://www.yad2.co.il/realestate/item/test'),'x')],
                      photo=None)
            return SimpleNamespace(**dict(data,**changes))
        size=types.PhotoSizeProgressive(type='y',w=1200,h=900,sizes=[10000,50000])
        rows=[message(5,out=True),message(4,sender_id=1),message(3,photo=SimpleNamespace(sizes=[size])),
              message(2,date=now-timedelta(days=8)),message(1)]
        visited=[]
        async def iterate(peer,limit):
            self.assertIs(peer,entity);self.assertEqual(limit,20)
            for row in rows:visited.append(row.id);yield row
        client=SimpleNamespace(get_entity=AsyncMock(return_value=entity),iter_messages=iterate,
                               download_media=AsyncMock(return_value=image_blob()))
        records=await read_history(client,max_messages=20,now=now)
        self.assertEqual([r['id'] for r in records],['3'])
        self.assertNotIn(1,visited)
        self.assertTrue(records[0]['photo'].startswith('data:image/jpeg;base64,'))
        client.download_media.assert_awaited_once()
        self.assertEqual(client.download_media.await_args.kwargs['thumb'],'y')

    async def test_qr_approval_listener_starts_before_browser_opens(self):
        loop=asyncio.get_running_loop();started=asyncio.Event();approved=asyncio.Event()
        async def wait(timeout):
            started.set();await approved.wait()
        qr=SimpleNamespace(url='tg://login?token=test-only',wait=wait)
        client=SimpleNamespace(is_user_authorized=AsyncMock(return_value=False),qr_login=AsyncMock(return_value=qr))
        def open_browser(url):
            self.assertTrue(started.is_set())
            loop.call_soon_threadsafe(approved.set)
            return True
        with TemporaryDirectory() as tmp, patch('webbrowser.open',side_effect=open_browser):
            await authorize(client,Path(tmp),login=True)
            self.assertFalse((Path(tmp)/'login-qr.png').exists())

    async def test_second_bot_reads_structured_free_alerts_without_yad2_link(self):
        from apartment_monitor.telegram_import import BOTS
        peer=int(BOTS['Rent_tlv_bot']);entity=SimpleNamespace(id=peer,bot=True)
        now=datetime.now(timezone.utc)
        message=SimpleNamespace(id=6114,date=now,out=False,sender_id=peer,chat_id=peer,
            raw_text='להשכרה מחיר: ₪6800 חדרים: 2 עיר: תל אביב',buttons=None,photo=None,get_entities_text=lambda:[])
        async def iterate(entity,limit):yield message
        client=SimpleNamespace(get_entity=AsyncMock(return_value=entity),iter_messages=iterate)
        records=await read_history(client,bot='Rent_tlv_bot',now=now)
        self.assertEqual((records[0]['bot'],records[0]['peer']),('Rent_tlv_bot',str(peer)))
        client.get_entity.assert_awaited_once_with('Rent_tlv_bot')
