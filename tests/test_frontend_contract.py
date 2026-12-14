"""从实际 HTML 入口核对资源、控件和原生备份，不依赖浏览器或用户资料。"""

import re
import tempfile
import unittest
from collections import Counter
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path

from utatomo.library import LibraryStore
from utatomo.profile import apply_pending, export_backup, read_map, stage_backup, update_settings

WEB = Path(__file__).resolve().parents[1] / "web"


class Entry(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.resources, self.controls = [], [], {}
        self.feed((WEB / "index.html").read_text(encoding="utf8"))

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if key := attributes.get("id"):
            self.ids.append(key)
            self.controls[key] = attributes
        if tag in ("script", "link", "img"):
            url = attributes.get("src") or attributes.get("href")
            if url and not url.startswith("qrc:"):
                self.resources.append(url)


class FrontendContractTests(unittest.TestCase):
    def test_local_assets_and_control_references(self):
        page = Entry()
        self.assertFalse([key for key, n in Counter(page.ids).items() if n > 1])
        for asset in page.resources + ["kanji-data.js", "asako.webp", "asako-still.webp"]:
            self.assertGreater((WEB / asset).stat().st_size, 0, asset)
            if asset.endswith(".js") and asset != "kanji-data.js":
                script = (WEB / asset).read_text(encoding="utf8")
                references = set(re.findall(r"""\$\(["']([\w-]+)["']\)""", script))
                self.assertFalse(references.difference(page.ids), asset)
        self.assertTrue({"word-editor.js", "practice.js", "theme.js", "library.js", "lyric-export.js",
                         "kanji.js", "app.js", "playback-clock.js"}.issubset(page.resources))

    def test_original_defaults_and_new_controls(self):
        controls = Entry().controls
        for name in ("rubyToggle", "translationToggle"):
            self.assertIn("checked", controls[name])
        self.assertNotIn("checked", controls["romajiToggle"])
        self.assertIn("hidden", controls["crashNotice"])
        self.assertIn("hidden", controls["restartApp"])
        for name in ("renderMode", "displayInfo", "renderFeedback", "exportDiagnostics",
                     "openLogsDir", "exportDir", "resetExportDir", "nudgeStep", "nudgeLabel"):
            self.assertIn(name, controls)
        step = controls["nudgeCustom"]
        self.assertEqual((step["min"], step["max"], step["step"]), ("0.01", "60", "0.001"))

    def test_backup_roundtrip_preserves_independent_tracks_step_and_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            display = dict(nudgeMs=123, ruby=False, romaji=True, translation=True)
            settings = update_settings(root / "settings.json", exportDir=str(root), renderMode="compat")
            archive = root / "example.zip"
            with closing(LibraryStore(root)) as library:
                export_backup(archive, root, library.db, display)
            update_settings(root / "settings.json", exportDir="", renderMode="auto")
            stage_backup(archive, root)
            apply_pending(root)
            self.assertEqual(read_map(root / "restored-display.json"), display)
            self.assertEqual(read_map(root / "settings.json"), settings)
