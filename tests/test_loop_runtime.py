"""Runtime contract: supervisor fan-out uses isolated workspaces in parallel."""

import importlib.util
import os
import pathlib
import time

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
