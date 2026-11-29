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
