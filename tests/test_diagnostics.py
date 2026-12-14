import json
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from utatomo import diagnostics as diag


class DiagnosticsTests(unittest.TestCase):
    def test_crash_log_rotates_and_hooks_restore(self):
        original = (sys.excepthook, threading.excepthook)
        with tempfile.TemporaryDirectory() as root, patch.object(diag, "CRASH_LIMIT", 3), \
                patch.object(diag, "faulthandler") as fault, patch.object(diag, "qInstallMessageHandler") as handler:
            path = Path(root) / "crash.log"
            path.write_bytes(b"too big")
            hooks = diag.Hooks(path.parent)
            try:
                self.assertEqual(path.stat().st_size, 0)
                self.assertEqual((path.parent / "crash.log.1").read_bytes(), b"too big")
                self.assertIs(sys.excepthook, diag._uncaught)
                self.assertIs(threading.excepthook, diag._thread_error)
                fault.enable.assert_called_once_with(hooks.stream, all_threads=True)
                with self.assertLogs(diag.LOG, "ERROR"):
                    sys.excepthook(ValueError, ValueError("fixture"), None)
                    threading.excepthook(SimpleNamespace(exc_type=ValueError, exc_value=ValueError(), exc_traceback=None))
            finally:
                hooks.close()
                hooks.close()
            self.assertTrue(hooks.stream.closed)
            self.assertEqual((sys.excepthook, threading.excepthook), original)
            fault.disable.assert_called_once()
            handler.assert_called_with(handler.return_value)

    def test_qt_logging_recursion_guard_releases_after_each_message(self):
        def message():
            diag._qt_message(diag.QtMsgType.QtWarningMsg, None, "fixture")
        with patch.object(diag.LOG, "log", side_effect=lambda *_: message()) as log:
            message()
            message()
            self.assertEqual(log.call_count, 2)

    def test_export_does_not_include_raw_errors_titles_accounts_or_urls(self):
        secret = r"C:\Users\secret\私人歌曲 https://example.org/account?user=secret"
        with self.assertLogs(diag.LOG, "ERROR") as logs:
            diag.js_error(dict(name=secret, message=secret, line=21))
        self.assertNotIn(secret, str(logs.output))
        report = diag.report(dict(flags=secret, renderMode="auto", renderSource=secret, unlimited=True),
                             dict(title=secret, artist=secret, url=secret, adapter=secret, transport="client",
                                  account=secret, canSeek=True, connection_id=2), "2.10.13.202675")
        data = json.dumps(report, ensure_ascii=False)
        for text in ("secret", "example.org", "私人歌曲", "Users"):
            self.assertNotIn(text, data)
        self.assertEqual(report["client"]["version"], "2.10.13.202675")
        self.assertEqual(report["recentErrors"][-1]["code"], 21)
        self.assertTrue(report["client"]["canSeek"])
