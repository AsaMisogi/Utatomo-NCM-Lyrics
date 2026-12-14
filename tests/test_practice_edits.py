"""校验时间轴投影、练唱稿恢复与客户端采样。无需打开真实播放器。"""

import json
import tempfile
import unittest
from pathlib import Path

from utatomo.karaoke import DesktopClock, sung_ranges
from utatomo.language import Annotator
from utatomo.line_edits import annotate_edit, apply_text, edit_fields, note_tags
from utatomo.ruby_ink import lyric_cells


class PracticeTests(unittest.TestCase):
    def setUp(self):
        self.line = {
            "text": "青空",
            "start": 0,
            "end": 3000,
            "timing": "word",
            "tokens": [{"text": "青空", "reading": "そら"}],
            "words": [
                {"text": "青", "start": 200, "end": 800},
                {"text": "空", "start": 2000, "end": 2800},
            ],
        }

    def test_breath_keeps_original_inter_word_gap(self):
        result = apply_text(self.line, {"original": "青/空"})
        self.assertEqual(result["breaks"], [1])
        self.assertEqual(result["tokens"], self.line["tokens"])
        self.assertEqual(sung_ranges(result, 1500, 3000), [(0, 1), (1, 1)])
        self.assertEqual(sung_ranges(result, 2400, 3000), [(0, 1), (1, 1.5)])

    def test_rewrite_then_restore_word_timing(self):
        rewritten = apply_text(self.line, {"original": "晴れ/た"})
        self.assertEqual((rewritten["text"], rewritten["timing"]), ("晴れた", "line"))
        self.assertNotIn("tokens", rewritten)
        restored = apply_text(rewritten, {})
        self.assertEqual(restored["words"], self.line["words"])
        self.assertEqual(restored["tokens"][0]["reading"], "そら")

    def test_clock_does_not_rewind_on_identical_client_sample(self):
        clock = DesktopClock()
        sample = dict(
            position=1000, connected=True, playing=True, identity="A", duration=8000
        )
        clock.update(sample, 0)
        clock.update(sample, 450)
        self.assertEqual(clock.read(500), 1500)
        clock.update(dict(sample, playing=False, position=1500), 500)
        self.assertEqual(clock.read(1300), 1500)
        clock.update(dict(sample, position=6000), 1350)
        self.assertEqual(clock.read(1350), 6000)

    def test_add_notes_keeps_later_reading_and_current_translation(self):
        cut = apply_text(self.line, {"original": "青/空"})
        cut["tokens"][0]["reading"] = "あおぞら"
        cut["translation"] = "新的译文"
        tagged = apply_text(cut, {"original": "青/空", "notes": ["换气", "弱起"]})
        self.assertEqual(tagged["tokens"][0]["reading"], "あおぞら")
        self.assertEqual(tagged["words"], self.line["words"])
        self.assertEqual(tagged["translation"], "新的译文")

    def test_empty_line_is_distinct_from_restore_and_can_be_rewritten(self):
        blank = apply_text(self.line, {"clearText": True, "notes": ["间奏"]})
        self.assertEqual((blank["text"], blank["start"], blank["words"]), ("", 0, []))
        rewritten = apply_text(blank, {"original": "新/词", "notes": ["间奏"]})
        self.assertEqual((rewritten["text"], rewritten["breaks"]), ("新词", [1]))
        self.assertEqual(apply_text(rewritten, {})["words"], self.line["words"])

    def test_note_tag_contract(self):
        self.assertEqual(note_tags([" 轻唱 ", "", "尾音", "轻唱"]), ["轻唱", "尾音"])
        for tags in ("不是列表", ["x\ny"], ["x"*81], [str(i) for i in range(17)]):
            with self.assertRaises(ValueError):
                note_tags(tags)

    def test_free_text_has_no_invented_sung_range(self):
        self.assertEqual(
            sung_ranges({"start": None, "text": "自由阅读"}, 1500, 5000), []
        )


