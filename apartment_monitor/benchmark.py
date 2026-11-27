"""Compare fixed batch sizes on a common sample without modifying production state."""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time

from .properties import review_key
from .review import (_get_facts, _invalid_review_field, _invalid_screen, _model_settings,
                     _prompt_version, _review_batch, _schema_for, _stage_instructions, criteria_hash)
from .review_batches import pack_batch, token_budget
from .review_queue import timestamp

VERDICTS = {'match', 'stretch', 'possible', 'reject'}


def _sample(conn, limit, stage, labels):
    rows = conn.execute('''SELECT l.*,r.verdict AS reference_verdict,p.property_id,
        r.criteria_hash AS reference_criteria_hash FROM listings l LEFT JOIN ai_reviews r
        ON r.listing_id=l.id AND r.text_hash=l.text_hash
        LEFT JOIN property_posts p ON p.listing_id=l.id AND p.text_hash=l.text_hash
        WHERE l.source='facebook_group_scan'
        ORDER BY COALESCE(p.content_updated_at,l.created_at) DESC,l.id DESC''').fetchall()
    if labels is not None:
        missing = set(labels) - {str(row['id']) for row in rows}
        if missing:
            raise ValueError('Labeled listing IDs not found: ' + ', '.join(sorted(missing)))
        rows = [row for row in rows if str(row['id']) in labels]
    buckets = {key: deque() for key in ('match', 'stretch', 'possible', 'reject', 'unreviewed')}
    seen = set()
    for row in rows:
        key = ('property', row['property_id']) if row['property_id'] and labels is None else (
            'text', review_key(row['raw_text']))
        if key in seen or (stage == 'rescore' and _get_facts(conn, row) is None):
            continue
        seen.add(key)
        reference = labels[str(row['id'])] if labels is not None else (
            row['reference_verdict'] if row['reference_criteria_hash'] == criteria_hash() else None)
        buckets[reference or 'unreviewed'].append(row)
    selected = []
    while len(selected) < limit and any(buckets.values()):
        for bucket in buckets.values():
            if bucket and len(selected) < limit:
                selected.append(bucket.popleft())
    return selected


def run_benchmark(database: Path, *, stage, sizes, limit, output: Path, dry_run=False,
                  labels_path=None, codex_path=None, runner=subprocess.run):
    if stage not in {'screen', 'detail', 'rescore'} or not sizes or any(
            type(size) is not int or not 1 <= size <= 100 for size in sizes) or not 1 <= limit <= 200:
        raise ValueError('Benchmark requires stage screen/detail/rescore, sizes 1–100, and limit 1–200')
    if output.suffix.lower() != '.json' or output.resolve() == database.resolve():
        raise ValueError('Benchmark output must be a JSON file separate from the database')
    if not database.is_file():
        raise ValueError('No saved database found; scan and review posts first')
    if labels_path and Path(labels_path).resolve() == output.resolve():
        raise ValueError('Keep the manual labels file separate from the benchmark output')
    labels = None
    if labels_path:
        labels = json.loads(Path(labels_path).read_text())
        if not isinstance(labels, dict) or not labels or any(
                not str(key).isdigit() or not isinstance(value, str) or value not in VERDICTS
                for key, value in labels.items()):
            raise ValueError('Labels must be an object mapping saved listing IDs to verdict strings')
    # No schema migration, queue writes, review writes, reports, or notifications.
    conn = sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = _sample(conn, limit, stage, labels)
        facts = {row['id']: _get_facts(conn, row) for row in rows} if stage == 'rescore' else None
    finally:
        conn.close()
    if not rows:
        raise ValueError('No eligible saved posts for this benchmark stage')
    rubric = _stage_instructions(stage)
    schema = _schema_for(stage).read_text()
    executable = codex_path or shutil.which('codex')
    if not dry_run and not executable:
        raise RuntimeError('Codex CLI is not installed or not on PATH')
    budget = token_budget()
    references = {row['id']: labels[str(row['id'])] if labels is not None else (
        row['reference_verdict'] if row['reference_criteria_hash'] == criteria_hash() else None) for row in rows}
    report = dict(created_at=timestamp(), stage=stage, model=_model_settings()[0] or 'default',
                  effort=_model_settings()[1] or 'default', prompt_hash=_prompt_version(stage),
                  dry_run=dry_run, token_budget_estimate=budget,
                  reference_kind='manual_labels' if labels is not None else 'cached_decisions_not_ground_truth',
                  sample=[dict(id=row['id'], text=row['raw_text'], post_url=row['post_url'],
                               reference_verdict=references[row['id']]) for row in rows], experiments=[])

    def save():
        output.parent.mkdir(parents=True, exist_ok=True)
        # Atomic replacement preserves completed calls if a later call is interrupted.
        temporary = output.with_name(output.name + '.tmp')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2)
        temporary.replace(output)

    save()
    for size in dict.fromkeys(sizes):
        experiment = dict(requested_size=size, calls=[], valid=0, invalid=0,
                          reference_compared=0, reference_agreed=0, elapsed_seconds=0.0)
        report['experiments'].append(experiment)
        remaining = list(rows)
        while remaining:
            batch, estimate = pack_batch(remaining, stage=stage, limit=size, rubric=rubric,
                                          schema=schema, facts=facts, budget=budget)
            remaining = remaining[len(batch):]
            call = dict(ids=[row['id'] for row in batch], actual_size=len(batch),
                        estimated_tokens=estimate, status='planned' if dry_run else 'running',
                        valid=0, invalid=0)
            experiment['calls'].append(call)
            save()
            if dry_run:
                continue
            print(f'Benchmark {stage}: requested {size}, calling {len(batch)} posts...', flush=True)
            metrics = {}
            started = time.monotonic()
            try:
                decisions = _review_batch(batch, codex_path=executable, runner=runner, stage=stage,
                                          facts=facts, metrics=metrics)
                candidates = {}
                for item in decisions:
                    if isinstance(item, dict) and type(item.get('id')) is int:
                        candidates.setdefault(item['id'], []).append(item)
                results = []
                for row in batch:
                    items = candidates.get(row['id'], [])
                    error = 'missing or duplicate ID' if len(items) != 1 else None
                    item = items[0] if len(items) == 1 else None
                    if item is not None:
                        if stage == 'rescore':
                            item = facts[row['id']] | {key: value for key, value in item.items()
                                if key in {'id', 'verdict', 'reason', 'deal_quality', 'fit_summary'}}
                        error = _invalid_screen(item) if stage == 'screen' else _invalid_review_field(item)
                    if error:
                        call['invalid'] += 1
                    else:
                        call['valid'] += 1
                        reference = references[row['id']]
                        if reference:
                            experiment['reference_compared'] += 1
                            experiment['reference_agreed'] += int(reference == item['verdict'])
                    results.append(dict(id=row['id'], error=error, response=item))
                call.update(status='partial' if call['invalid'] else 'ok', results=results)
            except RuntimeError as exc:
                call.update(status='error', invalid=len(batch), error=str(exc))
            except BaseException:
                call['status'] = 'interrupted'
                raise
            finally:
                call.update(elapsed_seconds=time.monotonic() - started, usage=metrics.get('usage') or None)
                experiment['elapsed_seconds'] += call['elapsed_seconds']
                experiment['valid'] += call['valid']
                experiment['invalid'] += call['invalid']
                save()
            if call['status'] == 'error':
                # Do not multiply a provider/authentication failure by every tested size.
                report['stopped_early'] = True
                save()
                return report
        save()
    return report
