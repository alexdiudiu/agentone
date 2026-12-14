"""Compatibility mirrors share one CephFS helper pod."""
import base64
import unittest
from unittest.mock import Mock

from agentone.api import Handler
from agentone.files import FileWorkspace


class FileWorkspaceTests(unittest.TestCase):
    def test_current_and_versioned_copies_use_one_helper(self):
        files = object.__new__(FileWorkspace)
        files._run = Mock(return_value="OK")
        handler = object.__new__(Handler)
        handler.files = files
        raw = b"\x00\xff"

        handler._write_workspace("user", "agent", "session", "report.bin", raw,
                                 version=3, application_id="app", end_user_id="end")

        files._run.assert_called_once()
        owner, command = files._run.call_args.args
        self.assertEqual(owner, "user")
        prefix = "/files/apps/app/users/end/agents/agent/sessions/session"
        self.assertIn(prefix + "/report.bin", command)
        self.assertIn(prefix + "/versions/3/report.bin", command)
        self.assertEqual(base64.b64decode(files._run.call_args.kwargs["env"]["CONTENT"]), raw)

    def test_validates_all_copy_paths_before_launching_helper(self):
        files = object.__new__(FileWorkspace)
        files._run = Mock()

        with self.assertRaises(ValueError):
            files.write_copies("user", ("valid.txt", "../invalid.txt"), b"test")

        files._run.assert_not_called()
