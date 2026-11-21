"""Batch A BYO reference: owns the loop, uses platform model proxy and real CSV data."""
import csv
import json
import pathlib
from decimal import Decimal


def execute(context, call):
    root = pathlib.Path(context.get('workspace', {}).get('path') or '/tmp/agentone-workspace')
    path = root / 'data.csv'
    if not path.exists():
        candidates = sorted(root.glob('*.csv'))
        if not candidates:
            raise ValueError('data.csv not found in workspace')
        path = candidates[0]
    rows = list(csv.DictReader(path.read_text(encoding='utf-8-sig').splitlines()))
    if not rows:
        raise ValueError('CSV has no data rows')
    numeric = {}
    for column in rows[0].keys():
        values = []
        for row in rows:
            cell = (row.get(column) or '').strip()
            if not cell:
                continue
            try:
                value = Decimal(cell)
            except Exception:
                values = []
                break
            if not value.is_finite():
                values = []
                break
            values.append(value)
        if values:
            numeric[column] = {'count': len(values),
                               'sum': str(sum(values, Decimal(0))),
                               'min': str(min(values)), 'max': str(max(values))}
    if not numeric:
        raise ValueError('CSV has no numeric columns')
    facts = {'file': path.name, 'rows': len(rows), 'numeric': numeric}
    question = str(context.get('input') or '请分析 CSV 数值列并生成简短中文报告。')
    reply = call('model.call',
                 messages=[{'role': 'user', 'content': json.dumps(
                     {'question': question, 'facts': facts}, ensure_ascii=False)}],
                 tools=[],
                 system=('You are a CSV analyst. Given verified numeric facts, write a concise '
                         'Chinese analysis under 200 characters. Do not invent numbers.'))
    answer = ''.join(block.get('text', '') for block in reply.get('content') or []
                     if block.get('type') == 'text').strip()
    if not answer:
        raise RuntimeError('model returned no report')
    report = '# CSV 分析报告\n\n' + answer + '\n\n' + json.dumps(facts, ensure_ascii=False, indent=2) + '\n'
    (root / 'report.md').write_text(report, encoding='utf-8')
    return {'assistant_message': answer,
            'result': {'stats': facts, 'mode': 'byo'},
            'workspace_commit': {'files': ['report.md']},
            'checkpoint': {}}
