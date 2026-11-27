import json
import hashlib
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from apartment_monitor import review
from apartment_monitor.review_batches import (batch_limits, estimate_tokens, pack_batch,
                                               usage_from_events, token_budget)
from apartment_monitor.benchmark import run_benchmark
import test_review_queue as fixtures
from test_review_queue import FakeCodex


class BatchTests(unittest.TestCase):
    setUp = fixtures.ReviewQueueTests.setUp
    tearDown = fixtures.ReviewQueueTests.tearDown
    add = fixtures.ReviewQueueTests.add
    run_review = fixtures.ReviewQueueTests.run_review

    def rows(self, count):
        urls = {self.add(n)[1] for n in range(1, count + 1)}
        return self.conn.execute('SELECT * FROM listings ORDER BY id').fetchall(), urls

    def test_stage_prompts_have_no_screening_presentation_conflict(self):
        screen = review._stage_instructions('screen')
        self.assertNotIn('fit_summary', screen)
        self.assertNotIn('deal_quality', screen)
        self.assertNotIn('monthly_ils', screen)
        self.assertIn('several distinct apartments', screen)
        detail = review._stage_instructions('detail')
        self.assertIn('700 לחודשיים', detail)
        self.assertIn('omitted year', detail)
        self.assertIn('location_detail', detail)
        rescore = review._stage_instructions('rescore')
        self.assertIn('Do not return or change factual fields', rescore)
        self.assertNotIn('## Structured presentation fields', rescore)

    def test_budget_counts_facts_and_output_without_cutting_long_posts(self):
        rows = [dict(id=n, raw_text='דירה ' * 100) for n in range(3)]
        _, single = pack_batch(rows[:1], stage='detail', limit=3, rubric='', schema='', budget=999999)
        batch, estimated = pack_batch(rows, stage='detail', limit=3, rubric='', schema='', budget=single)
        self.assertEqual((len(batch), estimated), (1, single))
        _, bare = pack_batch(rows[:1], stage='rescore', limit=3, rubric='', schema='', budget=999999)
        _, enriched = pack_batch(rows[:1], stage='rescore', limit=3, rubric='', schema='',
                                  facts={0: {'location_detail': 'x' * 1000}}, budget=999999)
        self.assertGreater(enriched, bare)
        intact, _ = pack_batch(rows, stage='detail', limit=3, rubric='', schema='', budget=1)
        self.assertEqual(intact, rows[:1])
        self.assertGreater(estimate_tokens('דירה'), estimate_tokens('flat'))

    def test_configurable_stage_limits_are_validated(self):
        with patch.dict(os.environ, {'APARTMENT_REVIEW_DETAIL_BATCH_SIZE': '20',
                                     'APARTMENT_REVIEW_RESCORE_BATCH_SIZE': '30'}):
            self.assertEqual(batch_limits()['detail'], 20)
            self.assertEqual(batch_limits()['rescore'], 30)
        for value in ('0', '-1', 'abc', '101'):
            with patch.dict(os.environ, {'APARTMENT_REVIEW_DETAIL_BATCH_SIZE': value}):
                with self.assertRaises(ValueError):
                    batch_limits()
        with patch.dict(os.environ, {'APARTMENT_REVIEW_TOKEN_BUDGET': '0'}):
            with self.assertRaises(ValueError):
                token_budget()

    def test_partial_failure_reduces_later_batches_and_retries_only_bad_item(self):
        rows, urls = self.rows(10)
        runner = FakeCodex()
        failed = False
        def partial(command, **kwargs):
            nonlocal failed
            result = runner(command, **kwargs)
            if runner.calls[-1][0] == 'detail' and not failed:
                failed = True
                answer = Path(command[command.index('--output-last-message') + 1])
                payload = json.loads(answer.read_text())
                payload['reviews'][1]['deal_quality'] = 'INVALID'
                answer.write_text(json.dumps(payload))
            return result
        with patch.dict(os.environ, {'APARTMENT_REVIEW_DETAIL_BATCH_SIZE': '4'}):
            self.assertEqual(self.run_review(urls, partial), (10, []))
        detail = [ids for stage, ids in runner.calls if stage == 'detail']
        self.assertEqual([len(ids) for ids in detail], [4, 1, 2, 2, 2])
        self.assertEqual(detail[1], [rows[1]['id']])
        metrics = self.conn.execute("SELECT * FROM review_batch_runs WHERE stage='detail' ORDER BY id").fetchall()
        self.assertEqual((metrics[0]['valid_posts'], metrics[0]['invalid_posts'], metrics[0]['status']), (3, 1, 'partial'))
        self.assertIsNone(metrics[0]['input_tokens'])

    def test_invalid_json_reduces_future_batches_and_keeps_results(self):
        _, urls = self.rows(8)
        runner = FakeCodex()
        failed = False
        def corrupt(command, **kwargs):
            nonlocal failed
            result = runner(command, **kwargs)
            if runner.calls[-1][0] == 'detail' and not failed:
                failed = True
                Path(command[command.index('--output-last-message') + 1]).write_text('{bad')
            return result
        with patch.dict(os.environ, {'APARTMENT_REVIEW_DETAIL_BATCH_SIZE': '4'}):
            self.assertEqual(self.run_review(urls, corrupt), (8, []))
        self.assertEqual([len(ids) for stage, ids in runner.calls if stage == 'detail'], [4, 2, 2, 2, 2])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM review_batch_runs WHERE status='error'").fetchone()[0], 1)

    def test_cli_usage_is_recorded_and_unrelated_events_ignored(self):
        _, urls = self.rows(1)
        runner = FakeCodex()
        def usage_runner(command, **kwargs):
            self.assertIn('--json', command)
            result = runner(command, **kwargs)
            result.stdout = '\n'.join(['not-json', '[]', json.dumps({'type': 'turn.completed', 'usage': {
                'input_tokens': 1200, 'cached_input_tokens': 500, 'output_tokens': 150}})])
            return result
        self.run_review(urls, usage_runner)
        for row in self.conn.execute('SELECT * FROM review_batch_runs'):
            self.assertEqual((row['input_tokens'], row['cached_input_tokens'], row['output_tokens']), (1200, 500, 150))
            self.assertEqual(row['model'], 'gpt-6-luna')
            self.assertEqual(row['prompt_hash'], hashlib.sha256(review._stage_instructions(row['stage']).encode()+review._schema_for(row['stage']).read_bytes()).hexdigest())
        self.assertEqual(usage_from_events('{"type":"turn.completed","usage":{"input_tokens":true}}'), {})

    def test_wrong_enum_types_retry_only_the_affected_post(self):
        _, urls = self.rows(2)
        runner = FakeCodex()
        failed = False
        def malformed(command, **kwargs):
            nonlocal failed
            result = runner(command, **kwargs)
            if runner.calls[-1][0] == 'detail' and not failed:
                failed = True
                output = Path(command[command.index('--output-last-message') + 1])
                payload = json.loads(output.read_text())
                payload['reviews'][0]['broker'] = ['yes']
                output.write_text(json.dumps(payload))
            return result
        self.assertEqual(self.run_review(urls, malformed), (2, []))
        self.assertEqual([len(ids) for stage, ids in runner.calls if stage == 'detail'], [2, 1])

    def test_interrupted_call_is_recorded_and_worker_releases_jobs(self):
        _, urls = self.rows(1)
        runner = FakeCodex()
        def interrupt(stage, posts):
            raise KeyboardInterrupt
        runner.before = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_review(urls, runner)
        self.assertEqual(self.conn.execute('SELECT error FROM review_batch_runs').fetchone()[0], 'Interrupted')
        self.assertEqual(self.conn.execute('SELECT status FROM review_jobs').fetchone()[0], 'pending')

    def test_systemic_failure_stops_without_splitting_and_retains_queue(self):
        _, urls = self.rows(6)
        runner = FakeCodex()
        def fail(stage, posts):
            raise RuntimeError('usage limit reached')
        runner.before = fail
        completed, errors = self.run_review(urls, runner)
        self.assertEqual((completed, len(errors), len(runner.calls)), (0, 1, 1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM review_jobs WHERE status!='completed'").fetchone()[0], 6)
        self.assertEqual(self.conn.execute("SELECT status FROM review_batch_runs").fetchone()[0], 'error')

    def test_rescore_default_fits_more_than_fifteen_and_keeps_facts(self):
        _, urls = self.rows(20)
        self.run_review(urls)
        preferences = Path(self.temp.name) / 'preferences.md'
        preferences.write_text(review.PREFERENCES_PATH.read_text() + '\n- Prefer move-in on or after 20 November (test-only change).\n')
        calls = []
        def scorer(command, **kwargs):
            posts = json.loads(kwargs['input'].split('\n\n', 1)[1])
            self.assertTrue(Path(command[command.index('--output-schema') + 1]).name.startswith('rescore'))
            calls.append(len(posts))
            answer = {'reviews': [dict(id=p['id'], verdict='match', reason='Fits.',
                                       deal_quality='fair', fit_summary='Fits the current preferences.') for p in posts]}
            Path(command[command.index('--output-last-message') + 1]).write_text(json.dumps(answer))
            from types import SimpleNamespace
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        with patch.object(review, 'PREFERENCES_PATH', preferences):
            self.assertEqual(self.run_review(urls, scorer), (20, []))
        self.assertEqual(calls, [20])


class BenchmarkTests(unittest.TestCase):
    setUp = fixtures.ReviewQueueTests.setUp
    tearDown = fixtures.ReviewQueueTests.tearDown
    add = fixtures.ReviewQueueTests.add
    run_review = fixtures.ReviewQueueTests.run_review

    def prepare(self):
        urls = {self.add(n)[1] for n in range(1, 7)}
        self.run_review(urls)
        self.output = Path(self.temp.name) / 'benchmark.json'
        return '\n'.join(self.conn.iterdump())

    def test_same_sample_different_sizes_and_no_production_changes(self):
        before = self.prepare()
        runner = FakeCodex()
        report = run_benchmark(self.path, stage='detail', sizes=[2, 3], limit=6,
                               output=self.output, runner=runner, codex_path='codex')
        self.assertEqual([len(ids) for _, ids in runner.calls], [2, 2, 2, 3, 3])
        self.assertEqual([e['valid'] for e in report['experiments']], [6, 6])
        self.assertEqual(report['reference_kind'], 'cached_decisions_not_ground_truth')
        self.assertEqual(before, '\n'.join(self.conn.iterdump()))
        self.assertEqual(json.loads(self.output.read_text())['experiments'][0]['reference_agreed'], 6)

    def test_dry_run_does_not_call_model_and_saves_sample(self):
        before = self.prepare()
        def forbidden(*args, **kwargs):
            self.fail('Dry run called a model')
        report = run_benchmark(self.path, stage='screen', sizes=[2, 3], limit=6,
                               output=self.output, runner=forbidden, dry_run=True)
        self.assertEqual([c['status'] for c in report['experiments'][0]['calls']], ['planned'] * 3)
        self.assertEqual(len(report['sample']), 6)
        self.assertEqual(before, '\n'.join(self.conn.iterdump()))

    def test_manual_labels_separate_agreement_from_cached_reference(self):
        self.prepare()
        labels = Path(self.temp.name) / 'labels.json'
        labels.write_text(json.dumps({'1': 'possible', '2': 'match'}))
        report = run_benchmark(self.path, stage='detail', sizes=[2], limit=6,
                               output=self.output, runner=FakeCodex(), codex_path='codex', labels_path=labels)
        self.assertEqual(report['reference_kind'], 'manual_labels')
        self.assertEqual((report['experiments'][0]['reference_compared'], report['experiments'][0]['reference_agreed']), (2, 1))

    def test_error_stops_benchmark_without_repeating_failure_for_each_size(self):
        before = self.prepare()
        runner = FakeCodex()
        def fail(stage, posts):
            raise RuntimeError('usage limit reached')
        runner.before = fail
        report = run_benchmark(self.path, stage='detail', sizes=[2, 3], limit=6,
                               output=self.output, runner=runner, codex_path='codex')
        self.assertEqual(len(runner.calls), 1)
        self.assertTrue(report['stopped_early'])
        self.assertEqual(report['experiments'][0]['invalid'], 2)
        self.assertEqual(before, '\n'.join(self.conn.iterdump()))

    def test_interruption_preserves_prior_results_and_marks_call(self):
        self.prepare()
        runner = FakeCodex()
        def interrupt(stage, posts):
            if len(runner.calls) == 2:
                raise KeyboardInterrupt
        runner.before = interrupt
        with self.assertRaises(KeyboardInterrupt):
            run_benchmark(self.path, stage='detail', sizes=[2, 3], limit=6,
                          output=self.output, runner=runner, codex_path='codex')
        calls = json.loads(self.output.read_text())['experiments'][0]['calls']
        self.assertEqual([c['status'] for c in calls], ['ok', 'interrupted'])
        self.assertEqual(calls[0]['valid'], 2)
