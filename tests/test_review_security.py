"""Regression tests for the v48-v54 Codex review (local, no network/DB)."""
import base64
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import zipfile
from unittest import mock

import pytest

from agentone import archive_safety, config, knowledge_parse, mcp_external
from agentone.api import Handler, _tool_invocation_key
from agentone.capabilities import CapabilityError, CapabilityStore
from agentone.product import ProductError

ROOT = pathlib.Path(__file__).resolve().parents[1]


def handler(path, body):
    h = object.__new__(Handler)
    h.path = path
    h.headers = {}
    h._user = mock.Mock(return_value={"id": "owner", "username": "review",
                                      "role": "user"})
    h._body = mock.Mock(return_value=body)
    h._send = mock.Mock(side_effect=lambda *a, **kw: a)
    h.product = mock.Mock()
    h.capabilities = mock.Mock()
    h.images = mock.Mock()
    h.s3 = mock.Mock()
    return h


def test_allowlist_is_host_and_port_exact():
    assert mcp_external._allowed("internal.example", 443,
                                 ("internal.example:443",))
    assert not mcp_external._allowed("internal.example", 80,
                                     ("internal.example:443",))


def test_cgnat_and_private_ranges_are_blocked():
    with mock.patch.object(config, "MCP_EGRESS_ALLOW", ()), \
            mock.patch.object(mcp_external.socket, "getaddrinfo",
                              return_value=[(2, 1, 6, "", ("100.64.0.1", 80))]):
        with pytest.raises(mcp_external.MCPExternalError):
            mcp_external.validate_url("http://review.example/mcp")


def test_redirects_are_not_followed(monkeypatch):
    class FakeConnection:
        def __init__(self, *args, **kwargs):
            pass
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            response = mock.Mock()
            response.status = 302
            response.read.return_value = b""
            response.getheaders.return_value = []
            return response
        def close(self):
            pass
    monkeypatch.setattr(mcp_external, "_resolve_target",
                        lambda url: (mock.Mock(scheme="http", hostname="x",
                                               port=80, path="/", query=""),
                                     80, ["192.0.2.1"]))
    monkeypatch.setattr(mcp_external, "_PinnedHTTPConnection", FakeConnection)
    with pytest.raises(mcp_external.MCPExternalError):
        mcp_external.post_json("http://x/", {}, {})


def test_catalog_ref_must_match_approved_repository():
    digest = "sha256:" + "a" * 64
    body = {"mode": "byo_image", "runtime_kind": "container",
            "image_digest": digest,
            "image_ref": "registry.local/agentone/other/private:v1"}
    h = handler("/api/agents/11111111-1111-1111-1111-111111111111/draft", body)
    h._agent = mock.Mock(return_value={"id": "agent",
                                       "runtime_kind": "container"})
    h.capabilities.normalize.return_value = {}
    h.images.deployable_digest.return_value = {
        "runtime_kind": "container", "repository_id": "own-repo",
        "namespace": "agentone/own/private"}
    with mock.patch.object(config, "IMAGE_CATALOG_DEPLOY", True), \
            mock.patch.object(config, "REGISTRY_HOST", "registry.local"), \
            mock.patch.object(config, "BYO_IMAGE_ALLOW", ()):
        assert h.do_POST()[0] == 400
        h.product.save_draft.reset_mock()
        body["image_ref"] = "registry.local/agentone/own/private:v1"
        assert h.do_POST()[0] == 200
        assert h.product.save_draft.call_args.kwargs["image_ref"] == \
            "registry.local/agentone/own/private@" + digest


def test_tool_invocation_keys_are_stable_and_distinct():
    base = {"step": 1, "ordinal": 2}
    first = _tool_invocation_key("job", base)
    assert first == _tool_invocation_key("job", dict(base))
    child = dict(base, subagent="researcher", task=0,
                 child_step=1, child_ordinal=1)
    other_task = dict(child, task=1)
    assert _tool_invocation_key("job", child) != _tool_invocation_key(
        "job", other_task)
    assert _tool_invocation_key("job", child) == _tool_invocation_key(
        "job", dict(child))


def test_zip_and_docx_limits_are_checked_before_reading():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("skill.json", json.dumps({"name": "x",
                                                   "instructions": "x"}))
        archive.writestr("files/大.txt", b"x" * (6 * 1024 * 1024))
    with pytest.raises(archive_safety.ArchiveError):
        archive_safety.open_zip(buffer.getvalue(), max_entries=50,
                                max_bytes=5 * 1024 * 1024)
    buffer2 = io.BytesIO()
    with zipfile.ZipFile(buffer2, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"<x>" + b"a" * (21 * 1024 * 1024))
    with pytest.raises(knowledge_parse.ParseError):
        knowledge_parse._docx_text(buffer2.getvalue())


