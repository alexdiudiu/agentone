"""Data API scope: directory boundary, traversal, prefix listing."""
import os
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import workload_token as wt
from agentone.api import Handler, ProductError


def principal(agent="agent-1"):
    payload = wt.verify("k", wt.issue("k", "tenant", agent, "job"))
    return {"kind": "workload", "tenant": "tenant", "agent": agent,
            "prefixes": payload["p"], "resources": payload["r"],
            "payload": payload}


def scope(resource, raw, list_mode=False):
    h = object.__new__(Handler)
    return h._scope(principal(), resource, raw, list_mode=list_mode)


def test_similar_prefix_and_escape_are_rejected():
    assert scope("files", "agents/agent-1/x") == "agents/agent-1/x"
    assert scope("files", "agents/agent-1/sub/x") == "agents/agent-1/sub/x"
    assert scope("files", "agents/agent-1-other/x") is None
    assert scope("files", "agents/agent-10/x") is None
    assert scope("files", "agents/agent-1/../agent-2/x") is None
    assert scope("files", "agents/agent-1/%2e%2e/agent-2/x") is None
    assert scope("files", "agents/agent-1//x") is None
    assert scope("files", "/etc/passwd") is None


def test_object_keys_and_list_prefix_boundary():
    assert scope("objects", "agents/agent-1/x") == "agents/agent-1/x"
    assert scope("objects", "agents/agent-1/../agent-2/x") is None
    assert scope("objects", "agents/agent-10/x") is None
    assert scope("objects", "", list_mode=True) == "agents/agent-1/"
    assert scope("objects", "agents/agent-1", list_mode=True) == "agents/agent-1/"
    assert scope("objects", "agents/agent-10", list_mode=True) is None


def test_user_principal_keeps_full_tenant_scope():
    h = object.__new__(Handler)
    user = {"kind": "user", "tenant": "tenant", "user": {"id": "tenant"}}
    assert h._scope(user, "files", "any/dir/file") == "any/dir/file"


def test_completion_stages_binary_separately_and_reads_the_committed_reference():
    h = object.__new__(Handler)
    h.product, h.s3, h.files = Mock(), Mock(), Mock()
    turn = {"owner_id": "owner", "session_id": "session"}
    first = h._stage_completion_files(turn, {"report.bin": "AP8="})
    second = h._stage_completion_files(turn, {"report.bin": "AP8="})
    _, raw, first_key = first[0]
    _, _, second_key = second[0]
    assert raw == b"\x00\xff"
    assert first_key != second_key
    assert h.product.register_workspace_stage.call_count == 2
    h.product.register_workspace_stage.assert_any_call("owner", "session", first_key)
    h.product.register_workspace_stage.assert_any_call("owner", "session", second_key)
    h.product.commit_file.assert_not_called()
    h.files.write.assert_not_called()

    h._discard_completion_files(second)
    h.product.discard_workspace_stage.assert_called_once_with(second_key)
    h.s3.delete.assert_not_called()
    h.product.file_object_key.return_value = first_key
    h.s3.get.return_value = raw
    assert h._read_workspace("owner", "agent", "session", "report.bin", 1) == raw
    h.product.file_object_key.assert_called_once_with("owner", "session", "report.bin", 1)
    h.files.read.assert_not_called()


def test_workspace_mirror_writes_binary_bytes_without_decoding():
    h = object.__new__(Handler)
    h.files = Mock()
    h.files.write.return_value = "OK"
    h._workspace_path = Mock(return_value="workspace/path")
    h._write_workspace("owner", "agent", "session", "report.bin", b"\x00\xff")
    h.files.write.assert_called_once_with("owner", "workspace/path", b"\x00\xff")


def test_invalid_completion_batch_never_writes_the_first_file():
    h = object.__new__(Handler)
    h.s3 = Mock()
    with pytest.raises(ProductError, match="invalid file name"):
        h._stage_completion_files({"owner_id": "owner", "session_id": "session"},
                                  {"valid.txt": "eA==", "../invalid": "eA=="})
    h.s3.put.assert_not_called()


@pytest.mark.parametrize("job_kind,parent,app,user,status", [
    ("code_tool", "job", None, None, 200),
    ("code_tool", "other-job", None, None, 404),
    ("browser_tool", "job", None, None, 404),
    ("code_tool", "job", "other-app", None, 404),
    ("code_tool", "job", None, "other-user", 404),
])
def test_runtime_tool_result_scope(job_kind, parent, app, user, status):
    h = object.__new__(Handler)
    workload = principal()
    workload["resources"] = ["tools"]
    h._principal = Mock(return_value=workload)
    h._send = Mock()
    h.ledger = Mock()
    h.ledger.get.return_value = {
        "id": "abc", "tenant": "tenant", "kind": job_kind, "state": "SUCCEEDED", "attempts": 1,
        "payload": {"agent_id": "agent-1", "parent_job_id": parent,
                    "application_id": app, "end_user_id": user}}
    h.path = "/api/runtime/tools/code/abc"
    h.do_GET()
    assert h._send.call_args.args[0] == status


