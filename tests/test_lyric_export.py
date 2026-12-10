"""验证导出取最终练唱稿；时间、断点与词的读音各自独立，不通过字形猜测。"""
import io
import json
import unittest
import zipfile

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from utatomo.line_edits import apply_text
from utatomo.lyrics import parse_lyrics
from utatomo.lyric_export import build_export, capture_score


class ExportTests(unittest.TestCase):
    def setUp(self):
        lines = parse_lyrics("[0,2000](0,500,0)青(1000,1000,0)空\n[00:02.125]風\n[00:05.500]\n[01:02:03]光")
        lines[0]["tokens"] = [dict(text="青空", reading="そら", romaji="sora", language="ja")]
        lines[0] = apply_text(lines[0], {"original": "青/空", "kana": "そ/ら", "roman": "so/ra"})
        lines[1] = apply_text(lines[1], {"original": "風/よ"})
        lines[1]["tokens"] = [dict(text="風", reading="かぜ", romaji="kaze"), dict(text="よ", romaji="yo")]
        lines[1]["translation"] = "风啊 <&>"
        self.lines = lines
        self.score = capture_score(lines, "歌/<*星*>", "演唱者", 65000)
        self.options = dict(first=1, last=4, format="json", reading="both", segments=True, translation=True)

    def export(self, fmt, **options):
        return build_export(self.score, {**self.options, "format": fmt, **options})[2].decode()

    def test_structured_copy_keeps_current_text_and_real_times_only(self):
        self.lines[0]["segments"]["kana"] = "旧"
        a, b, *_ = json.loads(self.export("json"))["lines"]
        self.assertEqual((a["segmentedText"], a["readings"]), ("青/空", {"kana":"そ/ら","roman":"so/ra"}))
        self.assertEqual((a["words"][1]["start"], b["words"], b["text"]), (1000, [], "風よ"))
        self.assertEqual(b["tokens"][0]["reading"], "かぜ")
        self.assertNotIn("editSource", b)
        self.assertNotIn("scope", b["tokens"][0])

    def test_reading_and_segments_are_independent(self):
        text = self.export("txt", last=1, reading="roman", segments=False)
        self.assertEqual(text, "青空\nsora\n")
        self.assertEqual(self.export("txt", first=2, last=2, reading="none", translation=False), "風/よ\n")
        row = json.loads(self.export("json", first=2, last=2, reading="none", segments=False, translation=False))["lines"][0]
        self.assertFalse({"readings","segmentedText","tokens","translation"} & row.keys())

    def test_notes_are_opt_in_even_without_readings(self):
        self.score.lines[0]["segments"]["notes"] = ["换气", "尾音"]
        for fmt in ("lrc", "vtt", "srt", "md", "txt", "json"):
            self.assertNotIn("换气", self.export(fmt, last=1))
            body = self.export(fmt, last=1, reading="none", segments=False, notes=True)
            self.assertIn("尾音", body)
            if fmt == "json":
                self.assertEqual(json.loads(body)["lines"][0]["notes"], ["换气", "尾音"])

    def test_subtitles_excerpt_interlude_and_final_end(self):
        srt = self.export("srt", first=2, last=2)
        self.assertIn("1\n00:00:02,125 --> 00:00:05,500\n風/よ", srt)
        self.assertIn("风啊 &lt;&amp;&gt;", srt)
        vtt = self.export("vtt")
        self.assertTrue(vtt.startswith("WEBVTT\n\n1\n"))
        self.assertIn("3\n00:01:02.030 --> 00:01:05.000", vtt)
        self.assertNotIn("00:00:05.500 -->", vtt)
        self.assertEqual(self.export("lrc", first=3, last=3), "[00:05.500]\n")

    def test_unknown_final_duration_and_markdown_escaping(self):
        self.score.duration = 0
        self.assertIn("00:01:05,030", self.export("srt", first=4))
        self.assertIn(r"&lt;\*星\*&gt;", self.export("md"))

    def test_untimed_no_invented_times_or_literal_slash_loss(self):
        self.score = capture_score(parse_lyrics("A/B"), "纯文本", "", 0)
        for fmt in ("lrc","srt","vtt"):
            with self.assertRaisesRegex(ValueError, "时间标签"):
                self.export(fmt, last=1)
        self.assertEqual(self.export("txt", last=1, segments=False), "A/B\n")
        for limits in [(0,1),(2,1),(1,2)]:
            with self.assertRaisesRegex(ValueError,"起止句"):
                self.export("txt", first=limits[0], last=limits[1])

    def test_cantonese_uses_corrected_jyutping_not_japanese_guess(self):
        self.lines[0].update(segments={}, cantoneseTokens=[dict(text="青", reading="cing1"), dict(text="空", reading="hung1")])
        self.score = capture_score(self.lines, "歌", "", 0)
        self.assertEqual(self.export("txt", last=1), "青空\ncing1 hung1\n")

    def test_png_and_paged_png_zip_are_readable(self):
        app = QApplication.instance() or QApplication([])
        ext, _, png = build_export(self.score, {**self.options, "format":"png"})
        self.assertEqual(ext, "png")
        self.assertEqual(QImage.fromData(png).width(), 960)
        self.score.lines *= 80
        ext, _, data = build_export(self.score, {**self.options, "format":"png", "last":320})
        self.assertEqual(ext, "zip")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertGreater(len(z.namelist()), 1)
            self.assertEqual(QImage.fromData(z.read(z.namelist()[-1])).height(), 2048)
