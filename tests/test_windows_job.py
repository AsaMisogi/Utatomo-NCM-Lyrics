"""不把单元测试进程加入 Job；验证句柄、独立启动参数和更新交接的失败路径。"""

import ctypes
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from utatomo import portable_updates, windows_job as job, rendering, __version__
from utatomo.client_launcher import client_version, launch_client


@unittest.skipUnless(sys.platform == "win32", "Windows Job Object")
class JobTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(job, "_job", None))
        self.api = self.enterContext(patch.object(job, "_kernel")).return_value
        self.api.CreateJobObjectW.return_value = 123
        self.api.GetCurrentProcess.return_value = 234

    def test_anonymous_job_keeps_noninheritable_handle_until_process_exit(self):
        job.install_job()
        self.api.CreateJobObjectW.assert_called_once_with(None, None)
        handle, kind, info, size = self.api.SetInformationJobObject.call_args.args
        self.assertEqual((handle, kind, size), (123, 9, ctypes.sizeof(job._ExtendedLimits)))
        self.assertEqual(info._obj.BasicLimitInformation.LimitFlags, 0x2800)
        self.api.AssignProcessToJobObject.assert_called_once_with(123, 234)
        self.api.CloseHandle.assert_not_called()
        self.assertEqual(job._job, 123)

    def test_assignment_denied_closes_job_and_does_not_block_start(self):
        self.api.AssignProcessToJobObject.return_value = 0
        with self.assertLogs("utatomo.windows_job", "WARNING"):
            job.install_job()
        self.api.CloseHandle.assert_called_once_with(123)
        self.assertIsNone(job._job)

    def test_breakaway_failure_never_starts_inside_owned_job(self):
        job.install_job()
        with patch.object(job.subprocess, "Popen", side_effect=ctypes.WinError(5)) as popen:
            with self.assertRaises(PermissionError):
                job.start_independent(["fixture"], cwd=".")
            self.assertEqual(popen.call_count, 1)

    def test_host_only_job_retries_once_and_keeps_flags(self):
        with patch.object(job, "_in_job", return_value=True), \
                patch.object(job.subprocess, "Popen", side_effect=[ctypes.WinError(5), Mock()]) as popen:
            job.start_independent(["fixture"], cwd=".", creationflags=8, restart=True)
            self.assertEqual([c.kwargs["creationflags"] for c in popen.call_args_list],
                             [job.CREATE_BREAKAWAY_FROM_JOB | 8, 8])
            self.assertEqual(popen.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")

    def test_real_client_launch_call_site_uses_clean_environment(self):
        job.install_job()
        with tempfile.TemporaryDirectory() as root, patch("utatomo.client_launcher.matching_processes", return_value=[]), \
                patch.object(job.subprocess, "Popen") as popen, patch.object(rendering, "ORIGINAL_FLAGS", "--original"):
            (Path(root) / "cloudmusic.exe").touch()
            launch_client(root)
            self.assertEqual(popen.call_args.kwargs["creationflags"], job.CREATE_BREAKAWAY_FROM_JOB)
            self.assertEqual(popen.call_args.kwargs["env"][rendering.FLAGS], "--original")
            self.assertEqual(client_version(root), "")

    def test_helper_must_start_before_quit(self):
        job.install_job()
        with tempfile.TemporaryDirectory() as root, patch.object(job.subprocess, "Popen") as popen, \
                patch.object(portable_updates.QCoreApplication, "quit") as quit_app:
            updater = SimpleNamespace(phase="ready", job=Path(root), _check_root=Mock(), report=Mock())
            popen.side_effect = ctypes.WinError(5)
            with self.assertRaisesRegex(ValueError, "保持运行"):
                portable_updates.PortableUpdates.restart(updater)
            quit_app.assert_not_called()
            self.assertEqual(updater.phase, "ready")
            popen.side_effect = None
            popen.return_value.poll.return_value = None
            portable_updates.PortableUpdates.restart(updater)
            self.assertEqual(popen.call_args.kwargs["creationflags"],
                             job.CREATE_BREAKAWAY_FROM_JOB | job.subprocess.CREATE_NO_WINDOW)
            quit_app.assert_called_once()
            self.assertIsNone(updater.job)

    def test_root_permission_checked_independently(self):
        updater = SimpleNamespace(root=Path("fixture"))
        with patch.object(portable_updates, "probe_writable", side_effect=PermissionError):
            with self.assertRaisesRegex(ValueError, "安装目录不可写"):
                portable_updates.PortableUpdates._check_root(updater)

    def test_windows_version_resource_in_memory_without_build(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "Utatomo.spec").read_text(encoding="utf8")
        scope = {"SPECPATH": str(root)}
        exec(compile(source.split("datas =")[0], "Utatomo.spec", "exec"), scope)
        raw = scope["version_resource"].toRaw()
        for field in (__version__ + ".0", "Utatomo.exe", "咏伴 · 歌词练唱助手", "ASOGI"):
            self.assertIn(field.encode("utf-16le"), raw)
        self.assertIn("version=version_resource", source)