def test_widget_frame_policy_uses_only_configured_origin():
    import io
    import json

    h = object.__new__(Handler)
    h.path = "/apps/abc/widget"
    h.product = Mock()
    h.product.widget_origins.return_value = ["https://customer.example", "https://bad.example;script-src"]
    h.send_response = Mock()
    h.send_header = Mock()
    h.end_headers = Mock()
    h.wfile = io.BytesIO()
    h.do_GET()
    h.send_response.assert_called_once_with(200)
    headers = dict(call.args for call in h.send_header.call_args_list)
    assert "frame-ancestors https://customer.example;" in headers["Content-Security-Policy"]
    assert headers["Cache-Control"] == "no-store"
    from html import unescape
    rendered = h.wfile.getvalue().decode().split('data-widget-origins="', 1)[1].split('"', 1)[0]
    assert json.loads(unescape(rendered)) == ["https://customer.example"]


@pytest.mark.parametrize("enabled,path,artifact,expected", [
    (False, "/aa/files", True, 404),
    (True, "/bb/files", True, 404),
    (True, "/aa/files", True, 200),
    (True, "/aa/files/report.bin", False, 404),
    (True, "/aa/files/report.bin", True, 200),
    (True, "/aa/files/report.bin/versions/1", True, 404),
])
def test_browser_downloads_only_opted_in_artifacts_from_its_session(enabled, path, artifact, expected):
    h = object.__new__(Handler)
    h._endpoint_auth = Mock(return_value={"kind": "browser", "session_id": "aa",
        "id": "dd", "owner_id": "owner", "application_id": "app", "end_user_id": "alice"})
    h.command = "GET"
    h.path = "/v1/endpoints/dd/sessions" + path
    h._send = Mock()
    h._read_workspace = Mock(return_value=b"\x00\xff")
    h.product = Mock()
    h.product.deployment_runtime_config.return_value = {"protocols": ["http"]}
    h.product.get_endpoint_session.return_value = {
        "id": "aa", "deployment_id": "dd", "agent_id": "agent",
        "application_id": "app", "end_user_id": "alice"}
    h.product.get_ui_profile.return_value = {"state": "ACTIVE", "features": {"files": enabled}}
    h.product.file.return_value = {"artifact": artifact, "version": 3}
    h.product.list_files.return_value = [
        {"name": "report.bin", "bytes": 2, "artifact": True, "sha256": "private"},
        {"name": "input.bin", "bytes": 6, "artifact": False}]
    h._endpoint_get()
    assert h._send.call_args.args[0] == expected
    if expected == 200 and path.endswith("report.bin"):
        assert h._send.call_args.args[1:] == (b"\x00\xff", "application/octet-stream")
        h._read_workspace.assert_called_once_with(
            "owner", "agent", "aa", "report.bin", version=3,
            application_id="app", end_user_id="alice")
        assert h._download_filename == "report.bin"
    else:
        h._read_workspace.assert_not_called()
    if expected == 200 and path.endswith("/files"):
        assert h._send.call_args.args[1] == {"items": [{"name": "report.bin", "bytes": 2}]}


def test_browser_upload_requires_feature_and_bounded_payload():
    h = object.__new__(Handler)
    h.product, h.s3 = Mock(), Mock()
    h._send = Mock()
    dep = {"owner_id": "owner", "application_id": "app"}
    h.product.get_ui_profile.return_value = {"state": "ACTIVE", "features": {}}
    h._browser_upload(dep, {"id": "session"}, {"name": "probe.bin", "content_b64": "AA=="})
    h._send.assert_called_once_with(404, {"error": "upload unavailable"})
    h.product.register_workspace_stage.assert_not_called()
    h.s3.put.assert_not_called()


def test_endpoint_body_limit_is_checked_before_decoding_or_staging():
    h = object.__new__(Handler)
    h.product = Mock()
    h.product.deployment_runtime_config.return_value = {"protocols": ["http"]}
    h._endpoint_auth = Mock(return_value={"kind": "browser", "id": "dd"})
    h.command = "POST"
    h.path = "/v1/endpoints/dd/sessions/aa/files"
    h.headers = {"Content-Length": "1048577"}
    h._body = Mock()
    h._send = Mock()
    h._endpoint_post()
    h._send.assert_called_once_with(413, {"error": "request body exceeds limit"})
    h._body.assert_not_called()
    assert h.close_connection


def test_object_listing_follows_continuation_and_rejects_repeated_tokens():
    from agentone.storage import S3
    namespace = 'xmlns="http://s3.amazonaws.com/doc/2006-03-01/"'
    first = ('<ListBucketResult ' + namespace + '><IsTruncated>true</IsTruncated>'
             '<NextContinuationToken>next</NextContinuationToken>'
             '<Contents><Key>one</Key></Contents></ListBucketResult>').encode()
    final = ('<ListBucketResult ' + namespace + '><IsTruncated>false</IsTruncated>'
             '<Contents><Key>two</Key></Contents></ListBucketResult>').encode()
    storage = S3(endpoint="http://fixture.test", access="fixture", secret="fixture")
    storage._request = Mock(side_effect=[(200, first), (200, final)])
    assert storage.list("bucket", "owner/") == ["one", "two"]
    assert storage._request.call_args.kwargs["query"]["continuation-token"] == "next"
    storage._request = Mock(side_effect=[(200, first), (200, first)])
    with pytest.raises(RuntimeError, match="continuation invalid"):
        storage.list("bucket")
