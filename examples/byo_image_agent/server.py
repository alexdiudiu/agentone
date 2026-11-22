#!/usr/bin/env python3
"""Minimal BYO image Agent contract for AgentOne WP3.

Listen :8080
  GET  /healthz        -> 200 {"status":"ok"}
  POST /v1/turns       -> process one turn, call platform runtime APIs, return
  POST /v1/turns/<id>/cancel -> cooperative cancel flag
  GET  /v1/turns/<id>  -> last state

The platform sends only turn_id/session_id/version_id.  This image owns its
loop, fetches bounded context with its short-lived workload token, calls the
platform model proxy, and posts completion/workspace files.  No provider key is
present in the image.
"""
import base64
import csv
import json
import os
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DATA_URL = os.environ['AGENTONE_DATA_URL'].rstrip('/')
TOKEN = os.environ['AGENTONE_DATA_TOKEN']
CANCEL = threading.Event()
STATE = {'turn': None, 'state': 'idle'}


def call(method, path, body=None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        DATA_URL + path, data=data, method=method,
        headers={'Content-Type': 'application/json',
                 'Authorization': 'Bearer ' + TOKEN})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as response:
            raw = response.read(4 * 1024 * 1024)
            return response.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read(20000)
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {'error': raw.decode(errors='replace')}


def summarize(text):
    rows = list(csv.DictReader(text.splitlines()))
    if not rows:
        raise ValueError('empty csv')
    numeric = {}
    for column in rows[0].keys():
        vals = []
        ok = True
        for row in rows:
            cell = (row.get(column) or '').strip()
            if not cell:
                continue
            try:
                value = Decimal(cell)
            except Exception:
                ok = False
                break
            if not value.is_finite():
                ok = False
                break
            vals.append(value)
        if ok and vals:
            numeric[column] = {'count': len(vals), 'sum': str(sum(vals, Decimal(0))),
                               'min': str(min(vals)), 'max': str(max(vals))}
    return {'rows': len(rows), 'numeric': numeric}


def process(turn_id):
    if CANCEL.is_set():
        return {'ok': False, 'state': 'cancelled'}
    status, context = call('GET', '/api/runtime/context')
    if status != 200:
        return {'ok': False, 'state': 'failed', 'error': context.get('error')}
    STATE.update(turn=turn_id, state='running')
    if CANCEL.is_set():
        STATE['state'] = 'cancelled'
        return {'ok': False, 'state': 'cancelled'}
    files = {}
    for item in context.get('files') or []:
        files[item['name']] = base64.b64decode(item.get('content_b64') or '')
    csv_name = next((name for name in files if name.lower().endswith('.csv')), None)
    if not csv_name:
        raise ValueError('data.csv missing')
    stats = summarize(files[csv_name].decode('utf-8-sig'))
    system = (context.get('system_prompt') or
              'Analyze the CSV facts and answer in concise Chinese.') + \
        '\nReturn a concise report; do not invent numbers.'
    messages = [{'role': 'user', 'content': json.dumps(
        {'input': context.get('input'), 'facts': stats}, ensure_ascii=False)}]
    status, reply = call('POST', '/api/runtime/model', {
        'messages': messages, 'tools': [], 'system': system})
    if status != 200:
        raise RuntimeError(reply.get('error') or 'model call failed')
    if CANCEL.is_set():
        # The platform cancelled while the model was running: never publish a
        # completion for a turn the product already marked CANCELLED.
        STATE['state'] = 'cancelled'
        return {'ok': False, 'state': 'cancelled'}
    answer = ''.join(block.get('text', '') for block in reply.get('content') or []
                     if block.get('type') == 'text').strip()
    if not answer:
        raise RuntimeError('model returned no text')
    report = ('# BYO image report\n\n' + answer + '\n\n' +
              json.dumps(stats, ensure_ascii=False, indent=2) + '\n').encode()
    status, body = call('POST', '/api/runtime/complete', {
        'state': 'SUCCEEDED', 'assistant_message': answer,
        'result': {'stats': stats, 'byo_image': True},
        'checkpoint': {},
        'files': {'report.md': base64.b64encode(report).decode()}})
    if status != 200:
        raise RuntimeError(body.get('error') or 'completion failed')
    STATE['state'] = 'succeeded'
    return {'ok': True, 'state': 'succeeded'}


class Handler(BaseHTTPRequestHandler):
    server_version = 'agentone-byo-image/1'

    def _json(self, code, value):
        raw = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == '/healthz':
            return self._json(200, {'status': 'ok'})
        if self.path.startswith('/v1/turns/'):
            return self._json(200, STATE)
        return self._json(404, {'error': 'not found'})

    def do_POST(self):
        if self.path.startswith('/v1/turns/') and self.path.endswith('/cancel'):
            CANCEL.set()
            return self._json(200, {'cancelled': True})
        if self.path != '/v1/turns':
            return self._json(404, {'error': 'not found'})
        length = int(self.headers.get('Content-Length') or 0)
        body = json.loads(self.rfile.read(length) or b'{}')
        turn_id = str(body.get('turn_id') or '')
        if not turn_id:
            return self._json(400, {'error': 'turn_id required'})
        try:
            return self._json(200, process(turn_id))
        except Exception as exc:
            STATE['state'] = 'failed'
            try:
                call('POST', '/api/runtime/complete', {
                    'state': 'FAILED',
                    'error': (type(exc).__name__ + ': ' + str(exc))[:500]})
            except Exception:
                pass
            return self._json(500, {'ok': False, 'error': str(exc)[:300]})


def main():
    server = ThreadingHTTPServer(('0.0.0.0', 8080), Handler)
    print('BYO image agent listening on :8080', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
