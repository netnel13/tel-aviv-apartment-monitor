import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apartment_monitor.inquiries import generate_inquiry


class CodexInquiryTests(unittest.TestCase):
    def test_uses_review_configuration_and_only_returns_validated_text(self):
        def runner(command,**kwargs):
            self.assertIn('gpt-6-luna',command)
            self.assertIn('model_reasoning_effort="medium"',command)
            self.assertIn('--ignore-user-config',command)
            self.assertIn('read-only',command)
            self.assertNotIn('TELEGRAM_BOT_TOKEN',kwargs['env'])
            self.assertEqual(json.loads(kwargs['input'])['mode'],'copy')
            answer=Path(command[command.index('--output-last-message')+1])
            answer.write_text(json.dumps({'message':'היי, הדירה עדיין פנויה?'}))
            return SimpleNamespace(returncode=0)
        with patch.dict(os.environ,{'APARTMENT_REVIEW_MODEL':'gpt-6-luna','APARTMENT_REVIEW_REASONING_EFFORT':'medium','TELEGRAM_BOT_TOKEN':'must-not-reach-model'}):
            self.assertEqual(generate_inquiry({'mode':'copy'},runner=runner,codex_path='/fake/codex'),'היי, הדירה עדיין פנויה?')

    def test_invalid_or_oversize_results_are_not_published(self):
        for payload in ({'message':'א'*257},{'message':''},{'message':17},{'message':'hello','extra':'bad'}):
            def runner(command,**kwargs):
                Path(command[command.index('--output-last-message')+1]).write_text(json.dumps(payload))
                return SimpleNamespace(returncode=0)
            with self.subTest(payload=str(payload)[:30]),self.assertRaises(ValueError):
                generate_inquiry({},runner=runner,codex_path='/fake/codex')

    def test_timeout_and_nonzero_exit_are_clear_and_do_not_leak_output(self):
        def timeout(*args,**kwargs):raise subprocess.TimeoutExpired('codex',120)
        with self.assertRaisesRegex(RuntimeError,'timed out'):
            generate_inquiry({},runner=timeout,codex_path='/fake/codex')
        with self.assertRaisesRegex(RuntimeError,'sign-in'):
            generate_inquiry({},runner=lambda *a,**k:SimpleNamespace(returncode=1,stderr='secret'),codex_path='/fake/codex')
