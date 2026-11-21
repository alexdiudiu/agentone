"""Anthropic-compatible Messages client used only by the platform API/worker.

The model credential stays server-side.  Guests call the platform proxy with a
short-lived workload token, never the provider key.
"""
import json
import os
import urllib.error
import urllib.request
import urllib.parse


class ModelError(RuntimeError):
    pass


def _config():
    base = (os.environ.get('AGENTONE_MODEL_BASE_URL') or '').rstrip('/')
    name = os.environ.get('AGENTONE_MODEL_NAME') or ''
    key = os.environ.get('AGENTONE_MODEL_KEY') or ''
    if not base or not name or not key:
        raise ModelError('model connection is not configured')
    return base, name, key


def _bounded(value, limit):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    if len(raw) > limit:
        raise ModelError('model request exceeds limit')
    return raw


def _opener():
    proxy = os.environ.get('AGENTONE_MODEL_PROXY') or ''
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler(
            {'http': proxy, 'https': proxy}))
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def invoke(messages, system='', tools=None, max_tokens=2048, timeout=60):
    base, name, key = _config()
    body = {'model': name, 'max_tokens': int(max_tokens), 'messages': messages}
    if system:
        body['system'] = system
    if tools:
        body['tools'] = tools
    raw = _bounded(body, 160000)
    req = urllib.request.Request(
        base + '/v1/messages', data=raw, method='POST',
        headers={'Content-Type': 'application/json', 'x-api-key': key,
                 'anthropic-version': '2023-06-01'})
    try:
        with _opener().open(req, timeout=timeout) as response:
            data = json.loads(response.read(400000))
    except urllib.error.HTTPError as exc:
        raise ModelError('model HTTP %s' % exc.code) from None
    except (urllib.error.URLError, TimeoutError):
        raise ModelError('model network error') from None
    except (ValueError, UnicodeError):
        raise ModelError('model response invalid') from None
    content = data.get('content')
    if not isinstance(content, list):
        raise ModelError('model response invalid')
    blocks = []
    for block in content:
        if not isinstance(block, dict):
            raise ModelError('model response invalid')
        # Anthropic-compatible providers may return thinking blocks before
        # the answer.  The platform loop only consumes text/tool_use; keeping
        # thinking out of the guest payload also avoids replaying signatures.
        if block.get('type') in ('thinking', 'redacted_thinking'):
            continue
        if block.get('type') not in ('text', 'tool_use'):
            raise ModelError('model response invalid')
        if block['type'] == 'tool_use':
            if not isinstance(block.get('id'), str) or not isinstance(block.get('name'), str) \
                    or not isinstance(block.get('input'), dict):
                raise ModelError('model tool response invalid')
            blocks.append({'type': 'tool_use', 'id': block['id'],
                           'name': block['name'], 'input': block['input']})
        else:
            if not isinstance(block.get('text'), str):
                raise ModelError('model text response invalid')
            blocks.append({'type': 'text', 'text': block['text'][:32000]})
    usage = data.get('usage') or {}
    result = {
        'content': blocks,
        'stop_reason': data.get('stop_reason') or '',
        'usage': {'input_tokens': int(usage.get('input_tokens') or 0),
                  'output_tokens': int(usage.get('output_tokens') or 0)},
        'model': name,
    }
    _bounded(result, 80000)
    return result
