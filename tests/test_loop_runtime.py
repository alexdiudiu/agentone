"""Runtime contract: supervisor fan-out uses isolated workspaces in parallel."""

import copy
import importlib.util
import os
import pathlib
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_bootstrap(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTONE_DATA_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("AGENTONE_DATA_TOKEN", "test")
    monkeypatch.setenv("AGENTONE_JOB_ID", "job-test")
    monkeypatch.setenv("AGENTONE_BOOTSTRAP_NO_MAIN", "1")
    spec = importlib.util.spec_from_file_location(
        "agentone_guest_bootstrap", ROOT / "agentone" / "guest_bootstrap.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.DATA = tmp_path
    module.ROOT = tmp_path
    module._inputs = {"data.csv"}
    (tmp_path / "data.csv").write_text("name,amount\na,1\nb,2\n", encoding="utf-8")
    monkeypatch.setattr(module, "report_step", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "save_checkpoint", lambda *args, **kwargs: None)
    monkeypatch.setattr(module, "api", lambda *args, **kwargs: {})
    return module


@pytest.mark.parametrize("truncated, expected", [
    (False, "complete JSON object"),
    (True, "truncated while writing tool arguments"),
])
def test_invalid_tool_arguments_are_returned_for_model_retry(
        monkeypatch, tmp_path, truncated, expected):
    module = load_bootstrap(monkeypatch, tmp_path)
    executed = []
    calls = []

    def fake_model(messages, tools, system):
        calls.append(messages)
        if len(calls) == 1:
            block = {
                "type": "tool_use", "id": "u-1", "name": "knowledge_search",
                "input": {}, "invalid_arguments": True}
            if truncated:
                block["truncated"] = True
            return {"content": [block]}
        result = messages[-1]["content"][0]
        assert result["tool_use_id"] == "u-1"
        assert result["is_error"] is True
        assert expected in result["content"]
        return {"content": [{"type": "text", "text": "recovered"}]}

    monkeypatch.setattr(module, "api",
                        lambda *args, **kwargs: executed.append(args) or {})
    monkeypatch.setattr(module, "model_call", fake_model)
    output = module.standard_loop({
        "input": "recover from malformed arguments",
        "capabilities": {"knowledge_version_ids": ["v1"],
                         "loop": {"mode": "standard"}}})
    assert output["assistant_message"] == "recovered"
    assert executed == []
    event = output["result"]["tool_events"][0]
    assert event["name"] == "knowledge_search"
    assert event["status"] == "FAILED"
    assert event["error"] == "model tool arguments invalid"


def test_guest_file_limits_are_configurable_and_read_reports_truncation(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    (tmp_path / "big.txt").write_text("0123456789" * 20, encoding="utf-8")
    result = module.read_file("big.txt", tmp_path, max_chars=25, offset=5)
    assert result == {"name": "big.txt", "content": "5678901234567890123456789",
                      "offset": 5, "total_chars": 200, "truncated": True}
    module.write_file("large.txt", "巡检报告" * 3000, tmp_path)
    assert (tmp_path / "large.txt").stat().st_size > 8000
    try:
        module.write_file("too-big.txt", "x" * 9001, tmp_path, max_bytes=8000)
    except ValueError as exc:
        assert "9001 > 8000" in str(exc)
    else:
        raise AssertionError("configured max_bytes must reject oversize writes")


def test_guest_tool_error_detail_reaches_model_and_respects_limits(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    calls = []

    def fake_model(messages, tools, system):
        calls.append(messages)
        if len(calls) == 1:
            return {"content": [{
                "type": "tool_use", "id": "u-1", "name": "write_file",
                "input": {"name": "too-big.txt", "content": "x" * 9001}}]}
        result = messages[-1]["content"][0]
        assert result["is_error"] is True
        assert "tool failed: file too large: 9001 > 8000 bytes" in result["content"]
        return {"content": [{"type": "text", "text": "recovered"}]}

    monkeypatch.setattr(module, "api", lambda *args, **kwargs: {})
    monkeypatch.setattr(module, "model_call", fake_model)
    output = module.standard_loop({
        "input": "write too much",
        "limits": {"guest_write_file_max_bytes": 8000},
        "capabilities": {"loop": {"mode": "standard"}}})
    assert output["assistant_message"] == "recovered"
    assert not (tmp_path / "too-big.txt").exists()
    event = output["result"]["tool_events"][0]
    assert event["name"] == "write_file"
    assert event["status"] == "FAILED"
    assert "file too large" in event["error"]


def test_generic_standard_loop_does_not_force_report_artifact(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    captured = {}

    def fake_model(messages, tools, system):
        captured["system"] = system
        captured["tools"] = [tool["name"] for tool in tools]
        return {"content": [{"type": "text", "text": "直接回复，不写文件。"}]}

    monkeypatch.setattr(module, "model_call", fake_model)
    output = module.standard_loop({
        "input": "只回答一句话即可",
        "capabilities": {"loop": {"mode": "standard"}}})
    assert output["assistant_message"] == "直接回复，不写文件。"
    assert not (tmp_path / "report.md").exists()
    assert output["workspace_commit"]["files"] == []
    assert "report.md" not in captured["system"]
    assert "CSV analysis assistant" not in captured["system"]
    # CSV input still enables summarize_csv for legacy CSV agents, without forcing report.md.
    assert captured["tools"] == ["summarize_csv", "read_file", "write_file"]


def test_loop_workspace_mode_controls_file_tools_but_not_explicit_chat(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    seen = []

    def fake_model(messages, tools, system):
        seen.append([tool["name"] for tool in tools])
        return {"content": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(module, "model_call", fake_model)
    module.standard_loop({
        "input": "hi", "capabilities": {"loop": {"mode": "standard",
                                                 "workspace_mode": "off"}}})
    module.standard_loop({
        "input": "hi", "capabilities": {"loop": {"mode": "standard",
                                                 "workspace_mode": "read"}}})
    assert seen == [[], ["summarize_csv", "read_file"]]


def test_explicit_write_file_still_creates_artifact(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    calls = []

    def fake_model(messages, tools, system):
        calls.append(messages)
        if len(calls) == 1:
            return {"content": [{
                "type": "tool_use", "id": "w1", "name": "write_file",
                "input": {"name": "report.md", "content": "# 用户明确要求的报告"}}]}
        return {"content": [{"type": "text", "text": "报告已写入 report.md"}]}

    monkeypatch.setattr(module, "model_call", fake_model)
    output = module.standard_loop({
        "input": "请生成 report.md",
        "capabilities": {"loop": {"mode": "standard"}}})
    assert output["assistant_message"] == "报告已写入 report.md"
    assert (tmp_path / "report.md").read_text(encoding="utf-8") == "# 用户明确要求的报告"
    assert output["workspace_commit"]["files"] == ["report.md"]
    step_event = [e for e in output["result"]["tool_events"]
                  if e["name"] == "write_file"][0]
    assert step_event["status"] == "OK"


def test_context_budget_compacts_history_and_keeps_current_request(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    history = []
    for i in range(20):
        history += [
            {"role": "user", "content": {"text": "history question %d" % i}},
            {"role": "assistant", "content": "history answer %d " % i + "x" * 500}]
    captured = []

    def fake_model(messages, tools, system):
        captured.append((copy.deepcopy(messages), system))
        return {"content": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(module, "model_call", fake_model)
    output = module.standard_loop({
        "input": "当前请求必须保留",
        "history": history,
        "model_context": {"context_window": 4000, "max_output_tokens": 1000},
        "limits": {"context_compaction_percent": 75},
        "capabilities": {"loop": {"mode": "standard"}}})
    assert output["assistant_message"] == "ok"
    messages, system = captured[0]
    assert messages[-1] == {"role": "user", "content": "当前请求必须保留"}
    assert len(messages) <= 3
    assert "Context compacted" in system
    assert output["result"]["context_compactions"]
    assert output["result"]["context_compactions"][0]["before_tokens"] > output["result"]["context_compactions"][0]["after_tokens"]


def test_large_tool_result_is_truncated_before_context(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    (tmp_path / "large.txt").write_text("y" * 50000, encoding="utf-8")
    captured = []

    def fake_model(messages, tools, system):
        captured.append(copy.deepcopy(messages))
        if len(captured) == 1:
            return {"content": [{"type": "tool_use", "id": "r1", "name": "read_file",
                                 "input": {"name": "large.txt"}}]}
        content = messages[-1]["content"][0]["content"]
        assert "tool result truncated to 2000 bytes" in content
        assert len(content.encode("utf-8")) < 2300
        return {"content": [{"type": "text", "text": "done"}]}

    monkeypatch.setattr(module, "model_call", fake_model)
    output = module.standard_loop({
        "input": "read large",
        "limits": {"context_tool_result_max_bytes": 2000},
        "capabilities": {"loop": {"mode": "standard"}}})
    assert output["assistant_message"] == "done"
    assert len(captured) == 2


def test_completion_waits_past_an_intermediate_recovery_credential(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    token_file = tmp_path / "recovery-token"
    token_file.write_text("fence-2")
    monkeypatch.setenv("AGENTONE_RECOVERY_TOKEN_FILE", str(token_file))
    attempted = []
    result = {"state": "SUCCEEDED", "assistant_message": "result"}

    def request(method, path, body, token, timeout):
        assert body == result
        attempted.append(token)
        if token == "fence-3":
            return 200, {"ok": True}
        return 409, {"error": "job fence has changed"}

    monkeypatch.setattr(module, "_request", request)
    monkeypatch.setattr(module.time, "sleep", lambda _: token_file.write_text("fence-3"))
    assert module._authenticated_request("POST", "/api/runtime/complete", result, 60) == (
        200, {"ok": True})
    assert attempted == ["test", "fence-2", "fence-3"]
    assert module.TOKEN == "fence-3"


def test_supervisor_parallel_fanout_isolated_workspaces(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    started = []

    def fake_model(messages, tools, system):
        if "子代理" in system:
            started.append(time.monotonic())
            time.sleep(0.5)
            if not any(m.get("role") == "assistant" for m in messages):
                task = messages[0]["content"]
                return {"content": [{
                    "type": "tool_use", "id": "u-" + task, "name": "write_file",
                    "input": {"name": "shared.txt", "content": task}}]}
            return {"content": [{"type": "text", "text": "done"}]}
        if not any(m.get("role") == "assistant" for m in messages):
            return {"content": [{
                "type": "tool_use", "id": "delegate-1", "name": "delegate",
                "input": {"agent": "researcher", "tasks": ["alpha", "beta"]}}]}
        return {"content": [{"type": "text", "text": "final answer"}]}

    monkeypatch.setattr(module, "model_call", fake_model)
    output = module.standard_loop({
        "input": "fan out",
        "capabilities": {
            "loop": {
                "mode": "supervisor",
                "subagents": [{"name": "researcher", "system_prompt": "research",
                               "tools": ["write_file"], "max_steps": 2}],
                "max_delegations": 4,
            }
        },
    })
    assert output["assistant_message"] == "final answer"
    assert output["result"]["loop_mode"] == "supervisor"
    delegate = [e for e in output["result"]["tool_events"]
                if e["name"] == "delegate"][0]
    assert delegate["parallel"] is True and delegate["subagent_count"] == 2
    first_calls = sorted(started)[:2]
    assert len(first_calls) == 2
    elapsed = first_calls[1] - first_calls[0]
    assert elapsed < 0.35, "subagents did not start concurrently: %.2fs" % elapsed
    workspaces = sorted((tmp_path / "subagents").iterdir())
    assert len(workspaces) == 2
    contents = sorted((ws / "shared.txt").read_text(encoding="utf-8")
                      for ws in workspaces)
    assert contents == ["alpha", "beta"]
    for ws in workspaces:
        assert (ws / "data.csv").is_file()
    assert not (tmp_path / "shared.txt").exists()


def test_completion_waits_for_newer_credential_in_cube_directory(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    (recovery / "fence-2.json").write_text(
        '{"fence": 2, "job_id": "job-test", "token": "fence-2"}')
    monkeypatch.setenv("AGENTONE_RECOVERY_DIR", str(recovery))
    attempted = []
    result = {"state": "SUCCEEDED", "assistant_message": "result"}

    def request(method, path, body, token, timeout):
        attempted.append(token)
        if token == "fence-3":
            return 200, {"ok": True}
        return 409, {"error": "job fence has changed"}

    def sleep(_):
        (recovery / "fence-3.json").write_text(
            '{"fence": 3, "job_id": "job-test", "token": "fence-3"}')

    monkeypatch.setattr(module, "_request", request)
    monkeypatch.setattr(module.time, "sleep", sleep)
    assert module._authenticated_request(
        "POST", "/api/runtime/complete", result, 60) == (200, {"ok": True})
    assert attempted == ["test", "fence-2", "fence-3"]
    assert module.TOKEN == "fence-3"


def test_cube_recovery_ignores_other_job_and_higher_fence_wins(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    (recovery / "fence-2.json").write_text(
        '{"fence": 2, "job_id": "other-job", "token": "wrong-job"}')
    (recovery / "fence-4.json").write_text(
        '{"fence": 4, "job_id": "job-test", "token": "fence-4"}')
    (recovery / "fence-3.json").write_text(
        '{"fence": 3, "job_id": "job-test", "token": "fence-3"}')
    monkeypatch.setenv("AGENTONE_RECOVERY_DIR", str(recovery))
    candidates = module._recovery_candidates()
    assert [token for _, token in candidates] == ["fence-4", "fence-3"]


def test_accepted_request_is_never_resent_and_other_409_does_not_wait(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    token_file = tmp_path / "recovery-token"
    token_file.write_text("fence-2")
    monkeypatch.setenv("AGENTONE_RECOVERY_TOKEN_FILE", str(token_file))
    calls = []

    def ok(method, path, body, token, timeout):
        calls.append(token)
        return 200, {"ok": True}

    monkeypatch.setattr(module, "_request", ok)
    assert module._authenticated_request("POST", "/api/runtime/complete", {}, 60) == (
        200, {"ok": True})
    assert calls == ["test"]
    assert module.TOKEN == "test"

    def terminal(method, path, body, token, timeout):
        calls.append(token)
        return 409, {"error": "turn is already terminal"}

    monkeypatch.setattr(module, "_request", terminal)
    assert module._authenticated_request("POST", "/api/runtime/complete", {}, 60) == (
        409, {"error": "turn is already terminal"})
    assert calls == ["test", "test"]


def test_vm_rekey_channel_waits_past_intermediate_fence(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    monkeypatch.setenv("AGENTONE_REKEY_PROOF", "proof-value")
    issued = iter([(2, "vm-2"), (3, "vm-3")])
    rekey_calls = []
    attempted = []

    def rekey():
        rekey_calls.append(True)
        return next(issued, None)

    def request(method, path, body, token, timeout):
        attempted.append(token)
        if token == "vm-3":
            return 200, {"ok": True}
        return 409, {"error": "job fence has changed"}

    monkeypatch.setattr(module, "_rekey_token", rekey)
    monkeypatch.setattr(module, "_request", request)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    assert module._authenticated_request(
        "POST", "/api/runtime/complete", {}, 60) == (200, {"ok": True})
    assert attempted == ["test", "vm-2", "vm-3"]
    assert len(rekey_calls) >= 2
    assert module.TOKEN == "vm-3"


def test_vm_rekey_channel_not_used_for_non_fence_409(monkeypatch, tmp_path):
    module = load_bootstrap(monkeypatch, tmp_path)
    monkeypatch.setenv("AGENTONE_REKEY_PROOF", "proof-value")
    called = []

    def rekey():
        called.append(True)
        return (2, "vm-2")

    def request(method, path, body, token, timeout):
        return 409, {"error": "turn is already terminal"}

    monkeypatch.setattr(module, "_rekey_token", rekey)
    monkeypatch.setattr(module, "_request", request)
    assert module._authenticated_request("POST", "/api/runtime/complete", {}, 60) == (
        409, {"error": "turn is already terminal"})
    assert called == []


def test_cube_control_plane_delivery_is_bound_and_monotonic(monkeypatch):
    import json
    import sys
    import types

    from agentone.runtime import CubeRuntime

    class NotFound(Exception):
        pass

    class FakeFiles:
        def __init__(self, entries=None):
            self.entries = entries or []
            self.writes = []

        def list(self, path, user=None):
            return self.entries

        def write(self, path, data, user=None):
            self.writes.append((path, data, user))

    class FakeCommands:
        def __init__(self):
            self.calls = []

        def run(self, command, timeout=None):
            self.calls.append(command)
            return types.SimpleNamespace(exit_code=0, stdout="", stderr="")

    class FakeSandbox:
        infos = {}
        default_entries = []

        def __init__(self, data, config=None):
            self.data = data
            self.sandbox_id = data["sandboxID"]
            self.files = FakeFiles(list(FakeSandbox.default_entries))
            self.commands = FakeCommands()
            FakeSandbox.last = self

        def get_info(self):
            return self.infos[self.sandbox_id]

    fake = types.SimpleNamespace(SandboxNotFoundError=NotFound, Sandbox=FakeSandbox)
    monkeypatch.setitem(sys.modules, "cubesandbox", fake)
    info = types.SimpleNamespace(
        state="running", sandbox_id="cube-ref",
        metadata={"agentone.job": "job-1", "agentone.tenant": "tenant-1"})
    FakeSandbox.infos["cube-ref"] = info
    rt = object.__new__(CubeRuntime)
    rt._cfg = None
    rt._Sandbox = FakeSandbox
    job = {"id": "job-1", "tenant": "tenant-1", "fence_token": 2,
           "runtime_ref": "cube-ref"}
    assert rt.publish_recovery_credential("cube-ref", job, "token-2") is True
    path, raw, user = FakeSandbox.last.files.writes[0]
    assert path == "/tmp/agentone-recovery/fence-2.json" and user == "root"
    assert json.loads(raw) == {"fence": 2, "job_id": "job-1", "token": "token-2"}

    # A target with another job/tenant is rejected without writing.
    FakeSandbox.last.files.writes.clear()
    with pytest.raises(RuntimeError):
        rt.publish_recovery_credential(
            "cube-ref", dict(job, tenant="other-tenant"), "token-2")
    assert FakeSandbox.last.files.writes == []

    # Pooled guests are accepted only with the ledger-verified transfer flag.
    pooled = types.SimpleNamespace(
        state="running", sandbox_id="cube-ref",
        metadata={"agentone.pool_job": "pool-1",
                  "agentone.tenant": "platform:warm-pool"})
    FakeSandbox.infos["cube-ref"] = pooled
    with pytest.raises(RuntimeError):
        rt.publish_recovery_credential("cube-ref", job, "token-2")
    FakeSandbox.last.files.writes.clear()
    assert rt.publish_recovery_credential(
        "cube-ref", dict(job, pool_transfer="cube"), "token-2") is True
    assert len(FakeSandbox.last.files.writes) == 1

    # A newer file already present makes a stale delivery a no-op.
    FakeSandbox.default_entries = [{"name": "fence-3.json"}]
    FakeSandbox.last.files.writes.clear()
    assert rt.publish_recovery_credential(
        "cube-ref", dict(job, pool_transfer="cube", fence_token=2), "token-2") is True
    assert FakeSandbox.last.files.writes == []


def test_mcp_native_and_legacy_share_runtime_endpoint(monkeypatch, tmp_path):
    import re

    from agentone import mcp_server

    guest = load_bootstrap(monkeypatch, tmp_path)
    schema = {"type": "object", "properties": {"n": {"type": "integer"}},
              "required": ["n"]}
    catalog = [{"name": "read.metric", "description": "Read a live metric.",
                "input_schema": schema},
               {"name": "read/metric"}, {"name": "长" * 100}]
    server = {"id": "ops-id", "name": "ops-mcp", "tools": catalog}
    caps = {"mcp_external": [server],
            "mcp": {"tools": ["runtime_info"],
                    "tool_specs": mcp_server.tool_specs(mcp_server.TOOLS)},
            "loop": {"workspace_mode": "off"}}
    direct_names, calls, steps = [], [], []
    monkeypatch.setattr(guest, "api", lambda method, path, body: (
        calls.append((method, path, body)) or {"result": {"metric": 42}}))
    monkeypatch.setattr(guest, "report_step",
                        lambda step, reply, events: steps.extend(events))

    def fake_model(messages, tools, system):
        native = [tool for tool in tools if tool["name"].startswith("mcp__")]
        names = [tool["name"] for tool in native]
        assert len(names) == len(set(names)) == 4
        assert all(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) for name in names)
        direct_names.append(names)
        by_description = {tool["description"]: tool for tool in native}
        metric = by_description["Read a live metric."]
        assert metric["input_schema"] == schema
        spec = mcp_server.TOOLS["runtime_info"]
        builtin = by_description[spec["description"]]
        assert builtin["input_schema"] == spec["inputSchema"]
        assert by_description[""]["input_schema"] == {"type": "object", "properties": {}}
        assert "workspace_rules" not in str(tools)
        assert "take precedence" in system
        assert metric["description"] not in system
        if messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], str):
            return {"content": [
                {"type": "tool_use", "id": "direct", "name": metric["name"],
                 "input": {"n": 7}},
                {"type": "tool_use", "id": "builtin", "name": builtin["name"],
                 "input": {"kind": "container"}},
                {"type": "tool_use", "id": "legacy", "name": "mcp_call",
                 "input": {"tool": "ops-mcp.read.metric", "arguments": {"n": 8}}},
                {"type": "tool_use", "id": "denied", "name": "mcp_call",
                 "input": {"tool": "workspace_rules"}},
            ]}
        results = messages[-1]["content"]
        assert '"metric": 42' in results[0]["content"]
        assert results[3]["is_error"]
        return {"content": [{"type": "text", "text": "Metric is 42."}]}

    monkeypatch.setattr(guest, "model_call", fake_model)
    context = {"input": "Read live metric", "capabilities": caps,
               "system_prompt": "Only use mcp_call. Never call direct tools."}
    result = guest.standard_loop(context)
    assert result["assistant_message"] == "Metric is 42."
    assert calls == [
        ("POST", "/api/runtime/mcp", {"tool": tool, "arguments": args,
                                      "invocation": {"step": 1, "ordinal": ordinal}})
        for ordinal, (tool, args) in enumerate(
            [("ops-mcp.read.metric", {"n": 7}), ("runtime_info", {"kind": "container"}),
             ("ops-mcp.read.metric", {"n": 8})], 1)]
    assert [event["status"] for event in steps] == ["OK", "OK", "OK", "FAILED"]
    assert steps[0]["name"] in direct_names[0]
    server["tools"] = list(reversed(catalog))
    guest.standard_loop(context)
    assert all(names == direct_names[0] for names in direct_names)


@pytest.mark.parametrize("mode, selectors, expected", [
    ("router", ["mcp_call"], {"mcp_call", "Read", "Other"}),
    ("router", ["ops.read"], {"Read"}),
    ("supervisor", ["ops.read"], {"Read"}),
    ("supervisor", ["read_file"], set()),
])
def test_mcp_role_tool_filters(monkeypatch, tmp_path, mode, selectors, expected):
    guest = load_bootstrap(monkeypatch, tmp_path)
    calls = []
    monkeypatch.setattr(guest, "api", lambda method, path, body: (
        calls.append((path, body)) or {}))

    def fake_model(messages, tools, system):
        if system == "你是任务路由器。":
            return {"content": [{"type": "text", "text": "role"}]}
        if isinstance(messages[-1]["content"], list):
            if mode == "router" or "作为子代理" in system:
                assert messages[-1]["content"][0]["is_error"]
            return {"content": [{"type": "text", "text": "done"}]}
        if any(tool["name"] == "delegate" for tool in tools):
            return {"content": [{"type": "tool_use", "id": "d", "name": "delegate",
                                 "input": {"agent": "role", "task": "Read"}}]}
        assert {tool["description"] if tool["name"].startswith("mcp__") else tool["name"]
                for tool in tools} == expected
        return {"content": [{"type": "tool_use", "id": "unbound",
                             "name": "mcp__unbound", "input": {}}]}

    monkeypatch.setattr(guest, "model_call", fake_model)
    personas = "routes" if mode == "router" else "subagents"
    guest.standard_loop({"input": "Read", "capabilities": {
        "mcp_external": [{"name": "ops", "id": "ops-id", "tools": [
            {"name": "read", "description": "Read"},
            {"name": "other", "description": "Other"},
        ]}],
        "loop": {"mode": mode, "workspace_mode": "off",
                 personas: [{"name": "role", "tools": selectors}]},
    }})
    assert all(path != "/api/runtime/mcp" for path, _ in calls)


def test_projected_schema_is_in_compaction_budget(monkeypatch, tmp_path):
    guest = load_bootstrap(monkeypatch, tmp_path)
    captured = []

    def fake_model(messages, tools, system):
        captured.append((tools, system))
        return {"content": [{"type": "text", "text": "done"}]}

    monkeypatch.setattr(guest, "model_call", fake_model)
    context = {"input": "current", "history": [
        {"role": "assistant", "content": "x" * 1000} for _ in range(8)],
        "model_context": {"context_window": 8192, "max_output_tokens": 2048},
        "capabilities": {"loop": {"workspace_mode": "off"}}}
    assert not guest.standard_loop(context)["result"]["context_compactions"]
    assert captured[-1][0] == []
    assert "Platform tool rules" not in captured[-1][1]
    context["capabilities"]["mcp_external"] = [{"id": "ops", "name": "ops",
        "tools": [{"name": "metric", "input_schema": {"type": "object", "properties": {
            "key": {"type": "string", "description": "y" * 12000}}}}]}]
    result = guest.standard_loop(context)
    assert result["result"]["context_compactions"][0]["before_tokens"] > 5000