def test_knowledge_upload_removes_object_on_parse_failure():
    h = handler("/api/knowledge/bases/11111111-1111-1111-1111-111111111111/documents",
                {"name": "empty.txt",
                 "content_b64": base64.b64encode(b" ").decode()})
    h.capabilities.create_document_upload.side_effect = \
        knowledge_parse.ParseError("no text")
    assert h.do_POST()[0] == 400
    assert h.s3.put.call_count == 0
    assert h.s3.delete.call_count == 0


def test_legacy_default_knowledge_base_route_is_accepted():
    kb = "kb-default-11111111-1111-1111-1111-111111111111"
    h = handler("/api/knowledge/bases/" + kb, {})
    h._principal = mock.Mock(return_value={
        "kind": "user", "user": h._user(), "tenant": "owner"})
    h.capabilities.get_base.return_value = {"id": kb, "name": "默认知识库"}
    assert h.do_GET()[0] == 200
    h.capabilities.get_base.assert_called_once()


def _load_guest():
    with mock.patch.dict(os.environ, {
        "AGENTONE_DATA_URL": "http://127.0.0.1:1",
        "AGENTONE_DATA_TOKEN": "test-only-placeholder",
        "AGENTONE_JOB_ID": "review-job",
        "AGENTONE_BOOTSTRAP_NO_MAIN": "1"}):
        spec = importlib.util.spec_from_file_location(
            "review_guest2", ROOT / "agentone/guest_bootstrap.py")
        guest = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(guest)
    return guest


def test_subagent_cannot_execute_unadvertised_tool():
    guest = _load_guest()
    with tempfile.TemporaryDirectory(prefix="agentone-review-") as d:
        guest.ROOT = guest.DATA = pathlib.Path(d)
        guest._inputs = set()

        def model(messages, tools, system):
            if any(m.get("role") == "assistant" for m in messages):
                return {"content": [{"type": "text", "text": "done"}]}
            if "子代理" in system:
                return {"content": [{"type": "tool_use", "id": "u1",
                                     "name": "write_file",
                                     "input": {"name": "written.txt",
                                               "content": "x"}}]}
            return {"content": [{"type": "tool_use", "id": "d1",
                                 "name": "delegate",
                                 "input": {"agent": "r", "task": "go"}}]}

        with mock.patch.object(guest, "model_call", model), \
                mock.patch.object(guest, "api", lambda *a, **k: {}), \
                mock.patch.object(guest, "report_step", lambda *a: None), \
                mock.patch.object(guest, "save_checkpoint", lambda *a: None):
            out = guest.standard_loop({
                "input": "go", "capabilities": {
                    "loop": {"mode": "supervisor", "subagents": [
                        {"name": "r", "tools": ["read_file"], "max_steps": 1}]}}})
        assert not list(pathlib.Path(d).glob("subagents/*/written.txt"))
        assert out["result"]["tool_events"][0]["status"] == "FAILED"


class _DummyLedger:
    def _tx(self):
        class Ctx:
            def __enter__(self):
                return mock.Mock()
            def __exit__(self, *args):
                return False
        return Ctx()


def test_external_mcp_runtime_switch_stops_existing_calls():
    store = CapabilityStore(_DummyLedger())
    row = {"id": "server", "name": "review", "state": "ACTIVE",
           "tools": [{"name": "echo"}], "url": "https://review.example/mcp",
           "timeout_seconds": 3, "auth_ciphertext": None}
    with mock.patch.object(store, "_mcp_row", return_value=row), \
            mock.patch.object(config, "MCP_EXTERNAL_ENABLED", False), \
            mock.patch.object(mcp_external, "call_tool") as call:
        with pytest.raises(CapabilityError):
            store.mcp_external_call("owner", "server", "echo", {})
        call.assert_not_called()


