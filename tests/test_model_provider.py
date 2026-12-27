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
