import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apartment_monitor import review
from apartment_monitor.store import capture
import test_review_queue as fixtures
from test_review_queue import FakeCodex


class FactsTests(unittest.TestCase):
    setUp = fixtures.ReviewQueueTests.setUp
    tearDown = fixtures.ReviewQueueTests.tearDown
    add = fixtures.ReviewQueueTests.add
    run_review = fixtures.ReviewQueueTests.run_review

    def changed_preferences(self):
        path = Path(self.temp.name) / 'preferences.md'
        path.write_text(review.PREFERENCES_PATH.read_text() + '\n- Prefer move-in on or after 20 November (test-only change).\n')
        return patch.object(review, 'PREFERENCES_PATH', path)

    def rescorer(self, calls, *, missing=False, before=None):
        def run(command, **kwargs):
            self.assertEqual(Path(command[command.index('--output-schema') + 1]).name,
                             'rescore_output.schema.json')
            posts = json.loads(kwargs['input'].split('\n\n', 1)[1])
            calls.append(posts)
            if before:
                before(posts)
            items = [dict(id=p['id'], verdict='possible', reason='Entry date needs checking.',
                          deal_quality='uncertain', fit_summary='Check entry against the new dates.')
                     for p in posts]
            if missing:
                items[0].pop('fit_summary')
            Path(command[command.index('--output-last-message') + 1]).write_text(
                json.dumps({'reviews': items}))
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        return run

    def test_preference_change_uses_short_assessment_and_preserves_facts(self):
        _, url = self.add(1)
        self.run_review({url})
        before = dict(review.current_reviews(self.conn, {url})[0])
        facts_hash = review._facts_version()
        old_hash = review.criteria_hash()
        calls = []
        with self.changed_preferences():
            self.assertNotEqual(review.criteria_hash(), old_hash)
            self.assertEqual(review._facts_version(), facts_hash)
            self.assertEqual(self.run_review({url}, self.rescorer(calls)), (1, []))
            after = review.current_reviews(self.conn, {url})[0]
            self.assertEqual(after['verdict'], 'possible')
            for key in review.FACT_FIELDS:
                self.assertEqual(after['tags_json'] if key == 'tags' else after[key],
                                 before['tags_json'] if key == 'tags' else before[key])
            self.assertEqual(self.run_review({url}, self.rescorer(calls)), (0, []))
        self.assertEqual(len(calls), 1)
        self.assertIn('text', calls[0][0])
        self.assertEqual(calls[0][0]['extracted_facts']['arnona_monthly_ils'], 350)

    def test_screen_reject_has_no_extracted_facts_and_is_rescreened(self):
        _, url = self.add(1, 'REJECT apartment outside Tel Aviv')
        self.run_review({url})
        self.assertEqual(self.conn.execute('SELECT COUNT(*) FROM apartment_facts').fetchone()[0], 0)
        runner = FakeCodex()
        with self.changed_preferences():
            self.assertEqual(self.run_review({url}, runner), (1, []))
        self.assertEqual([stage for stage, _ in runner.calls], ['screen'])

    def test_edited_text_does_not_use_old_facts(self):
        _, url = self.add(1)
        self.run_review({url})
        capture(self.conn, 'Apartment 1 for rent Lev HaIr 2 rooms 6500 NIS', url,
                source='facebook_group_scan', defer_match=True, update_existing=True)
        runner = FakeCodex()
        self.assertEqual(self.run_review({url}, runner), (1, []))
        self.assertEqual([stage for stage, _ in runner.calls], ['screen', 'detail'])

    def test_invalid_reassessment_remains_queued_and_resumes_after_reopen(self):
        _, url = self.add(1)
        self.run_review({url})
        with self.changed_preferences():
            count, errors = self.run_review({url}, self.rescorer([], missing=True))
            self.assertEqual((count, len(errors)), (0, 1))
            self.assertEqual(self.conn.execute('SELECT status,stage FROM review_jobs').fetchone()[:],
                             ('failed', 'detail'))
            self.conn.close()
            from apartment_monitor.store import connect
            self.conn = connect(self.path)
            self.assertEqual(self.run_review(set(), self.rescorer([])), (1, []))

    def test_extraction_instruction_change_requires_new_extraction(self):
        _, url = self.add(1)
        self.run_review({url})
        changed = Path(self.temp.name) / 'review.md'
        changed.write_text(review.PROMPT_PATH.read_text() + '\nClarify extraction of fee periods.\n')
        runner = FakeCodex()
        with patch.object(review, 'PROMPT_PATH', changed):
            self.assertEqual(self.run_review({url}, runner), (1, []))
        self.assertEqual([stage for stage, _ in runner.calls], ['screen', 'detail'])

    def test_legacy_seed_preserves_decisions_and_does_not_reseed_new_version(self):
        _, url = self.add(1)
        self.run_review({url})
        with self.conn:
            self.conn.execute('DELETE FROM apartment_facts')
            self.conn.execute('DELETE FROM facts_metadata')
        review.ensure_review_table(self.conn)
        self.assertEqual(self.conn.execute('SELECT origin FROM apartment_facts').fetchone()[0], 'legacy_review')
        self.assertEqual(self.run_review({url}), (0, []))
        changed = Path(self.temp.name) / 'review.md'
        changed.write_text(review.PROMPT_PATH.read_text() + '\nNew extraction version.\n')
        with patch.object(review, 'PROMPT_PATH', changed):
            review.ensure_review_table(self.conn)
            self.assertIsNone(review._get_facts(self.conn, self.conn.execute('SELECT * FROM listings').fetchone()))

    def test_post_changed_during_reassessment_keeps_new_version_pending(self):
        ident, url = self.add(1)
        self.run_review({url})
        def edit(posts):
            capture(self.conn, 'Apartment 1 for rent Lev HaIr 2 rooms 6500 NIS', url,
                    source='facebook_group_scan', defer_match=True, update_existing=True)
        with self.changed_preferences():
            self.assertEqual(self.run_review({url}, self.rescorer([], before=edit)), (0, []))
            self.assertIsNone(review.current_reviews(self.conn, {url})[0]['verdict'])
        self.assertEqual(self.conn.execute('SELECT status FROM review_jobs WHERE listing_id=?',
                                         (ident,)).fetchone()[0], 'pending')


class RentalDurationPolicyTests(unittest.TestCase):
    def test_all_review_stages_receive_duration_policy(self):
        for stage in ('screen', 'detail', 'rescore'):
            with self.subTest(stage=stage):
                prompt = review._stage_instructions(stage)
                self.assertIn('Long-term residential rentals only', prompt)
                self.assertIn('סאבלט', prompt)
                self.assertIn('temporary fixed window', prompt)
                self.assertIn('not a sublet', prompt)
                self.assertIn('ordinary annual lease', prompt)
                self.assertIn('עדכון: לא רלוונטי', prompt)
                self.assertIn('not relevant for brokers', prompt)
                self.assertIn('only a clearly later update explicitly reopening', prompt)
