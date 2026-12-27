"""Managed loop presets: validation and runtime contract."""

import pytest

from agentone.capabilities import CapabilityError, normalize_loop


def test_standard_loop_defaults():
    loop = normalize_loop({})
    assert loop["mode"] == "standard"
    assert loop["self_check"] is False
    assert loop["subagents"] == [] and loop["routes"] == []


def test_plan_execute_and_self_check():
    loop = normalize_loop({"mode": "plan_execute", "self_check": True})
    assert loop["mode"] == "plan_execute" and loop["self_check"] is True


def test_router_requires_routes_and_validates_names():
    with pytest.raises(CapabilityError):
        normalize_loop({"mode": "router"})
    loop = normalize_loop({"mode": "router", "routes": [
        {"name": "sales", "description": "sales questions",
         "system_prompt": "Answer as sales.", "tools": ["knowledge_search"]}]})
    assert loop["routes"][0]["name"] == "sales"
    with pytest.raises(CapabilityError):
        normalize_loop({"mode": "router", "routes": [
            {"name": "bad name", "system_prompt": "x"}]})


def test_supervisor_requires_subagents_and_step_bounds():
    with pytest.raises(CapabilityError):
        normalize_loop({"mode": "supervisor"})
    loop = normalize_loop({"mode": "supervisor", "subagents": [
        {"name": "researcher", "system_prompt": "research",
         "tools": ["code_run"], "max_steps": 2}]})
    assert loop["subagents"][0]["max_steps"] == 2
    with pytest.raises(CapabilityError):
        normalize_loop({"mode": "supervisor", "subagents": [
            {"name": "r", "system_prompt": "x", "max_steps": 9}]})


def test_workspace_mode_defaults_and_validates():
    assert normalize_loop({})["workspace_mode"] == "read_write"
    assert normalize_loop({"workspace_mode": "off"})["workspace_mode"] == "off"
    assert normalize_loop({"workspace_mode": "read"})["workspace_mode"] == "read"
    with pytest.raises(CapabilityError):
        normalize_loop({"workspace_mode": "write_all"})
