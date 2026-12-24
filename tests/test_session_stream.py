"""Session SSE cursor and revocation regressions without a live service."""
import io
import unittest
from unittest import mock

from agentone.api import Handler


class SessionStreamTests(unittest.TestCase):
    def handler(self):
        handler = Handler.__new__(Handler)
        handler.path = "/v1/endpoints/endpoint/sessions/session/events"
        handler.headers = {"Last-Event-ID": "40"}
        handler.wfile = io.BytesIO()
        handler.connection = mock.Mock()
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()
        handler._send = mock.Mock()
        handler.product = mock.Mock()
        handler.product.get_endpoint_session.return_value = {"id": "session"}
        return handler

    def test_replay_cursor_and_revocation_close_the_subscription(self):
        handler = self.handler()
        principal = {"kind": "application", "id": "endpoint", "owner_id": "owner",
                     "application_id": "app", "end_user_id": "alice"}
        handler._endpoint_auth = mock.Mock(side_effect=[principal, None])
        handler.product.session_events.return_value = [
            {"id": 41, "turn_id": "turn", "stage": "model_text_delta", "text": "hello"},
        ]
        with mock.patch("agentone.api.time.sleep"), mock.patch(
                "agentone.api.time.monotonic", return_value=0):
            handler._session_event_stream(principal, {"id": "session"})
        handler.product.session_events.assert_called_once_with("owner", "session", 40)
        output = handler.wfile.getvalue().decode()
        self.assertIn("id: 41\nevent: execution", output)
        self.assertIn("event: revoked", output)
        self.assertTrue(handler.close_connection)
        handler.connection.settimeout.assert_any_call(None)

    def test_invalid_cursor_is_rejected_before_stream_headers(self):
        for value in ("-1", "abc", "9223372036854775808"):
            with self.subTest(value=value):
                handler = self.handler()
                handler.headers["Last-Event-ID"] = value
                handler._session_event_stream({}, {})
                handler._send.assert_called_once_with(400, {"error": "invalid event cursor"})
                handler.send_response.assert_not_called()

    def test_feature_disabled_requests_polling_without_expiring_access(self):
        handler = self.handler()
        principal = {"kind": "browser", "id": "endpoint", "owner_id": "owner",
                     "application_id": "app", "end_user_id": "alice"}
        handler._endpoint_auth = mock.Mock(return_value=principal)
        handler.product.get_ui_profile.return_value = {
            "state": "ACTIVE", "features": {"streaming": False}}
        with mock.patch("agentone.api.time.monotonic", return_value=0):
            handler._session_event_stream(principal, {"id": "session"})
        handler.product.session_events.assert_not_called()
        self.assertIn(b"event: polling", handler.wfile.getvalue())
        self.assertNotIn(b"event: revoked", handler.wfile.getvalue())

    def test_changed_user_cannot_receive_an_existing_subscription(self):
        handler = self.handler()
        handler._endpoint_auth = mock.Mock(return_value={
            "id": "endpoint", "owner_id": "owner",
            "application_id": "app", "end_user_id": "bob",
        })
        with mock.patch("agentone.api.time.monotonic", return_value=0):
            handler._session_event_stream(
                {"kind": "application", "id": "endpoint", "owner_id": "owner",
                 "application_id": "app", "end_user_id": "alice"}, {"id": "session"})
        handler.product.session_events.assert_not_called()
        self.assertIn(b"event: revoked", handler.wfile.getvalue())

    def test_protocol_result_reads_enforce_endpoint_and_end_user_scope(self):
        principal = {"kind": "application", "id": "endpoint", "owner_id": "owner",
                     "application_id": "app", "end_user_id": "alice"}
        for protocol, payload in (
            ("mcp", {"method": "tools/call", "params": {
                "name": "agent_chat_result", "arguments": {"turn_id": "abcd"}}}),
            ("a2a", {"method": "tasks/get", "params": {"id": "abcd"}}),
        ):
            with self.subTest(protocol=protocol):
                handler = self.handler()
                handler._endpoint_protocols = mock.Mock(return_value=[protocol])
                handler._body = mock.Mock(return_value=dict(payload, id=1))
                handler.product.get_turn.return_value = {
                    "id": "abcd", "session_id": "session", "state": "SUCCEEDED",
                    "assistant_message": "expected result"}
                handle = getattr(handler, "_endpoint_" + protocol)
                for session in (None, {"id": "session", "deployment_id": "other"}):
                    handler.product.get_endpoint_session.return_value = session
                    handle(principal)
                    self.assertEqual(handler._send.call_args.args[1]["error"]["code"], -32602)
                handler.product.get_endpoint_session.return_value = {
                    "id": "session", "deployment_id": "endpoint"}
                handle(principal)
                self.assertIn("expected result", str(handler._send.call_args.args[1]["result"]))
                handler.product.get_endpoint_session.assert_called_with(
                    "owner", "session", "app", "alice")

    def test_a2a_stream_emits_task_artifact_and_terminal_status(self):
        handler = self.handler()
        principal = {"id": "endpoint", "owner_id": "owner", "application_id": "app",
                     "end_user_id": "alice", "credential_id": "credential"}
        handler._endpoint_auth = mock.Mock(return_value=principal)
        submitted = {"id": "abcd", "state": "QUEUED"}
        handler.product.get_turn.side_effect = [
            {"id": "abcd", "state": "RUNNING"},
            {"id": "abcd", "state": "SUCCEEDED", "assistant_message": "answer"},
        ]
        with mock.patch("agentone.api.time.sleep"):
            handler._a2a_turn_stream(principal, {"id": "session"}, submitted, "rpc")
        import json
        results = [json.loads(line[6:])["result"] for line in
                   handler.wfile.getvalue().decode().splitlines() if line.startswith("data: ")]
        self.assertEqual([item["kind"] for item in results],
                         ["task", "status-update", "artifact-update", "status-update"])
        self.assertEqual(results[2]["artifact"]["parts"][0]["text"], "answer")
        self.assertTrue(results[-1]["final"])
        self.assertEqual(results[-1]["status"]["state"], "completed")

    def test_mcp_stream_stops_before_reading_revoked_turn(self):
        handler = self.handler()
        principal = {"id": "endpoint", "owner_id": "owner", "application_id": "app",
                     "end_user_id": "alice", "credential_id": "credential"}
        handler._endpoint_auth = mock.Mock(side_effect=[principal, None])
        handler.product.get_turn.return_value = {"id": "abcd", "state": "RUNNING"}
        with mock.patch("agentone.api.time.sleep"):
            handler._mcp_turn_stream(principal, {"id": "session"},
                                     {"id": "abcd", "state": "QUEUED"}, "rpc", 1)
        handler.product.get_turn.assert_called_once_with("abcd")
        self.assertIn(b"notifications/progress", handler.wfile.getvalue())
        self.assertIn(b"access revoked", handler.wfile.getvalue())

    def test_mcp_get_route_leaves_http_workspace_file_named_mcp_available(self):
        handler = self.handler()
        handler.path = "/v1/endpoints/abcd/mcp"
        handler._endpoint_http = mock.Mock()
        handler.do_GET()
        handler._endpoint_http.assert_called_once_with(handler._endpoint_mcp_get, "mcp")
        handler._endpoint_http.reset_mock()
        handler.path = "/v1/endpoints/abcd/sessions/abcd/files/mcp"
        handler.do_GET()
        handler._endpoint_http.assert_called_once_with(handler._endpoint_get)
