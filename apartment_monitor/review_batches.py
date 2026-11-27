"""Conservative request estimates and configurable batch caps; no model tokenizer required."""
from __future__ import annotations

import json
import math
import os

DEFAULT_LIMITS = {'screen': 30, 'detail': 15, 'rescore': 30}
OUTPUT_ALLOWANCE = {'screen': 150, 'detail': 750, 'rescore': 450}


def positive_setting(name, default, maximum=500000):
    try:
        value = int(os.environ.get(name, str(default)))
    except ValueError as exc:
        raise ValueError(f'{name} must be an integer') from exc
    if not 1 <= value <= maximum:
        raise ValueError(f'{name} must be between 1 and {maximum}')
    return value


def batch_limits():
    return {stage: positive_setting(f'APARTMENT_REVIEW_{stage.upper()}_BATCH_SIZE', default, 100)
            for stage, default in DEFAULT_LIMITS.items()}


def token_budget():
    return positive_setting('APARTMENT_REVIEW_TOKEN_BUDGET', 32000)


def estimate_tokens(text):
    # A deliberately conservative sizing heuristic for mixed Hebrew/English.
    # This is neither a model-specific token count nor billable usage.
    return math.ceil(len(text.encode('utf-8')) / 2)


def post_payload(row, facts=None):
    item = {'id': row['id'], 'text': row['raw_text']}
    if facts is not None:
        item['extracted_facts'] = facts
    return item


def pack_batch(rows, *, stage, limit, rubric, schema, facts=None, budget=None):
    if not rows or limit < 1:
        raise ValueError('A batch needs posts and a positive size limit')
    budget = token_budget() if budget is None else budget
    estimate = estimate_tokens(rubric + schema) + 100
    batch = []
    for row in rows:
        payload = post_payload(row, facts[row['id']] if facts is not None else None)
        cost = estimate_tokens(json.dumps(payload, ensure_ascii=False)) + OUTPUT_ALLOWANCE[stage]
        if batch and (len(batch) >= limit or estimate + cost > budget):
            break
        # An oversized post is sent alone, intact, rather than silently truncated.
        batch.append(row)
        estimate += cost
    return batch, estimate


def usage_from_events(stdout):
    totals = {}
    for line in (stdout or '').splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(event, dict) or event.get('type') != 'turn.completed':
            continue
        usage = event.get('usage')
        if not isinstance(usage, dict):
            continue
        for key in ('input_tokens', 'cached_input_tokens', 'output_tokens'):
            value = usage.get(key)
            if type(value) is int and value >= 0:
                totals[key] = totals.get(key, 0) + value
    return totals
