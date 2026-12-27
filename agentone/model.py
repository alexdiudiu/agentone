"""Model client used only by the platform API/worker.

The provider credential stays server-side.  Guests call the platform proxy
with a short-lived workload token, never the provider key.

Two connection shapes are supported:
* the platform default (Anthropic-compatible env configuration);
* a tenant model connection resolved by the model gateway.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
import urllib.parse
from . import config


class ModelError(RuntimeError):
    pass


def _config():
    base = (os.environ.get('AGENTONE_MODEL_BASE_URL') or '').rstrip('/')
    name = os.environ.get('AGENTONE_MODEL_NAME') or ''
    key = os.environ.get('AGENTONE_MODEL_KEY') or ''
    provider = (os.environ.get('AGENTONE_MODEL_PROVIDER') or 'anthropic').lower()
    if provider not in ('anthropic', 'openai'):
        raise ModelError('unsupported model provider')
    if not base or not name or (provider != 'openai' and not key):
        raise ModelError('model connection is not configured')
    return base, name, key, provider


def _connection(connection=None):
    if connection:
        base = str(connection.get('base_url') or '').rstrip('/')
        name = str(connection.get('model') or '')
        key = str(connection.get('api_key') or '')
        provider = str(connection.get('provider') or 'anthropic')
        if not base or not name or (provider != 'openai' and not key):
            raise ModelError('model connection is incomplete')
        return base, name, key, provider
    return _config()


def _bounded(value, limit):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    if len(raw) > limit:
        raise ModelError('model request exceeds limit')
    return raw


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(registered=False):
    proxy = os.environ.get('AGENTONE_MODEL_PROXY') or ''
    proxies = {'http': proxy, 'https': proxy} if proxy else {}
    handlers = [_NoRedirect()] if registered else []
    return urllib.request.build_opener(urllib.request.ProxyHandler(proxies), *handlers)


def _coerce_tool_arguments(value):
    if isinstance(value, dict):
        return value
    # Some OpenAI-compatible models serialize no-argument tools as null/[].
    if value is None or value == []:
        return {}
    if isinstance(value, str):
        nested = value.strip()
        if nested.startswith(("{", "[")):
            try:
                decoded = json.loads(nested)
            except ValueError:
                return None
            if isinstance(decoded, dict):
                return decoded
            if decoded is None or decoded == []:
                return {}
    return None


def _strip_trailing_commas(text):
    """Remove commas directly before closing containers, outside strings."""
    out = []
    quoted = escaped = False
    for index, char in enumerate(text):
        if quoted:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == ",":
            nxt = index + 1
            while nxt < len(text) and text[nxt] in " \t\r\n":
                nxt += 1
            if nxt < len(text) and text[nxt] in "}]":
                continue
        out.append(char)
    return "".join(out)


def _close_tool_arguments(text):
    """Close containers missing at the end of a truncated argument object.

    Deliberately refuses to close an unterminated string: inventing the tail
    would execute a tool with fabricated or partial arguments.
    """
    stack = []
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]":
            if not stack or stack.pop() != char:
                return None
    if quoted or not stack:
        return None
    body = text.rstrip()
    while body.endswith(","):
        body = body[:-1].rstrip()
    if body.endswith(":"):
        return None
    return body + "".join(reversed(stack))


def _parse_tool_arguments(raw):
    """Parse streamed JSON arguments, repairing common model truncation quirks."""
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    variants = [text]
    embedded = text.find("{")
    if embedded > 0:
        variants.append(text[embedded:])
    for candidate in variants:
        cleaned = _strip_trailing_commas(candidate)
        repaired = _close_tool_arguments(cleaned)
        for item in (candidate, cleaned, repaired):
            if not item:
                continue
            try:
                value = json.loads(item)
            except ValueError:
                continue
            coerced = _coerce_tool_arguments(value)
            if coerced is not None:
                return coerced
        try:
            value, _ = json.JSONDecoder().raw_decode(candidate)
        except ValueError:
            continue
        coerced = _coerce_tool_arguments(value)
        if coerced is not None:
            return coerced
    raise ModelError('model tool arguments invalid')


def _parse_anthropic(data, name, text_max_chars=None):
    content = data.get('content')
    if not isinstance(content, list):
        raise ModelError('model response invalid')
    blocks = []
    text_limit = int(text_max_chars or config.MODEL_TEXT_MAX_CHARS)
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
            blocks.append({'type': 'text', 'text': block['text'][:text_limit]})
    usage = data.get('usage') or {}
    return {
        'content': blocks,
        'stop_reason': data.get('stop_reason') or '',
        'usage': {'input_tokens': int(usage.get('input_tokens') or 0),
                  'output_tokens': int(usage.get('output_tokens') or 0)},
        'model': name,
    }


def _parse_openai(data, name, text_max_chars=None):
    choices = data.get('choices') or []
    if not choices or not isinstance(choices[0], dict):
        raise ModelError('model response invalid')
    message = choices[0].get('message') or {}
    blocks = []
    finish_reason = choices[0].get('finish_reason') or ''
    text_limit = int(text_max_chars or config.MODEL_TEXT_MAX_CHARS)
    text = message.get('content')
    if isinstance(text, str) and text:
        blocks.append({'type': 'text', 'text': text[:text_limit]})
    for raw_call in message.get('tool_calls') or []:
        call = raw_call if isinstance(raw_call, dict) else {}
        function = call.get('function') or {}
        if not isinstance(function, dict):
            function = {}
        block = {'type': 'tool_use', 'id': str(call.get('id') or ''),
                 'name': str(function.get('name') or '')}
        try:
            block['input'] = _parse_tool_arguments(
                function.get('arguments') or '{}')
        except ModelError:
            # Let the runtime return a recoverable tool error instead of
            # aborting the whole turn on one malformed model call.
            block['input'] = {}
            block['invalid_arguments'] = True
            if finish_reason == 'length':
                block['truncated'] = True
        blocks.append(block)
    if not blocks:
        blocks.append({'type': 'text', 'text': ''})
    usage = data.get('usage') or {}
    return {
        'content': blocks,
        'stop_reason': finish_reason,
        'usage': {'input_tokens': int(usage.get('prompt_tokens') or 0),
                  'output_tokens': int(usage.get('completion_tokens') or 0)},
        'model': name,
    }


def _openai_messages(messages, system):
    result = [{'role': 'system', 'content': system}] if system else []
    for message in messages:
        role, content = message.get('role'), message.get('content')
        if not isinstance(content, list):
            result.append(message)
            continue
        if role == 'assistant':
            text = []
            calls = []
            for block in content:
                if block['type'] == 'text':
                    text.append(block['text'])
                elif block['type'] == 'tool_use':
                    calls.append({'id': block['id'], 'type': 'function',
                                  'function': {'name': block['name'],
                                               'arguments': json.dumps(block['input'])}})
                else:
                    raise ModelError('unsupported model message block')
            entry = {'role': 'assistant', 'content': '\n'.join(text) or None}
            if calls:
                entry['tool_calls'] = calls
            result.append(entry)
        elif role == 'user':
            for block in content:
                if block['type'] == 'tool_result' and isinstance(block['content'], str):
                    result.append({'role': 'tool', 'tool_call_id': block['tool_use_id'],
                                   'content': block['content']})
                elif block['type'] == 'text':
                    result.append({'role': 'user', 'content': block['text']})
                else:
                    raise ModelError('unsupported model message block')
        else:
            raise ModelError('unsupported model message role')
    return result


def estimate_tokens(value):
    """Conservative token estimate used for context budgeting.

    Chinese/CJK characters are roughly one token each; ASCII text is roughly
    four characters per token.  This intentionally overestimates slightly.
    """
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    non_ascii = sum(1 for char in text if ord(char) > 127)
    ascii_chars = len(text) - non_ascii
    return non_ascii + (ascii_chars + 3) // 4


def token_budget(messages, system='', tools=None, connection=None, requested=2048):
    """Return a safe max_tokens value for a connection's context window."""
    max_tokens = int(requested)
    if connection:
        if connection.get("max_output_tokens"):
            max_tokens = min(max_tokens, int(connection["max_output_tokens"]))
        context_window = connection.get("context_window")
        if context_window:
            prompt_tokens = estimate_tokens({
                "messages": messages or [],
                "system": system or "",
                "tools": tools or []})
            available = int(context_window) - prompt_tokens - 64
            if available < 128:
                raise ModelError(
                    "model context window exhausted (%d prompt tokens, window %d)"
                    % (prompt_tokens, int(context_window)))
            max_tokens = min(max_tokens, available)
            if not connection.get("max_output_tokens"):
                max_tokens = min(max_tokens, max(256, int(context_window) // 4))
    return max_tokens


def _http_error_detail(exc):
    try:
        raw = exc.read(8192)
    except Exception:
        raw = b""
    if isinstance(raw, (bytes, bytearray)):
        text = raw.decode("utf-8", "replace")
    else:
        text = str(raw or "")
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                text = str(error.get("message") or error.get("code") or text)
            elif isinstance(error, str):
                text = error
    except Exception:
        pass
    return " ".join(text.split())[:300]


def _http_error_message(code, detail):
    return ("model HTTP %s: %s" % (code, detail)) if detail else ("model HTTP %s" % code)


def _context_retry_max_tokens(detail, estimated_prompt, requested):
    match = re.search(r"maximum context length is\s+(\d+)\s+tokens", detail, re.I)
    if not match:
        return None
    context = int(match.group(1))
    prompts = [
        re.search(r"(\d+)\s+in the messages", detail, re.I),
        re.search(r"messages resulted in\s+(\d+)\s+tokens", detail, re.I),
        re.search(r"prompt[^0-9]{0,20}(\d+)\s+tokens", detail, re.I),
    ]
    prompt_tokens = next((int(m.group(1)) for m in prompts if m), int(estimated_prompt))
    allowed = context - prompt_tokens - 64
    if allowed < 128 or allowed >= requested:
        return None
    return allowed


def invoke(messages, system='', tools=None, max_tokens=2048, timeout=60,
           connection=None, json_output=False, stream=False, on_text=None,
           limits=None):
    opts = limits or {}
    request_limit = int(opts.get('model_request_max_bytes') or config.MODEL_REQUEST_MAX_BYTES)
    text_limit = int(opts.get('model_text_max_chars') or config.MODEL_TEXT_MAX_CHARS)
    result_limit = int(opts.get('model_result_max_bytes') or config.MODEL_RESULT_MAX_BYTES)
    max_bytes = int(opts.get('model_stream_max_bytes') or config.MODEL_STREAM_MAX_BYTES)
    max_line = int(opts.get('model_stream_max_line_bytes') or config.MODEL_STREAM_MAX_LINE_BYTES)
    response_limit = max(400000, result_limit * 4)
    base, name, key, provider = _connection(connection)
    if provider == 'openai':
        try:
            translated = _openai_messages(messages, system)
        except (KeyError, AttributeError, TypeError) as exc:
            raise ModelError('model messages invalid') from exc
        body = {'model': name, 'max_tokens': int(max_tokens), 'messages': translated}
        if json_output:
            body['response_format'] = {'type': 'json_object'}
        if tools:
            body['tools'] = [
                {'type': 'function',
                 'function': {'name': tool['name'],
                              'description': tool.get('description') or '',
                              'parameters': tool.get('input_schema') or {}}}
                for tool in tools]
        if stream:
            body['stream'] = True
            body['stream_options'] = {'include_usage': True}
        url = base + '/v1/chat/completions'
        headers = {'Content-Type': 'application/json'}
        if key:
            headers['Authorization'] = 'Bearer ' + key
        parser = lambda data, model_name: _parse_openai(data, model_name, text_limit)
    else:
        body = {'model': name, 'max_tokens': int(max_tokens),
                'messages': messages}
        if system:
            body['system'] = system
        if tools:
            body['tools'] = tools
        if stream:
            body['stream'] = True
        url = base + '/v1/messages'
        headers = {'Content-Type': 'application/json', 'x-api-key': key,
                   'anthropic-version': '2023-06-01'}
        parser = lambda data, model_name: _parse_anthropic(data, model_name, text_limit)

    def send(max_tokens_value):
        body['max_tokens'] = int(max_tokens_value)
        raw = _bounded(body, request_limit)
        req = urllib.request.Request(url, data=raw, method='POST', headers=headers)
        with _opener(registered=connection is not None).open(req, timeout=timeout) as response:
            return (_read_stream(response, provider, name, on_text, timeout,
                                 max_bytes=max_bytes, max_line=max_line)
                    if stream else json.loads(response.read(response_limit)))

    estimated_prompt = estimate_tokens({'messages': messages, 'system': system,
                                        'tools': tools or []})
    try:
        data = send(max_tokens)
    except urllib.error.HTTPError as exc:
        detail = _http_error_detail(exc)
        retry_tokens = None
        if exc.code == 400:
            retry_tokens = _context_retry_max_tokens(
                detail, estimated_prompt, int(max_tokens))
        if retry_tokens:
            try:
                data = send(retry_tokens)
            except urllib.error.HTTPError as retry_exc:
                raise ModelError(_http_error_message(
                    retry_exc.code, _http_error_detail(retry_exc))) from None
            except (urllib.error.URLError, TimeoutError):
                raise ModelError('model network error') from None
            except (ValueError, UnicodeError, KeyError, TypeError, AttributeError):
                raise ModelError('model response invalid') from None
        else:
            raise ModelError(_http_error_message(exc.code, detail)) from None
    except (urllib.error.URLError, TimeoutError):
        raise ModelError('model network error') from None
    except (ValueError, UnicodeError, KeyError, TypeError, AttributeError):
        raise ModelError('model response invalid') from None
    result = parser(data, name)
    _bounded(result, result_limit)
    return result


def _read_stream(response, provider, name, on_text, timeout,
                 max_bytes=None, max_line=None):
    """Accumulate a bounded provider SSE response into the existing shape."""
    deadline = time.monotonic() + timeout
    max_bytes = int(max_bytes or config.MODEL_STREAM_MAX_BYTES)
    max_line = int(max_line or config.MODEL_STREAM_MAX_LINE_BYTES)
    total = 0
    text = ""
    tools = {}
    blocks = {}
    usage = {}
    reason = ""
    ended = False
    data_lines = []

    def events():
        nonlocal total
        while True:
            if time.monotonic() >= deadline:
                raise ModelError("model stream deadline exceeded")
            line = response.readline(max_line + 1)
            if not line:
                return
            total += len(line)
            if len(line) > max_line or total > max_bytes:
                raise ModelError("model stream exceeds limit")
            value = line.decode("utf-8").rstrip("\r\n")
            if not value:
                if data_lines:
                    yield "\n".join(data_lines)
                    data_lines.clear()
            elif value.startswith("data:"):
                data_lines.append(value[5:].lstrip(" "))

    for raw in events():
        if raw == "[DONE]" and provider == "openai":
            ended = True
            break
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("error") or data.get("type") == "error":
            raise ModelError("model stream provider error")
        if provider == "openai":
            if data.get("usage"):
                usage = data["usage"]
            for choice in data.get("choices") or []:
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta") or {}
                chunk = delta.get("content") or ""
                if chunk:
                    text += chunk
                    if on_text:
                        on_text(chunk)
                for call in delta.get("tool_calls") or []:
                    index = int(call["index"])
                    target = tools.setdefault(index, {"id": "", "type": "function",
                        "function": {"name": "", "arguments": ""}})
                    target["id"] += call.get("id") or ""
                    function = call.get("function") or {}
                    target["function"]["name"] += function.get("name") or ""
                    target["function"]["arguments"] += function.get("arguments") or ""
                reason = choice.get("finish_reason") or reason
        else:
            kind = data.get("type")
            if kind == "message_start":
                usage.update((data.get("message") or {}).get("usage") or {})
            elif kind == "content_block_start":
                block = data["content_block"]
                if block.get("type") in ("text", "tool_use"):
                    blocks[int(data["index"])] = dict(block)
            elif kind == "content_block_delta":
                delta = data.get("delta") or {}
                block = blocks.get(int(data["index"]))
                if block is None:
                    continue
                if delta.get("type") == "text_delta":
                    chunk = delta.get("text") or ""
                    block["text"] = block.get("text", "") + chunk
                    if on_text:
                        on_text(chunk)
                elif delta.get("type") == "input_json_delta":
                    block["_json"] = block.get("_json", "") + delta.get("partial_json", "")
            elif kind == "message_delta":
                usage.update(data.get("usage") or {})
                reason = (data.get("delta") or {}).get("stop_reason") or reason
            elif kind == "message_stop":
                ended = True
                break
    if not ended or not reason:
        raise ModelError("model stream ended before completion")
    if provider == "openai":
        return {"choices": [{"message": {"content": text,
                    "tool_calls": [tools[index] for index in sorted(tools)]},
                    "finish_reason": reason}], "usage": usage}
    content = []
    for index in sorted(blocks):
        block = blocks[index]
        if "_json" in block:
            block["input"] = json.loads(block.pop("_json"))
        content.append(block)
    return {"content": content, "stop_reason": reason, "usage": usage}