class WordEditTests(unittest.TestCase):
    """真实词典 + 练唱稿的完整投影，不依赖当前用户曲库、网络和系统播放器。"""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.annotator = Annotator(Path(temp.name))

    def source(self, text):
        line = dict(text=text, start=0, end=3000, timing="word", translation="原译文",
                    words=[dict(text=c, start=i*200, end=i*200+150) for i, c in enumerate(text)])
        return self.annotator.enrich([line], "test")[0]

    def edit(self, line, **value):
        fields = edit_fields(line, value)
        return annotate_edit(self.annotator, apply_text(line, fields), "test")

    def test_resegment_edit_reload_and_restore(self):
        line = self.source("知ってるよ")
        parts = [dict(text="知って", reading="しって"), dict(text="るよ", roman="ruyo")]
        result = self.edit(line, parts=parts, cuts=[3], notes=["换气"])
        self.assertEqual(lyric_cells(result, True)[0], [("知って", "shitte"), ("/", ""), ("るよ", "ruyo")])
        self.assertEqual(result["tokens"][0]["rubyParts"], [{"text":"知って", "reading":"しって"}])
        self.assertEqual(result["words"], line["words"])
        self.assertEqual(result["segments"]["original"], "知って/るよ")
        self.assertNotIn("tokens", result["segments"])
        # 重开后再次改第二个词，第一词的边界与手写唱法仍属于它。
        saved = json.loads(json.dumps(result["segments"]))
        reloaded = self.edit(self.source(line["text"]), **saved)
        self.assertEqual(result, reloaded)
        saved["parts"][1].update(reading="るよ", roman="RU YO")
        changed = self.edit(reloaded, **saved)
        self.assertEqual([t["tokenStart"] for t in changed["tokens"]], [0, 3])
        self.assertEqual([t["romaji"] for t in changed["tokens"]], ["shitte", "RU YO"])
        restored = self.edit(changed)
        self.assertEqual(restored["segments"]["notes"], ["换气"])
        self.assertEqual(restored["tokens"], line["tokens"])
        self.assertNotIn("editSource", restored)

    def test_chinese_rewritten_in_japanese_survives_reload(self):
        line = self.source("我唱歌")
        line["language"] = "zh"
        for draft in (dict(original="君の歌"),
                      dict(readingSystem="jyutping", parts=[dict(text="君の歌")])):
            with self.subTest(draft=draft):
                changed = self.edit(line, **draft)
                self.assertNotIn("cantoneseTokens", changed)
                self.assertEqual("".join(t["romaji"] for t in changed["tokens"]), "kiminouta")
                self.assertEqual(self.edit(line, **changed["segments"])["tokens"], changed["tokens"])
                self.assertEqual(self.edit(changed)["cantoneseTokens"], line["cantoneseTokens"])

    def test_kanji_with_kana_overrides_old_cantonese_mode_not_english(self):
        for system in ("default", "jyutping"):
            with self.subTest(system=system):
                line = self.source("明日 sing")
                edited = self.edit(line, readingSystem=system,
                                   parts=[dict(text="明日", reading="あした"), dict(text=" "), dict(text="sing")])
                self.assertNotIn("cantoneseTokens", edited)
                word, _, english = edited["tokens"]
                self.assertEqual((word["language"], word["romaji"]), ("ja", "ashita"))
                ipa = self.annotator.english_token("sing")["reading"]
                self.assertEqual((english["language"], english["reading"], english["romaji"]), ("en", ipa, ""))
                self.assertEqual(edited["words"], line["words"])

    def test_scoped_kana_and_candidate_romaji(self):
        line = self.source("抹茶")
        token = line["tokens"][0]
        self.assertIn("cantoneseTokens", line)
        self.annotator.correct("抹茶", "まっちゃ", "special", token["lineKey"], 0)
        self.annotator.enrich([line], "special")
        self.assertNotIn("cantoneseTokens", line)
        self.assertEqual(line["tokens"][0]["romaji"], "matcha")
        candidates = [dict(reading=k) for k in ("まっちゃ", "きょう", "コーヒー")]
        token = dict(text="茶", language="ja", reading="ちゃ", readingCandidates=candidates)
        self.annotator.apply_romaji([token])
        self.assertEqual([c["romaji"] for c in token["readingCandidates"]], ["matcha", "kyou", "koohii"])
        self.assertNotIn("romaji", candidates[0])

    def test_legacy_reading_follows_original_word_and_can_be_reset(self):
        text = "君の光"
        key = self.source(text)["tokens"][-1]["lineKey"]
        self.annotator.correct("光", "あかり", "test", key, 2)
        line = self.source(text)
        parts = [dict(text="光", origin=len(line["tokens"])-1)]
        clipped = self.edit(line, parts=parts)
        self.assertNotIn("cantoneseTokens", clipped)  # 只剩汉字仍用日语
        self.assertEqual(clipped["tokens"][0]["reading"], "あかり")
        self.assertEqual(clipped["tokens"][0]["tokenStart"], 0)
        self.assertEqual((clipped["words"], clipped["timing"]), ([], "line"))
        parts[0]["reading"] = ""
        reset = self.edit(clipped, parts=parts)
        self.assertEqual(reset["tokens"][0]["reading"], "ひかり")
        self.assertEqual(self.edit(reset)["words"], line["words"])

    def test_notes_and_traditional_readings_preserve_word_structure(self):
        line = self.source("晴れた日")
        grouped = self.edit(line, parts=[dict(text="晴れた", reading="はれた"), dict(text="日")])
        whole = self.edit(grouped, **dict(grouped["segments"], cuts=[3], kana="はれた/ひ"))
        self.assertEqual([t["text"] for t in whole["tokens"]], ["晴れた", "日"])
        noted = self.edit(whole, **dict(whole["segments"], notes=["弱起"]))
        self.assertEqual(noted["tokens"], grouped["tokens"])
        self.assertEqual(noted["segments"]["kana"], "はれた/ひ")
        self.assertEqual(noted["breaks"], [3])

    def test_literal_slash_and_supplementary_characters_are_not_delimiters(self):
        line = self.source("𠮷/A")
        edited = self.edit(line, parts=[dict(text="𠮷/"),dict(text="A")], cuts=[2])
        self.assertEqual(edited["text"], "𠮷/A")
        self.assertEqual(edited["tokens"][1]["tokenStart"], 2)
        self.assertEqual(edited["words"], line["words"])
        self.assertEqual(self.edit(edited, **edited["segments"])["breaks"], [2])

    def test_reject_invalid_tones_and_duplicate_or_outside_cuts(self):
        line = self.source("我唱")
        for fields in (dict(readingSystem="jyutping", parts=[dict(text="我", reading="ngoh")]),
                       dict(parts=[dict(text="我唱")], cuts=[1, 1]),
                       dict(parts=[dict(text="我唱")], cuts=[2]),
                       dict(parts=[dict(text="")])):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                edit_fields(line, fields)
