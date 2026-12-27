"""Default model configuration supports the local OpenAI-compatible vLLM."""

from unittest import mock

from agentone import config, model


def test_default_provider_openai_and_keyless_local(monkeypatch):
    monkeypatch.setenv("AGENTONE_MODEL_BASE_URL",
                       "http://agentone-vllm.agentone-ai.svc.cluster.local:8000")
    monkeypatch.setenv("AGENTONE_MODEL_NAME", "qwen2.5-7b")
    monkeypatch.setenv("AGENTONE_MODEL_KEY", "")
    monkeypatch.setenv("AGENTONE_MODEL_PROVIDER", "openai")
    base, name, key, provider = model._connection()
    assert provider == "openai"
    assert name == "qwen2.5-7b"
    assert base.endswith(":8000")


def test_default_anthropic_still_requires_key(monkeypatch):
    monkeypatch.setenv("AGENTONE_MODEL_BASE_URL", "https://api.example.com/anthropic")
    monkeypatch.setenv("AGENTONE_MODEL_NAME", "m")
    monkeypatch.setenv("AGENTONE_MODEL_KEY", "")
    monkeypatch.setenv("AGENTONE_MODEL_PROVIDER", "anthropic")
    try:
        model._connection()
    except model.ModelError:
        pass
    else:
        raise AssertionError("anthropic default must require a key")


def test_tool_arguments_tolerate_truncated_tail_and_fences():
    assert model._parse_tool_arguments('{"a": 1') == {"a": 1}
    assert model._parse_tool_arguments('```json\n{"a": 1}\n```') == {"a": 1}
    try:
        model._parse_tool_arguments("not json")
    except model.ModelError:
        pass
    else:
        raise AssertionError("invalid arguments must raise")


def test_tool_arguments_repair_common_openai_compatible_shapes():
    assert model._parse_tool_arguments("") == {}
    assert model._parse_tool_arguments("[]") == {}
    assert model._parse_tool_arguments("null") == {}
    assert model._parse_tool_arguments('{"a": [1, 2') == {"a": [1, 2]}
    assert model._parse_tool_arguments('{"a": 1,}') == {"a": 1}
    assert model._parse_tool_arguments('{"a": 1}{"a": 2}') == {"a": 1}
    assert model._parse_tool_arguments('"{\\"a\\": 1}"') == {"a": 1}
    try:
        model._parse_tool_arguments('{"query": "truncated')
    except model.ModelError:
        pass
    else:
        raise AssertionError("a truncated string must not be fabricated")


def test_malformed_tool_arguments_mark_the_call_for_runtime_recovery():
    result = model._parse_openai({"choices": [{
        "finish_reason": "length",
        "message": {"content": None, "tool_calls": [{
            "id": "call-1", "function": {
                "name": "knowledge_search",
                "arguments": '{"query": "truncated'}}]}}]}, "deepseek-test")
    self = result["content"][0]
    assert self == {"type": "tool_use", "id": "call-1",
                    "name": "knowledge_search", "input": {},
                    "invalid_arguments": True, "truncated": True}


def test_empty_object_tool_arguments_remain_normal_calls():
    result = model._parse_openai({"choices": [{
        "finish_reason": "tool_calls",
        "message": {"content": None, "tool_calls": [{
            "id": "call-1", "function": {
                "name": "get_cluster_summary", "arguments": "[]"}}]}}]},
        "deepseek-test")
    assert result["content"][0] == {
        "type": "tool_use", "id": "call-1",
        "name": "get_cluster_summary", "input": {}}


def test_runtime_model_output_cap_is_raised_above_legacy_2048():
    from agentone import config
    assert config.MODEL_MAX_TOKENS >= 8192


def test_token_budget_reserves_context_and_output():
    connection = {"context_window": 8192, "max_output_tokens": 2048}
    assert model.token_budget(
        [{"role": "user", "content": "hi"}],
        connection=connection, requested=8192) == 2048
    assert model.token_budget(
        [{"role": "user", "content": "hi"}],
        connection={"context_window": 8192}, requested=8192) == 2048
    try:
        model.token_budget([{"role": "user", "content": "中" * 8100}],
                           connection=connection, requested=8192)
    except model.ModelError as exc:
        assert "context window" in str(exc)
    else:
        raise AssertionError("exhausted context window must fail locally")
    assert model.estimate_tokens("中文") == 2
    assert model.estimate_tokens("abcd") == 1


def test_http_400_context_error_is_detailed_and_retried_with_smaller_completion():
    import io
    import json
    calls = []

    class Opener:
        def open(self, request, timeout=None):
            calls.append(json.loads(request.data))
            if len(calls) == 1:
                detail = {"error": {"message": (
                    "This model's maximum context length is 8192 tokens. "
                    "However, you requested 9663 tokens (1471 in the messages, "
                    "8192 in the completion). Please reduce the length of the "
                    "messages or completion.")}}
                raise model.urllib.error.HTTPError(
                    request.full_url, 400, "Bad Request", {},
                    io.BytesIO(json.dumps(detail).encode()))
            return io.BytesIO(json.dumps({
                "choices": [{"finish_reason": "stop",
                             "message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1471, "completion_tokens": 1}}).encode())

    connection = {"provider": "openai", "base_url": "https://m.example",
                  "model": "qwen2.5-7b", "api_key": "k"}
    with mock.patch.object(model, "_opener", return_value=Opener()):
        result = model.invoke([{"role": "user", "content": "hi"}],
                              connection=connection, max_tokens=8192)
    assert result["content"][0]["text"] == "ok"
    assert calls[0]["max_tokens"] == 8192
    assert calls[1]["max_tokens"] == 8192 - 1471 - 64


def test_non_context_http_400_keeps_provider_error_detail():
    import io
    import json

    class Boom:
        def open(self, request, timeout=None):
            raise model.urllib.error.HTTPError(
                request.full_url, 400, "Bad Request", {},
                io.BytesIO(json.dumps({"error": {
                    "message": "tool schema is invalid"}}).encode()))

    with mock.patch.object(model, "_opener", return_value=Boom()):
        try:
            model.invoke([{"role": "user", "content": "hi"}],
                         connection={"provider": "openai",
                                     "base_url": "https://m.example",
                                     "model": "m", "api_key": "k"})
        except model.ModelError as exc:
            assert "model HTTP 400" in str(exc)
            assert "tool schema is invalid" in str(exc)
        else:
            raise AssertionError("HTTP 400 must raise ModelError")
