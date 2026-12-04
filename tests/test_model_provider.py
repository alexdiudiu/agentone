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