def test_approval_recheck_blocks_cancelled_turn():
    h = handler("/api/runtime/mcp", {"tool": "review.echo", "arguments": {}})
    h._principal = mock.Mock(return_value={"kind": "workload"})
    turn = {"id": "turn", "owner_id": "owner", "state": "RUNNING"}
    session = {"id": "session", "agent_id": "agent"}
    version = {"capabilities": {
        "mcp_external": [{"name": "review", "server_id": "server",
                          "tools": ["echo"]}],
        "approval": {"tools": {"mcp_external": True}}}}
    h._job_context = mock.Mock(side_effect=[
        ("job", turn, session, version),
        ProductError("turn is not active")])
    h.product.create_tool_approval.return_value = {"id": "approval", "state": "PENDING"}
    h.product.await_tool_approval.return_value = "APPROVED"
    h.policies = mock.Mock()
    h.policies.evaluate.return_value = {
        "decision": "REQUIRE_APPROVAL", "reason": "legacy approval",
        "platform_policy_version": "platform-v1", "policy_version": "tenant-v1",
        "rule_id": None, "layer": "tool"}
    h.policies.revisions.return_value = ("platform-v1", "tenant-v1")
    with mock.patch.object(config, "MCP_EXTERNAL_ENABLED", True):
        result = h.do_POST()
    assert result[0] == 409
    h.product.await_tool_approval.assert_called_once_with("owner", "approval", timeout=220)
    assert h._job_context.call_count == 2
    h.capabilities.mcp_external_call.assert_not_called()


def test_knowledge_upload_cleans_object_on_quota_failure():
    h = handler("/api/knowledge/bases/11111111-1111-1111-1111-111111111111/documents",
                {"name": "ok.txt",
                 "content_b64": base64.b64encode(b"hello").decode()})
    h.capabilities.create_document_upload.side_effect = \
        CapabilityError("knowledge base size quota exceeded")
    assert h.do_POST()[0] == 400
    assert h.s3.put.call_count == 1
    assert h.s3.delete.call_count == 1


def test_skill_version_stays_unpublished_when_object_write_fails():
    h = handler("/api/skills/package", {
        "name": "review-skill", "instructions": "test",
        "files": [{"path": "readme.txt",
                   "content_b64": base64.b64encode(b"x").decode()}]})
    h.capabilities.create_skill_package.return_value = {
        "id": "skill", "version_id": "version", "seq": 1}
    h.s3.put.side_effect = RuntimeError("injected S3 failure")
    assert h.do_POST()[0] == 503
    h.capabilities.set_skill_version_state.assert_called_with(
        "owner", "version", "FAILED")


def test_skill_export_fails_when_object_is_missing():
    h = handler("/api/skills/11111111-1111-1111-1111-111111111111/versions/22222222-2222-2222-2222-222222222222/export", {})
    h.capabilities.skill_package_detail.return_value = {
        "id": "22222222-2222-2222-2222-222222222222",
        "skill_id": "11111111-1111-1111-1111-111111111111",
        "name": "s", "seq": 1, "state": "ACTIVE", "instructions": "x",
        "description": "", "parameters": {}, "checksum": "unused",
        "files": [{"path": "a.txt", "bytes": 1, "sha256": "0" * 64}]}
    h.capabilities._skill_checksum.return_value = "unused"
    h.s3.get.return_value = None
    h._principal = mock.Mock(return_value={
        "kind": "user", "user": h._user()})
    assert h.do_GET()[0] == 502


def test_skill_import_rejects_expanded_size_before_reading():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("skill.json", json.dumps({"name": "x",
                                                   "instructions": "x"}))
        archive.writestr("files/large.txt", b"x" * (6 * 1024 * 1024))
    h = handler("/api/skills/import", {
        "content_b64": base64.b64encode(buffer.getvalue()).decode()})
    assert h.do_POST()[0] == 400
    h.capabilities.create_skill_package.assert_not_called()


def test_admin_gc_cleans_stale_objects_and_skill_versions():
    h = handler("/api/ops/gc", {"older_minutes": 60})
    h._user = mock.Mock(return_value={"id": "admin", "username": "admin",
                                      "role": "admin"})
    h._is_admin = mock.Mock(return_value=True)
    h.capabilities.stale_knowledge_objects.return_value = [
        {"object_key": "knowledge/a/x.md", "owner_id": "owner"}]
    h.capabilities.stale_skill_versions.return_value = [
        {"version_id": "v1", "skill_id": "s1", "owner_id": "owner",
         "manifest": [{"path": "a.txt"}]}]
    h.s3.delete.return_value = True
    result = h.do_POST()
    assert result[0] == 200
    assert result[1]["knowledge_objects"] == 1
    h.capabilities.discard_knowledge_object.assert_called_once_with(
        "owner", "knowledge/a/x.md")
    h.capabilities.set_skill_version_state.assert_called_once_with(
        "owner", "v1", "FAILED")
