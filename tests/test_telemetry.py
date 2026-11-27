import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from apartment_monitor import telemetry
from apartment_monitor.telegram import api_call,TelegramAPIError
from apartment_monitor.store import connect,capture,record_scan_run
from apartment_monitor.scanner import ScanCounts


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.path=Path(self.tmp.name)
    def tearDown(self):telemetry.close();self.tmp.cleanup()
    def events(self):return [json.loads(line) for line in (self.path/'monitor-events.jsonl').read_text().splitlines()]
    def test_json_metadata_has_timestamps_run_ids_and_redacts_credentials(self):
        telemetry.configure(self.path,'scan')
        token='123456789:abcdefghijklmnopqrstuvwxyz123456'
        telemetry.event('test',group_url='https://example.com/bot'+token,token=token,raw_text='private text',message='private message')
        data=self.events();self.assertEqual(data[0]['run_id'],data[1]['run_id']);self.assertIn('+00:00',data[1]['timestamp'])
        text=(self.path/'monitor-events.jsonl').read_text()
        self.assertNotIn(token,text);self.assertNotIn('private text',text);self.assertNotIn('private message',text)
    def test_structured_rotation_is_bounded(self):
        telemetry.configure(self.path,'scan',max_bytes=700,backups=2)
        for _ in range(30):telemetry.event('sample',label='x'*200)
        files=list(self.path.glob('monitor-events.jsonl*'))
        self.assertTrue((self.path/'monitor-events.jsonl.2').exists())
        self.assertFalse((self.path/'monitor-events.jsonl.3').exists())
        for path in files:
            if path.suffix!='.lock':
                for line in path.read_text().splitlines():json.loads(line)
    def test_telegram_conflict_is_classified_without_token_leaks(self):
        telemetry.configure(self.path,'scan')
        token='123456789:abcdefghijklmnopqrstuvwxyz123456'
        with patch('apartment_monitor.telegram.urlopen',side_effect=HTTPError('https://example/'+token,409,'Conflict',{},None)):
            with self.assertRaises(TelegramAPIError) as raised:api_call(token,'getUpdates')
        self.assertEqual((raised.exception.category,raised.exception.http_status),('consumer_conflict',409))
        self.assertNotIn(token,(self.path/'monitor-events.jsonl').read_text())
        self.assertEqual(self.events()[-1]['http_status'],409)
    def test_observation_ledger_and_run_id_are_recorded(self):
        telemetry.configure(self.path,'scan')
        conn=connect(self.path/'db.sqlite3');url='https://www.facebook.com/groups/11/posts/1'
        try:
            capture(conn,'להשכרה בלב העיר 2 חדרים ₪7000',url,source='facebook_group_scan')
            counts=ScanCounts(saved=1,eligible_urls={url},new_urls={url})
            record_scan_run(conn,'https://www.facebook.com/groups/11','2026-10-23T10:00:00+00:00',counts)
            row=conn.execute('SELECT * FROM scan_runs').fetchone()
            self.assertEqual((row['metrics_version'],row['run_id']),(1,telemetry.run_id()))
            self.assertEqual(conn.execute('SELECT is_new FROM scan_post_observations').fetchone()[0],1)
        finally:conn.close()
    def test_listener_backoff_recovers_and_records_heartbeat(self):
        from apartment_monitor.telegram_favorites import listen
        telemetry.configure(self.path,'telegram-listen');conn=connect(self.path/'db.sqlite3')
        try:
            with patch.dict(os.environ,{'TELEGRAM_BOT_TOKEN':'test','TELEGRAM_CHAT_ID':'1'}), \
                 patch('apartment_monitor.telegram_favorites.api_call',side_effect=[{'ok':True},TelegramAPIError('getUpdates',409),TelegramAPIError('getUpdates',409),{'result':[]},KeyboardInterrupt]), \
                 patch('apartment_monitor.telegram_favorites.time.sleep') as sleep:
                listen(conn)
            self.assertEqual([c.args[0] for c in sleep.call_args_list],[5,10])
            lines=[json.loads(line) for line in (self.path/'telegram-events.jsonl').read_text().splitlines()]
            self.assertIn('telegram_listener_recovered',[r['event'] for r in lines]);self.assertIn('telegram_heartbeat',[r['event'] for r in lines])
        finally:conn.close()

    def test_rate_limit_retains_server_retry_hint(self):
        from io import BytesIO
        telemetry.configure(self.path,'scan')
        exc=HTTPError('https://example',429,'Rate limited',{},BytesIO(b'{"parameters":{"retry_after":42}}'))
        with patch('apartment_monitor.telegram.urlopen',side_effect=exc):
            with self.assertRaises(TelegramAPIError) as raised:api_call('test','getUpdates')
        self.assertEqual((raised.exception.category,raised.exception.retry_after),('rate_limit',42))
        self.assertEqual(self.events()[-1]['retry_after'],42)

    def test_legacy_rotation_preserves_launchd_open_file_descriptor(self):
        path=self.path/'favorites-bot.log';path.write_text('x'*1_000_001)
        inode=path.stat().st_ino
        telemetry.configure(self.path,'scan')
        self.assertEqual(path.stat().st_ino,inode)
        self.assertEqual(path.stat().st_size,0)
        self.assertEqual((self.path/'favorites-bot.log.1').stat().st_size,1_000_001)
        with path.open('a') as launchd_stream:launchd_stream.write('new output\n')
        self.assertEqual(path.read_text(),'new output\n')
