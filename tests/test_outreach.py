import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock,patch
from apartment_monitor import outreach,outreach_mcp


class OutreachTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.env=patch.dict(os.environ,{'OUTREACH_DATA_DIR':self.tmp.name,'OUTREACH_TEST_PHONE':'+972502345678',
                                      'OUTREACH_LIVE_ENABLED':'0','TELEGRAM_CHAT_ID':'123'})
        self.env.start();self.conn=outreach.connect();self.cid=outreach.create_test(self.conn)
        self.did=outreach.propose(self.conn,self.cid,'היי, דירת הבדיקה עדיין פנויה?')
    def tearDown(self):
        self.conn.close();self.env.stop();self.tmp.cleanup()
    def test_owner_approval_required_and_model_has_no_approval_tool(self):
        sent=Mock()
        with self.assertRaises(ValueError):outreach.send(self.conn,self.did,sent)
        sent.assert_not_called()
        with self.assertRaises(ValueError):outreach.approve(self.conn,self.did,'999')
        with self.assertRaises(ValueError):outreach_mcp.call('approve',{'conversation_id':self.cid})
    def test_exact_message_delivered_once_to_test_phone(self):
        outreach.approve(self.conn,self.did,'123');sent=Mock(return_value='receipt')
        self.assertEqual(outreach.send(self.conn,self.did,sent),'sent')
        self.assertEqual(outreach.send(self.conn,self.did,sent),'already sent')
        sent.assert_called_once_with('+972502345678','[בדיקה בלבד]\nהיי, דירת הבדיקה עדיין פנויה?')
    def test_edit_invalidates_old_approval(self):
        outreach.approve(self.conn,self.did,'123')
        outreach.propose(self.conn,self.cid,'שאלה חדשה')
        with self.assertRaises(ValueError):outreach.send(self.conn,self.did,Mock())
    def test_duplicate_proposal_is_idempotent(self):
        self.assertEqual(outreach.propose(self.conn,self.cid,'היי, דירת הבדיקה עדיין פנויה?'),self.did)
    def test_changed_allowlist_blocks_delivery(self):
        outreach.approve(self.conn,self.did,'123')
        with patch.dict(os.environ,{'OUTREACH_TEST_PHONE':'+972542345678'}):
            with self.assertRaises(ValueError):outreach.send(self.conn,self.did,Mock())
    def test_message_tampering_blocks_delivery(self):
        outreach.approve(self.conn,self.did,'123')
        with self.conn:self.conn.execute("UPDATE drafts SET message='edited' WHERE id=?",(self.did,))
        with self.assertRaises(ValueError):outreach.send(self.conn,self.did,Mock())
    def test_revoked_and_expired_approvals_block_delivery(self):
        outreach.approve(self.conn,self.did,'123')
        with self.conn:self.conn.execute("UPDATE drafts SET expires_at='2000-01-01' WHERE id=?",(self.did,))
        with self.assertRaises(ValueError):outreach.send(self.conn,self.did,Mock())
        outreach.revoke(self.conn,self.cid)
        with self.assertRaises(ValueError):outreach.propose(self.conn,self.cid,'test')
    def test_uncertain_delivery_is_not_automatically_retried(self):
        outreach.approve(self.conn,self.did,'123');sent=Mock(side_effect=TimeoutError)
        with self.assertRaises(RuntimeError):outreach.send(self.conn,self.did,sent)
        with self.assertRaises(ValueError):outreach.send(self.conn,self.did,sent)
        self.assertEqual(sent.call_count,1)
        self.assertEqual(outreach.get_draft(self.conn,self.did)['state'],'unknown')
    def test_live_transport_is_disabled_and_direct_other_destination_blocked(self):
        outreach.approve(self.conn,self.did,'123')
        with self.assertRaises(ValueError):outreach.send(self.conn,self.did)
        with patch.dict(os.environ,{'OUTREACH_LIVE_ENABLED':'1'}):
            with self.assertRaises(ValueError):outreach.hermes_send('+972542345678','test')
    def test_mcp_does_not_accept_a_destination_or_reveal_phone(self):
        result=outreach_mcp.call('get_test_conversation',{'conversation_id':self.cid})
        self.assertNotIn('+972502345678',json.dumps(result))
        with self.assertRaises(ValueError):outreach_mcp.call('propose_message',{'conversation_id':self.cid,'message':'x','recipient':'+972542345678'})
    def test_reject_stops_send(self):
        outreach.reject(self.conn,self.did)
        with self.assertRaises(ValueError):outreach.approve(self.conn,self.did,'123')
    def test_second_sender_cannot_claim_while_first_delivers(self):
        outreach.approve(self.conn,self.did,'123')
        other=outreach.connect()
        try:
            def transport(*args):
                with self.assertRaises(ValueError):outreach.send(other,self.did,Mock())
                return 'ok'
            outreach.send(self.conn,self.did,transport)
        finally:other.close()

    def test_transport_requires_matching_bridge_session_and_submission_id(self):
        from apartment_monitor import outreach_hermes
        with patch.dict(os.environ,{'OUTREACH_LIVE_ENABLED':'1'}):
            with patch.object(outreach_hermes,'request',return_value={'session':'/wrong','status':'connected'}):
                with self.assertRaises(ValueError):outreach_hermes.deliver('+972502345678','test')
            with patch.object(outreach_hermes,'health',return_value={'status':'connected'}):
                with patch.object(outreach_hermes,'request',return_value={'success':True}):
                    with self.assertRaises(RuntimeError):outreach_hermes.deliver('+972502345678','test')
                with patch.object(outreach_hermes,'request',return_value={'success':True,'messageId':'abc'}) as request:
                    self.assertEqual(outreach_hermes.deliver('+972502345678','test'),'abc')
                    request.assert_called_once_with('/send',{'chatId':'972502345678@s.whatsapp.net','message':'test'})

    def test_telegram_identity_gate_blocks_non_owner_before_outreach(self):
        from apartment_monitor.telegram_favorites import handle
        update={'callback_query':{'id':'callback','data':'outyes_'+self.did,
                 'from':{'id':999},'message':{'chat':{'id':123,'type':'private'}}}}
        with patch.object(outreach,'owner_callback') as approval:
            self.assertIsNone(handle(None,update));approval.assert_not_called()
        update['callback_query']['from']['id']=123
        with patch.object(outreach,'owner_callback') as approval:
            result=handle(None,update)
            approval.assert_not_called()
            self.assertNotIn('outreach_send',result)
            self.assertIn('כבויה',result['text'])


    def test_copy_mode_cannot_be_approved_and_enforces_clipboard_limit(self):
        context=json.dumps({'mode':'copy','listing_id':1})
        with self.conn:
            self.conn.execute('INSERT INTO conversations(id,recipient,context,created_at) VALUES(?,?,?,?)',('copy','',''+context,outreach.now()))
        did=outreach.propose(self.conn,'copy','שלום, הדירה עדיין פנויה?')
        self.assertFalse(outreach.get_draft(self.conn,did)['message'].startswith('[בדיקה'))
        with self.assertRaises(ValueError):outreach.approve(self.conn,did,'123')
        with self.assertRaises(ValueError):outreach.propose(self.conn,'copy','א'*257)
        from apartment_monitor.inquiries import copy_keyboard
        self.assertEqual(copy_keyboard('שלום')['inline_keyboard'][0][0]['copy_text']['text'],'שלום')
        with self.assertRaises(ValueError):copy_keyboard('א'*257)

    def test_copy_delivery_reuses_cached_draft_without_model_or_whatsapp(self):
        from apartment_monitor import inquiries
        row={'id':625,'post_url':'https://www.facebook.com/groups/test/posts/625/'}
        with patch.object(inquiries,'create_context',return_value=(self.cid,row)), \
             patch.object(inquiries.subprocess,'run') as model, \
             patch.object(inquiries,'send_message') as telegram, \
             patch.object(outreach,'hermes_send') as whatsapp:
            message=inquiries.deliver_inquiry(None,625)
            model.assert_not_called();whatsapp.assert_not_called()
            self.assertEqual(telegram.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]['copy_text']['text'],message)

    def test_draft_button_and_command_are_owner_only(self):
        from apartment_monitor.telegram_favorites import handle
        from apartment_monitor.favorites import keyboard
        button=next(b for row in keyboard(625)['inline_keyboard'] for b in row if b.get('callback_data','').startswith('inq_'))
        self.assertEqual(button['callback_data'],'inq_625')
        update={'message':{'text':'/draft 625','from':{'id':123},'chat':{'id':123,'type':'private'}}}
        self.assertEqual(handle(None,update)['inquiry_listing'],625)
        update['message']['from']['id']=999
        self.assertIsNone(handle(None,update))
