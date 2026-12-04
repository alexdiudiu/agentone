"""Read-only local defect probes. True means the reviewed defect was observed.

No database, cluster, external network, or real credentials are used.
Run from repository root with PYTHONPATH=. and the normal test dependencies.
This is review evidence, not an acceptance suite asserting correct behavior.
"""
import base64
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import tempfile
import urllib.request
import zipfile
from unittest.mock import Mock, patch

from agentone import config, knowledge_parse, mcp_external
from agentone.api import Handler, _tool_invocation_key
from agentone.capabilities import CapabilityStore, CapabilityError

ROOT = pathlib.Path(__file__).resolve().parents[3]
RESULTS = {}


def handler(path, body):
    h = object.__new__(Handler)
    h.path = path
    h.headers = {}
    h._user = Mock(return_value={"id": "owner", "username": "review", "role": "user"})
    h._body = Mock(return_value=body)
    h._send = Mock(side_effect=lambda *a, **kw: a)
    h.product = Mock()
    h.capabilities = Mock()
    h.images = Mock()
    h.s3 = Mock()
    return h


def guest_probe(tool, allowed):
    with patch.dict(os.environ, {
        "AGENTONE_DATA_URL": "http://127.0.0.1:1",
        "AGENTONE_DATA_TOKEN": "test-only-placeholder",
        "AGENTONE_JOB_ID": "review-job", "AGENTONE_BOOTSTRAP_NO_MAIN": "1",
    }):
        spec = importlib.util.spec_from_file_location("review_guest", ROOT / "agentone/guest_bootstrap.py")
        g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(g)
    with tempfile.TemporaryDirectory(prefix="agentone-review-") as d:
        g.ROOT = g.DATA = pathlib.Path(d)
        g._inputs = set()
        sent = []

        def model(messages, tools, system):
            if any(x.get("role") == "assistant" for x in messages):
                return {"content": [{"type": "text", "text": "done"}]}
            if "子代理" in system:
                args = ({"name": "written.txt", "content": "review"}
                        if tool == "write_file" else {"code": "print(1)"})
                return {"content": [{"type": "tool_use", "id": "tool-1", "name": tool, "input": args}]}
            return {"content": [{"type": "tool_use", "id": "delegate-1", "name": "delegate",
                                 "input": {"agent": "researcher", "task": "review"}}]}

        def api(method, path, body=None, **kw):
            if path == "/api/runtime/tools/code":
                sent.append(body["invocation"])
                _tool_invocation_key("review-job", body["invocation"])
            return {}

        with patch.object(g, "model_call", model), patch.object(g, "api", api), \
                patch.object(g, "report_step", lambda *a: None), \
                patch.object(g, "save_checkpoint", lambda *a: None):
            g.standard_loop({"input": "review", "capabilities": {
                "tools": {"code": True}, "loop": {"mode": "supervisor", "subagents": [
                    {"name": "researcher", "tools": allowed, "max_steps": 2}]}}})
        return sent, bool(list(pathlib.Path(d).glob("subagents/*/written.txt")))


invocations, _ = guest_probe("code_run", ["code_run"])
RESULTS["subagent_code_invocation_rejected_by_api_contract"] = invocations == [{"subagent": "researcher"}]
_, wrote = guest_probe("write_file", ["read_file"])
RESULTS["read_only_subagent_executes_unadvertised_write_file"] = wrote

h = handler("", {})
h.ledger = Mock()
h.product.finish_turn.side_effect = RuntimeError("injected DB failure")
h.ledger.cancel_job.side_effect = RuntimeError("injected DB failure")
h._fail_turn_after_approval({"id": "turn", "owner_id": "owner"}, "job", "REJECTED")
RESULTS["approval_termination_swallows_both_state_write_failures"] = True

RESULTS["mcp_allowlist_443_also_allows_port_80"] = mcp_external._allowed("internal.example", 80, ("internal.example:443",))
with patch.object(config, "MCP_EGRESS_ALLOW", ()), \
        patch.object(mcp_external.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("100.64.0.1", 80))]):
    RESULTS["mcp_cgnat_address_passes_url_gate"] = mcp_external.validate_url("http://review.example/mcp") == "http://review.example/mcp"

request = urllib.request.Request("https://review.example/mcp", data=b"{}",
                                 headers={"Authorization": "Bearer test-only-placeholder"})
redirect = urllib.request.HTTPRedirectHandler().redirect_request(
    request, None, 302, "redirect", {}, "http://127.0.0.1:9999/private")
RESULTS["default_redirect_follows_private_target_and_copies_auth"] = (
    redirect.full_url == "http://127.0.0.1:9999/private"
    and redirect.get_header("Authorization") == "Bearer test-only-placeholder")

# External MCP execution uses the actual API route. The injected approval wait
# changes the turn to CANCELLED before returning APPROVED.
h = handler("/api/runtime/mcp", {"tool": "review.echo", "arguments": {}})
turn = {"id": "turn", "owner_id": "owner", "state": "RUNNING"}
session = {"id": "session", "agent_id": "agent"}
version = {"capabilities": {"mcp_external": [{"name": "review", "server_id": "server", "tools": ["echo"]}],
                            "approval": {"tools": {"mcp_external": True}}}}
