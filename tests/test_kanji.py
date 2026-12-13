"""词典快照、来源约束与复制权限边界。测试使用本地摘编，不联网，不读写用户剪贴板。"""

import json
import re
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import Mock, patch

from scripts.build_kanji import DATA, NOTICES, word_forms
from utatomo.app import Bridge, QApplication
from utatomo.readings import ROMAJI, hira


class KanjiTests(unittest.TestCase):
    def test_snapshot(self):
        raw = DATA.read_text(encoding="utf-8")
        db = json.loads(
            raw.split("window.kanjiData = ", 1)[1].rstrip().removesuffix(";")
        )
        self.assertEqual(db["romaji"], ROMAJI)
        for file in (
            "CC-BY-SA-4.0.txt",
            "EDRDG-LICENCE.txt",
            "JMdict_e.txt",
            "kanjidic2.xml.txt",
        ):
            self.assertTrue((NOTICES / file).is_file(), file)

        characters = {row[0]: row[1:] for row in db["characters"]}
        words = dict(db["words"])
        self.assertEqual(len(characters), len(db["characters"]))
        self.assertEqual(len(words), len(db["words"]))
        self.assertGreaterEqual(len(characters), 13000)
        self.assertGreaterEqual(len(words), 30000)
        self.assertIn("セイ", characters["生"][0])
        self.assertIn("い.きる", characters["生"][1])
        self.assertTrue({"あした", "あす", "みょうにち"} <= dict(words["明日"]).keys())

        # 每个按钮最终送去复制的读音都必须符合原生桥的约束。
        allowed = re.compile("[ぁ-ゖー]{1,128}")
        for on, kun, names, *_ in characters.values():
            for value in on + kun + names:
                self.assertIsNotNone(
                    allowed.fullmatch(hira(value).replace("-", "").replace(".", "")),
                    value,
                )
        for entries in words.values():
            for reading, _ in entries:
                self.assertIsNotNone(allowed.fullmatch(reading), reading)

    def test_word_form_constraints(self):
        # 人造的极简词条：第二个字形只允许第二读音，另有仅供检索的写法和假名。
        record = ET.fromstring("""
          <entry>
            <k_ele><keb>甲</keb></k_ele><k_ele><keb>乙</keb></k_ele>
            <k_ele><keb>丙</keb><ke_inf>search-only kanji form</ke_inf></k_ele>
            <r_ele><reb>ア</reb><re_restr>甲</re_restr></r_ele>
            <r_ele><reb>い</reb><re_restr>乙</re_restr></r_ele>
            <r_ele><reb>う</reb><re_inf>search-only kana form</re_inf></r_ele>
            <r_ele><reb>え</reb><re_nokanji/></r_ele>
            <sense><stagk>乙</stagk><gloss>second</gloss></sense>
            <sense><stagr>ア</stagr><gloss>first</gloss></sense>
            <sense><gloss>other</gloss></sense>
          </entry>
        """)
        self.assertEqual(
            list(word_forms(record)),
            [("甲", [], "あ", "first"), ("乙", [], "い", "second")],
        )

    def test_copy(self):
        bridge = Mock()
        with patch.object(QApplication, "clipboard") as clipboard:
            for value in ("", "あ\nす", "a", "す" * 129, None):
                with self.assertRaises(ValueError):
                    Bridge._action(bridge, "copyKana", value)
            clipboard.assert_not_called()
            Bridge._action(bridge, "copyKana", "あす")
            clipboard.return_value.setText.assert_called_once_with("あす")
            bridge.send.assert_called_once_with("kanaCopied", {"kana": "あす"})
