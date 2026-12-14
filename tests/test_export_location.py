"""真实原子写入 + 隔离的选择框，验证目录偏好只跟随成功提交的歌词文件。"""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from utatomo import app
from utatomo.profile import read_map, update_settings


class ExportLocationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(app, "DATA", root / "data"))
        self.enterContext(patch.object(app, "WRITABLE_ROOT", root))
        self.picker = self.enterContext(patch.object(app.QFileDialog, "getSaveFileName"))
        self.path = app.DATA / "settings.json"
        self.before = update_settings(self.path, renderMode="compat", cloudMusicDirectory="示例")
        self.audio = root / "音频" / "练习.wav"
        self.audio.parent.mkdir()
        self.output = root / "收藏" / "曲名.txt"
        self.output.parent.mkdir()
        self.bridge = SimpleNamespace(mode="local", audio_path=self.audio, window=None, send=Mock())
        self.bridge._export_location = lambda: app.Bridge._export_location(self.bridge)

    def save(self, path):
        self.picker.return_value = (str(path), "")
        app.Bridge._save_export(self.bridge, ("txt", "原名-练唱谱", b"sample"))
        return Path(self.picker.call_args.args[2])

    def test_commit_remember_cancel_reset(self):
        self.assertEqual(self.save(self.output), self.audio.parent / "原名-练唱谱.txt")
        self.assertEqual(self.output.read_bytes(), b"sample")
        self.assertEqual(read_map(self.path), dict(self.before, exportDir=str(self.output.parent)))
        self.assertEqual(self.save(""), self.output.parent / "原名-练唱谱.txt")
        self.bridge.send.assert_called_with("exportCancelled", {})
        self.assertEqual(read_map(self.path)["exportDir"], str(self.output.parent))
        app.Bridge._action(self.bridge, "resetExportDir", None)
        self.assertEqual(read_map(self.path), dict(self.before, exportDir=""))
        self.bridge.send.assert_called_with("exportLocation", dict(exportDir=str(self.audio.parent), hasExportDir=False))

    def test_missing_directory_falls_back_and_failed_write_does_not_remember(self):
        previous = update_settings(self.path, exportDir=str(self.output.parent / "已移走"))
        self.assertEqual(self.save(self.output.parent / "不存在" / "x.txt").parent, self.audio.parent)
        self.assertEqual(self.bridge.send.call_args.args[0], "error")
        self.assertEqual(read_map(self.path), previous)
        self.bridge.mode = "cloud"
        self.assertEqual(self.save("").parent, app.WRITABLE_ROOT)

    def test_settings_error_does_not_undo_successful_export(self):
        with patch.object(app, "update_settings", side_effect=PermissionError), self.assertLogs(app.LOG):
            self.save(self.output)
        self.assertEqual(self.output.read_bytes(), b"sample")
        event, data = self.bridge.send.call_args.args
        self.assertEqual(event, "exportSaved")
        self.assertIn("warning", data)

    def test_local_practice_retains_selected_score_credit_after_player_reset(self):
        self.audio.touch()
        credit = ("手选歌词", "演唱者", 4500)
        self.bridge.__dict__.update(
            cloud_state={"localAudio": str(self.audio)}, lines=[{"text": "歌"}],
            metadata={"title": "音频标题"}, generation=1, player=Mock(), selected_version="",
            _reading_scope=Mock(return_value="local"), lyric_credit=credit,
            _open_audio=lambda _: setattr(self.bridge, "lyric_credit", ("练唱谱", "", 0)),
        )
        app.Bridge._action(self.bridge, "practice", None)
        self.assertEqual(self.bridge.lyric_credit, credit)
        self.assertEqual(self.bridge.metadata["title"], "音频标题")
        self.assertEqual(self.bridge.lyric_info["source"], "客户端本地音频")