h._principal = Mock(return_value={"kind": "workload"})
h._job_context = Mock(return_value=("job", turn, session, version))
h.product.create_tool_approval.return_value = {"id": "approval"}

def approved_after_cancel(*a, **kw):
    turn["state"] = "CANCELLED"
    return "APPROVED"

h.product.await_tool_approval.side_effect = approved_after_cancel
h.capabilities.mcp_external_call.return_value = {"result": "called"}
h.do_POST()
RESULTS["external_mcp_invoked_after_turn_cancelled_during_approval"] = (
    h.capabilities.mcp_external_call.call_count == 1 and h._job_context.call_count == 1)

# Actual external-call implementation ignores the deployment disable switch.
class DummyLedger:
    @contextlib.contextmanager
    def _tx(self):
        yield Mock()


store = CapabilityStore(DummyLedger())
row = {"id": "server", "name": "review", "state": "ACTIVE", "tools": [{"name": "echo"}],
       "url": "https://review.example/mcp", "timeout_seconds": 3, "auth_ciphertext": None}
with patch.object(store, "_mcp_row", return_value=row), \
        patch.object(config, "MCP_EXTERNAL_ENABLED", False), \
        patch.object(mcp_external, "call_tool", return_value={}) as call:
    store.mcp_external_call("owner", "server", "echo", {})
    RESULTS["external_mcp_disabled_switch_does_not_stop_existing_calls"] = call.call_count == 1

# Catalog digest authorization is not tied to the submitted repository/ref.
digest = "sha256:" + "a" * 64
h = handler("/api/agents/11111111-1111-1111-1111-111111111111/draft", {
    "mode": "byo_image", "runtime_kind": "container", "image_digest": digest,
    "image_ref": config.REGISTRY_HOST + "/agentone/another-owner/private:v1"})
h._agent = Mock(return_value={"id": "agent", "runtime_kind": "container"})
h.capabilities.normalize.return_value = {}
h.images.deployable_digest.return_value = {"runtime_kind": "container", "repository_id": "own-repo"}
with patch.object(config, "IMAGE_CATALOG_DEPLOY", True), patch.object(config, "BYO_IMAGE_ALLOW", ()):
    response = h.do_POST()
RESULTS["approved_digest_accepts_another_repository_ref"] = (
    response[0] == 200 and "another-owner/private" in h.product.save_draft.call_args.kwargs["image_ref"])

# A rejected knowledge upload has already created an unreferenced S3 object.
h = handler("/api/knowledge/bases/11111111-1111-1111-1111-111111111111/documents", {
    "name": "empty.txt", "content_b64": base64.b64encode(b" ").decode()})
h.capabilities.create_document_upload.side_effect = knowledge_parse.ParseError("no text")
response = h.do_POST()
RESULTS["invalid_knowledge_upload_writes_object_without_cleanup"] = (
    response[0] == 400 and h.s3.put.call_count == 1 and h.s3.delete.call_count == 0)

# The migrated default knowledge-base ID is not accepted by the detail route.
h = handler("/api/knowledge/bases/kb-default-11111111-1111-1111-1111-111111111111", {})
h._principal = Mock(return_value={"kind": "user", "user": h._user(), "tenant": "owner"})
response = h.do_GET()
RESULTS["legacy_default_knowledge_base_detail_returns_404"] = (
    response[0] == 404 and h.capabilities.get_base.call_count == 0)

# A skill package version is committed before its first object write fails.
h = handler("/api/skills/package", {"name": "review", "instructions": "test", "files": [
    {"path": "readme.txt", "content_b64": base64.b64encode(b"test").decode()}]})
h.capabilities.create_skill_package.return_value = {"id": "skill", "version_id": "version"}
h.s3.put.side_effect = RuntimeError("injected S3 failure")
try:
    h.do_POST()
except RuntimeError:
    RESULTS["skill_version_created_before_object_storage_failure"] = h.capabilities.create_skill_package.call_count == 1

# The advertised 5 MiB uncompressed package bound is checked only after reading.
buffer = io.BytesIO()
with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
    archive.writestr("skill.json", json.dumps({"name": "review", "instructions": "test"}))
    archive.writestr("files/large.txt", b"x" * (6 * 1024 * 1024))
raw_zip = buffer.getvalue()
h = handler("/api/skills/import", {"content_b64": base64.b64encode(raw_zip).decode()})
read_sizes = []
original_read = zipfile.ZipFile.read

def tracked_read(self, name, *a, **kw):
    value = original_read(self, name, *a, **kw)
    read_sizes.append(len(value))
    return value

def package_check(*args):
    CapabilityStore._skill_files(args[-1])

h.capabilities.create_skill_package.side_effect = package_check
with patch.object(zipfile.ZipFile, "read", tracked_read):
    response = h.do_POST()
RESULTS["zip_uncompressed_limit_checked_after_full_read"] = (
    response[0] == 400 and max(read_sizes) == 6 * 1024 * 1024 and len(raw_zip) < 10000)

print(json.dumps({"observed_defects": RESULTS, "all_observed": all(RESULTS.values())}, indent=2))
assert all(RESULTS.values()), "Reviewed behavior changed; inspect each observation before reusing this evidence"
