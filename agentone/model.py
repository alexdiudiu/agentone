"""Model client used only by the platform API/worker.

The provider credential stays server-side.  Guests call the platform proxy
with a short-lived workload token, never the provider key.

Two connection shapes are supported:
* the platform default (Anthropic-compatible env configuration);
* a tenant model connection resolved by the model gateway.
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


def _connection(connection=None):
    if connection:
        base = str(connection.get('base_url') or '').rstrip('/')
        name = str(connection.get('model') or '')
        key = str(connection.get('api_key') or '')
        provider = str(connection.get('provider') or 'anthropic')
        if not base or not name or not key:
            raise ModelError('model connection is incomplete')
        return base, name, key, provider
    base, name, key = _config()
    return base, name, key, 'anthropic'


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


def _parse_anthropic(data, name):
    content = data.get('content')
    if not isinstance(content, list):
        raise ModelError('model response invalid')
    blocks = []
    for block in content:
        if not isinstance(block, dict):
            raise ModelError('model response invalid')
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
    return {
        'content': blocks,
        'stop_reason': data.get('stop_reason') or '',
        'usage': {'input_tokens': int(usage.get('input_tokens') or 0),
                  'output_tokens': int(usage.get('output_tokens') or 0)},
        'model': name,
    }


def _parse_openai(data, name):
    choices = data.get('choices') or []
    if not choices or not isinstance(choices[0], dict):
        raise ModelError('model response invalid')
    message = choices[0].get('message') or {}
    blocks = []
    text = message.get('content')
    if isinstance(text, str) and text:
        blocks.append({'type': 'text', 'text': text[:32000]})
    for call in message.get('tool_calls') or []:
        function = (call or {}).get('function') or {}
        try:
            arguments = json.loads(function.get('arguments') or '{}')
        except ValueError:
            raise ModelError('model tool arguments invalid') from None
        if not isinstance(arguments, dict):
            raise ModelError('model tool arguments invalid')
        blocks.append({'type': 'tool_use', 'id': str(call.get('id') or ''),
                       'name': str(function.get('name') or ''),
                       'input': arguments})
    if not blocks:
        blocks.append({'type': 'text', 'text': ''})
    usage = data.get('usage') or {}
    return {
        'content': blocks,
        'stop_reason': choices[0].get('finish_reason') or '',
        'usage': {'input_tokens': int(usage.get('prompt_tokens') or 0),
                  'output_tokens': int(usage.get('completion_tokens') or 0)},
        'model': name,
    }


def invoke(messages, system='', tools=None, max_tokens=2048, timeout=60,
           connection=None):
    base, name, key, provider = _connection(connection)
    if provider == 'openai':
        body = {'model': name, 'max_tokens': int(max_tokens),
                'messages': ([{'role': 'system', 'content': system}]
                             if system else []) + list(messages)}
        if tools:
            body['tools'] = [
                {'type': 'function',
                 'function': {'name': tool['name'],
                              'description': tool.get('description') or '',
                              'parameters': tool.get('input_schema') or {}}}
                for tool in tools]
        raw = _bounded(body, 160000)
        req = urllib.request.Request(
            base + '/v1/chat/completions', data=raw, method='POST',
            headers={'Content-Type': 'application/json',
                     'Authorization': 'Bearer ' + key})
        parser = _parse_openai
    else:
        body = {'model': name, 'max_tokens': int(max_tokens),
                'messages': messages}
        if system:
            body['system'] = system
        if tools:
            body['tools'] = tools
        raw = _bounded(body, 160000)
        req = urllib.request.Request(
            base + '/v1/messages', data=raw, method='POST',
            headers={'Content-Type': 'application/json', 'x-api-key': key,
                     'anthropic-version': '2023-06-01'})
        parser = _parse_anthropic
    try:
        with _opener().open(req, timeout=timeout) as response:
            data = json.loads(response.read(400000))
    except urllib.error.HTTPError as exc:
        raise ModelError('model HTTP %s' % exc.code) from None
    except (urllib.error.URLError, TimeoutError):
        raise ModelError('model network error') from None
    except (ValueError, UnicodeError):
        raise ModelError('model response invalid') from None
    result = parser(data, name)
    _bounded(result, 80000)
    return result
