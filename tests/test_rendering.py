"""只在临时 data 中模拟多次启动；不加载真实网页、不进入系统托盘。"""

import os
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QLockFile

from utatomo import app, rendering, __version__
from utatomo.client_launcher import ClientSettings
from utatomo.profile import read_map, write_map, apply_pending, probe_writable


class RenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.state = self.data / "runtime-state.json"
        flags = patch.object(rendering, "ORIGINAL_FLAGS", None)
        flags.start()
        self.addCleanup(flags.stop)

    def session(self, *args):
        return rendering.RenderSession(self.data, args)

    def test_modes_and_vsync(self):
        for mode in rendering.MODES:
            for vsync in (False, True):
                info, flags = rendering.decide(mode, [], vsync=vsync)
                self.assertEqual(info["effectiveRenderMode"], "standard" if mode == "auto" else mode)
                self.assertEqual("--disable-gpu" in flags.split(), mode == "software")
                self.assertEqual("--disable-gpu-rasterization" in flags.split(), mode == "compat")
                self.assertEqual("--disable-frame-rate-limit" in flags.split(), not vsync and mode != "software")
                self.assertEqual(info["unlimited"], "--disable-frame-rate-limit" in flags.split())

    def test_exact_tokens_and_precedence(self):
        raw = r'--other="D:\My Path\--disable-gpu" --enable-features="A,B" --disable-gpu-rasterization'
        info, flags = rendering.decide("auto", ["--render-mode=software"], flags=raw)
        self.assertTrue(flags.startswith(raw))
        self.assertEqual(info["renderSource"], "environment")
        self.assertEqual(info["effectiveRenderMode"], "compat")
        self.assertNotIn("--disable-gpu", flags.split())
        self.assertNotIn("FluentScrollbar", flags)
        info, flags = rendering.decide("standard", ["--render-mode=compat"], flags="--disable-gpu")
        self.assertFalse(info["unlimited"])
        self.assertNotIn("--disable-gpu-rasterization", flags)
        info, flags = rendering.decide("software", [], flags="--enable-gpu-rasterization --disable-frame-rate-limit")
        self.assertEqual(info["effectiveRenderMode"], "standard")
        self.assertEqual(flags.count("--disable-frame-rate-limit"), 1)
        self.assertNotIn("--disable-gpu", flags)
        info, flags = rendering.decide("auto", ["--render-mode=software"], flags="--disable-gpu-sandbox")
        self.assertEqual(info["renderSource"], "commandLine")
        self.assertIn("--disable-gpu", flags.split())
        with self.assertRaises(ValueError):
            self.session("--render-mode=unsafe")

    def test_child_env_preserves_absent_empty_and_quoted_flags(self):
        for original in (None, "", '--other="two words"'):
            with patch.object(rendering, "ORIGINAL_FLAGS", original), patch.dict(os.environ, {"TEST_OTHER": "kept"}):
                self.session("--render-mode=compat").install()
                child = rendering.clean_child_env()
                self.assertEqual(child.get(rendering.FLAGS), original)
                self.assertEqual(child["TEST_OTHER"], "kept")
                self.assertIn("--disable-gpu-rasterization", os.environ[rendering.FLAGS])

    def test_only_second_unstable_exit_falls_back_then_recovers(self):
        self.assertIsNone(self.session().info["crashNotice"])
        second = self.session()
        self.assertEqual(second.state["unexpectedExits"], 1)
        self.assertEqual(second.info["effectiveRenderMode"], "standard")
        self.assertTrue(second.info["crashNotice"]["dismissible"])
        second.running()
        third = self.session()
        self.assertTrue(third.state["autoFallback"])
        self.assertEqual(third.info["renderMode"], "auto")
        self.assertEqual(third.info["effectiveRenderMode"], "compat")
        third.stable()
        self.assertEqual(third.state["unexpectedExits"], 2)
        third.running()
        third.stable()
        self.assertEqual(read_map(self.state)["unexpectedExits"], 0)
        self.assertFalse(self.session().state["autoFallback"])

    def test_repeated_renderer_failure_and_explicit_mode(self):
        s = self.session()
        s.renderer_failed()
        s.renderer_failed()
        self.assertTrue(self.session().state["autoFallback"])
        s = self.session("--render-mode=standard")
        self.assertEqual(s.info["effectiveRenderMode"], "standard")
        s.clean()
        self.assertEqual(read_map(self.state)["phase"], "clean")
        self.assertEqual(self.session().state["unexpectedExits"], 0)

    def test_smoke_second_instance_and_preflight_never_touch_state(self):
        self.session().running()
        before = self.state.read_bytes()
        rendering.RenderSession(self.data, [], smoke=True).clean()
        with patch.object(app, "DATA", self.data), patch.object(app, "startup_warning") as warn:
            with patch.object(app, "acquire_lock", return_value=False):
                self.assertEqual(app.main(), 1)
                self.assertIn("托盘", warn.call_args.args[0])
            with patch.object(app, "probe_writable", side_effect=PermissionError), patch.object(app, "os") as system:
                app.main()
                system._exit.assert_called_once_with(1)
                self.assertTrue(warn.call_args.kwargs["directory"])
        self.assertEqual(self.state.read_bytes(), before)

    def test_clean_handoffs_and_version_change(self):
        for args in ((), ("--updated", ".utatomo-update-a"), ("--wait-for-lock", "--render-mode=compat")):
            session = self.session(*args)
            session.running()
            session.clean()
            self.assertEqual(read_map(self.state)["unexpectedExits"], 0)
        write_map(self.state, dict(version="other", phase="starting", unexpectedExits=8))
        self.assertIsNone(self.session().info["crashNotice"])

    def test_interleaved_client_render_and_future_preferences(self):
        pref = self.data / "settings.json"
        write_map(pref, {"exportDir": "kept"})
        (self.data / "cloudmusic.exe").touch()
        with patch("utatomo.client_launcher.detect_client", return_value=None):
            settings = ClientSettings(self.data)
        session = self.session()
        session.save("compat")
        settings.save(str(self.data))
        self.assertEqual(read_map(pref)["renderMode"], "compat")
        session.save("auto")
        self.assertEqual(read_map(pref)["exportDir"], "kept")
        self.assertEqual(read_map(pref)["cloudMusicDirectory"], str(self.data.resolve()))

    def test_corrupt_archive_but_io_errors_and_restore_are_strict(self):
        for text in ("{", "[]"):
            path = self.data / "settings.json"
            path.write_text(text)
            with self.assertRaises(ValueError):
                read_map(path)
            with self.assertLogs("utatomo.profile", level="WARNING"):
                self.assertEqual(read_map(path, recover=True), {})
            self.assertIn(text, [f.read_text() for f in self.data.glob("*.corrupt-*")])
        write_map(path, {"ok": True})
        with patch.object(Path, "read_text", side_effect=PermissionError), self.assertRaises(PermissionError):
            read_map(path, recover=True)
        root = self.data / "pending-restore"
        root.mkdir()
        write_map(root / "manifest.json", {"display": {}})
        (root / "settings.json").write_text("{")
        with self.assertRaises(ValueError):
            apply_pending(self.data)
        self.assertEqual(read_map(path), {"ok": True})

    def test_directory_probe_leaves_no_files_even_if_replace_denied(self):
        probe_writable(self.data)
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            probe_writable(self.data)
        self.assertEqual(list(self.data.iterdir()), [])

    def test_stale_lock_requires_local_dead_pid_or_mismatched_identity(self):
        for host, owner, stale in [(socket.gethostname(), "python", False), ("another-host", "other", False),
                                   (socket.gethostname(), "other", True)]:
            lock = Mock()
            lock.tryLock.side_effect = [False, True]
            lock.error.return_value = QLockFile.LockError.LockFailedError
            lock.getLockInfo.return_value = (42, host, owner)
            with patch.object(app.psutil, "Process") as process:
                process.return_value.name.return_value = "python.exe"
                self.assertEqual(app.acquire_lock(lock), stale)
            lock.setStaleLockTime.assert_called_once_with(0)
            self.assertEqual(lock.removeStaleLockFile.called, stale)
        lock.error.return_value = QLockFile.LockError.PermissionError
        lock.tryLock.side_effect = [False]
        with self.assertRaises(PermissionError):
            app.acquire_lock(lock)

    def test_update_receipt_only_from_handshake_and_matching_version(self):
        job = self.data / ".utatomo-update-abc"
        job.mkdir()
        ack = job / "started"
        b = SimpleNamespace(ready=False, closing=False, mode="cloud", metadata={}, cloud_state={},
                            client_settings=SimpleNamespace(confirmed=True), lines=[], client_busy=False,
                            portable=Mock(), update_started=True, send=Mock(), _send_versions=Mock(),
                            _send_library=Mock(), _send_client_settings=Mock())
        with patch.object(app, "WRITABLE_ROOT", self.data), patch.object(app, "DATA", self.data), \
                patch.object(app.sys, "argv", ["app", "--updated", job.name]), \
                patch.object(app.QFontDatabase, "families", return_value=[]):
            (job / "version").write_text("wrong")
            app.Bridge.initialize(b)
            self.assertFalse(ack.exists())
            (job / "version").write_text(__version__)
            self.assertEqual(app.update_receipt(), ack)
            self.assertFalse(ack.exists())
            app.Bridge.initialize(b)
            self.assertEqual(ack.read_text(), __version__)

    def test_renderer_recovery_limited_and_never_when_closing(self):
        b = Mock(closing=False, ready=True)
        page = Mock()
        with patch.object(app, "QTimer") as timer:
            recovery = app.PageRecovery(b, page, Mock(), Mock(), False)
            recovery.failed = Mock()
            recovery.terminated(page.RenderProcessTerminationStatus.NormalTerminationStatus, 0)
            for _ in range(3):
                recovery.terminated("crashed", 1)
            self.assertFalse(b.ready)
            self.assertEqual(timer.singleShot.call_count, 2)
            recovery.failed.assert_called_once_with("renderer")
            b.closing = True
            recovery.terminated("crashed", 1)
            self.assertEqual(b.render_session.renderer_failed.call_count, 3)
            recovery.ready()
            b.render_session.running.assert_called_once()
            recovery.stable.start.assert_called_with(30000)

    def test_restart_preserves_extra_args_and_does_not_quit_on_failure(self):
        b = SimpleNamespace(closing=False, restart_child=None)
        args = ["main.py", "--updated", ".utatomo-update-a", "--render-mode=software", "--extra"]
        with patch.object(app.sys, "argv", args), patch.object(app, "start_independent") as start, \
                patch.object(app.QApplication, "exit") as quit_app:
            start.side_effect = PermissionError
            with self.assertRaises(PermissionError):
                app.Bridge._restart(b, "compat")
            quit_app.assert_not_called()
            start.side_effect = None
            start.return_value.poll.return_value = None
            app.Bridge._restart(b, "compat")
            child = start.call_args.args[0]
            self.assertEqual(child[-5:], ["--updated", ".utatomo-update-a", "--extra", "--render-mode=compat", "--wait-for-lock"])
            quit_app.assert_called_once_with(0)

    def test_handshake_watchdog_native_retry_and_smoke_exclusion(self):
        b = Mock(closing=False, ready=False)
        with patch.object(app, "QTimer") as timer, patch.object(app, "QMessageBox") as message:
            recovery = app.PageRecovery(b, Mock(), Mock(), Mock(), False)
            recovery.timeout.start.assert_called_with(15000)
            box = message.return_value
            restart, logs, exit_button = Mock(), Mock(), Mock()
            box.addButton.side_effect = [restart, logs, exit_button]
            box.clickedButton.return_value = restart
            recovery.loaded(False)
            timer.singleShot.call_args.args[1]()
            b._restart.assert_called_once_with("compat")
            recovery.smoke = True
            recovery.failed("handshake")
            self.assertEqual(message.call_count, 1)
            recovery.smoke, b.ready = False, True
            recovery.failed("handshake")
            self.assertEqual(message.call_count, 1)

    def test_recovery_shutdown_detaches_before_page_then_profile(self):
        b = Mock(closing=True)
        page, profile, channel = Mock(), Mock(), Mock()
        with patch.object(app, "QTimer"), patch.object(app.shiboken6, "delete") as delete:
            recovery = app.PageRecovery(b, page, profile, channel, False)
            recovery.close()
            page.setWebChannel.assert_called_once_with(None)
            channel.deregisterObject.assert_called_once_with(b)
            self.assertEqual([c.args[0] for c in delete.call_args_list], [page, profile])
