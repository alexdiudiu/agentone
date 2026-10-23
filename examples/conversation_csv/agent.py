"""Deterministic BYO protocol reference. Owns its logic; does not call a model."""
import csv
import decimal
import json
import pathlib
import sys

context = json.load(sys.stdin)
assert context['protocol'] == 'agentone-conversation-v2'
question = context['input']['text']
rows = list(csv.DictReader(pathlib.Path('data.csv').open(encoding='utf-8')))
amounts = [decimal.Decimal(row['amount']) for row in rows]
assert amounts and all(value.is_finite() for value in amounts)
total = sum(amounts, decimal.Decimal(0))
previous = context['checkpoint']
previous_total = decimal.Decimal(previous['last_total']) if previous else None
first_request = context['history'][0]['content']['text'] if context['history'] else question
answer = '本次金额合计：' + str(total) + '。'
if previous_total is not None:
    answer += '上轮合计：' + str(previous_total) + '；变化：' + str(total - previous_total) + '。'
answer += '本会话首次请求：' + first_request
report = '# CSV 报告\n\n' + answer + '\n\n当前请求：' + question + '\n'
pathlib.Path('report.md').write_text(report, encoding='utf-8')
print(json.dumps({'protocol': 'agentone-conversation-v2', 'assistant_message': answer,
                  'result': {'total': str(total), 'rows': len(rows), 'mode': 'deterministic_protocol_reference'},
                  'workspace_commit': {'files': ['report.md']},
                  'checkpoint': {'last_total': str(total)}}, ensure_ascii=False, allow_nan=False))
