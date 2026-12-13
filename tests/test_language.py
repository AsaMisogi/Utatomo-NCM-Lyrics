import json
import tempfile
import unittest
from pathlib import Path

from utatomo.desktop import selected_content
from utatomo.language import Annotator, hiragana, to_ipa
from utatomo.lyric_export import build_export, capture_score
from utatomo.lyrics import parse_lyrics
from utatomo.readings import reading_kana
from utatomo.ruby_ink import lyric_cells


class LanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.annotator = Annotator(Path(cls.directory.name))

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def test_contextual_reading_and_hiragana(self):
        words = self.annotator.annotate("朝の光を追いかけて")
        self.assertEqual(
            next(word["reading"] for word in words if word["text"] == "光"), "ひかり"
        )
        self.assertEqual(hiragana("ヒカリ"), "ひかり")

    def test_english_spaces_and_contractions(self):
        text = "I'll keep the light in your heart."
        tokens = self.annotator.annotate(text)
        self.assertEqual("".join(token["text"] for token in tokens), text)
        self.assertTrue(
            next(token["reading"] for token in tokens if token["text"] == "light")
        )

    def test_mixed_script_preserves_original(self):
        text = "君と sing again!"
        self.assertEqual(
            "".join(token["text"] for token in self.annotator.annotate(text)), text
        )

    def test_manual_override_and_revert(self):
        self.annotator.correct("明日", "あす")
        self.assertEqual(self.annotator.annotate("明日")[0]["reading"], "あす")
        self.annotator.correct("明日", "")
        self.assertNotIn("明日", self.annotator.overrides)

    def test_ipa_schwa_and_stress(self):
        self.assertEqual(to_ipa(["L", "AY1", "T"]), "ˈlaɪt")
        self.assertEqual(to_ipa(["AH0"]), "ə")

    def test_romaji_combinations_and_long_vowels(self):
        for kana, expected in (("きっと", "kitto"), ("まっちゃ", "matcha"),
                               ("キャット", "kyatto"), ("がっこう", "gakkou"),
                               ("コーヒー", "koohii"), ("えっ", "e"),
                               ("あっあっ", "aa"), ("ハッピー", "happii"),
                               ("いっしょ", "issho"), ("つっつ", "tsuttsu")):
            with self.subTest(kana=kana):
                self.assertEqual(self.annotator.romanize(kana), expected)

    def test_sokuon_uses_adjacent_syllable_without_merging_words(self):
        # 反馈中的「知っ」和「て」必须仍可分别点选，第二个「て」不受影响。
        for text, reference, expected in (
            ("知っていても", "shi tte i te mo", ["shi", "tte", "i", "te", "mo"]),
            ("待っちゃった", "ma tcha tta", ["ma", "tcha", "tta"]),
        ):
            line = {"start": 0, "text": text, "pronunciation": reference}
            self.annotator.enrich([line])
            self.assertEqual(line["readingSource"], "song")
            self.assertEqual([t["romaji"] for t in line["tokens"]], expected)
            self.assertEqual("".join(t["text"] for t in line["tokens"]), text)
            self.assertEqual(reading_kana("".join(expected)), reading_kana(reference))

    def test_sokuon_stops_at_boundaries_and_respects_large_tsu(self):
        for text, expected in (("えっ！知って", "eshitte"), ("知っ て", "shite"),
                               ("えっ sing て", "ete"), ("あっ、か", "aka"),
                               ("つづける", "tsuzukeru"), ("ｶｯﾄ", "katto"),
                               ("待っっっ！", "ma")):
            with self.subTest(text=text):
                line = self.annotator.enrich([{"text": text, "start": 0}])[0]
                self.assertEqual("".join(t["romaji"] for t in line["tokens"]), expected)

    def test_sokuon_follows_last_correction_and_manual_roman(self):
        line = {"start": 0, "text": "知って"}
        scope = "sokuon"
        self.annotator.enrich([line], scope)
        first, second = line["tokens"]
        args = scope, first["lineKey"], first["tokenStart"]
        self.annotator.correct("知っ", "しつ", *args)
        self.annotator.enrich([line], scope)
        self.assertEqual([t["romaji"] for t in line["tokens"]], ["shitsu", "te"])
        self.annotator.correct("知っ", "", *args)
        self.annotator.enrich([line], scope)
        self.assertEqual([t["romaji"] for t in line["tokens"]], ["shi", "tte"])
        second["manualRomaji"] = "te"
        self.annotator.apply_romaji([first, second])
        self.assertEqual([first["romaji"], second["romaji"]], ["shi", "te"])

    def test_standalone_sokuon_is_not_reinserted_in_flat_readings(self):
        # 用户拆成三个词，显式标成小「っ」。不要在桌面仅注音和导出中补出 shi っ tte。
        line = parse_lyrics("[00:01]知って")[0]
        line["tokens"] = [dict(text=t, reading=r, language="ja")
                          for t, r in zip("知って", ("し", "っ", ""))]
        self.annotator.apply_romaji(line["tokens"])
        self.assertEqual(lyric_cells(line, True)[0], [("知", "shi"), ("っ", ""), ("て", "tte")])
        opts = dict(original=False, reading=True, roman=True, translation=False)
        self.assertEqual(selected_content(line, opts)[1], "shi tte")
        score = capture_score([line], "", "", 0)
        options = dict(format="json", first=1, last=1, reading="both", segments=False,
                       translation=False)
        row = json.loads(build_export(score, options)[2])["lines"][0]
        self.assertEqual(row["readings"], {"roman": "shi tte", "kana": "しって"})
        self.assertEqual(row["tokens"][1], {"text": "っ", "reading": "っ", "roman": ""})

    def test_romaji_uses_resolved_song_reading(self):
        line = {"start": 0, "text": "宇宙を抱いて", "pronunciation": "so ra wo i da i te"}
        self.annotator.enrich([line], "roman-song")
        token = line["tokens"][0]
        self.assertEqual(token["reading"], "そら")
        self.assertEqual(token["romaji"], "sora")
        self.assertNotIn("romaji", self.annotator.annotate(line["text"])[0])

    def test_romaji_follows_correction_and_revert(self):
        line = {"start": 0, "text": "明日", "pronunciation": "a su"}
        self.annotator.enrich([line], "roman-correction")
        token = line["tokens"][0]
        args = ("roman-correction", token["lineKey"], token["tokenStart"])
        self.annotator.correct("明日", "みらい", *args)
        self.annotator.enrich([line], "roman-correction")
        self.assertEqual(line["tokens"][0]["romaji"], "mirai")
        self.assertEqual(line["tokens"][0]["reading"], "みらい")
        self.annotator.correct("明日", "", *args)
        self.annotator.enrich([line], "roman-correction")
        self.assertEqual(line["tokens"][0]["romaji"], "asu")

    def test_romaji_kana_only_english_and_punctuation(self):
        line = {"start": 0, "text": "コーヒー sing!"}
        self.annotator.enrich([line])
        self.assertEqual("".join(t["text"] for t in line["tokens"]), line["text"])
        coffee = next(t for t in line["tokens"] if t["text"] == "コーヒー")
        self.assertEqual(coffee["reading"], "")
        self.assertEqual(coffee["romaji"], "koohii")
        for token in line["tokens"]:
            if token["language"] != "ja" or not token["text"].strip(" !"):
                self.assertEqual(token["romaji"], "")
        english = next(t for t in line["tokens"] if t["text"] == "sing")
        self.assertEqual(english["reading"], self.annotator.english_token("sing")["reading"])

    def test_romaji_particles_use_contextual_pronunciation(self):
        line = {"start": 0, "text": "君は明日へ光を追いかけて"}
        self.annotator.enrich([line])
        particles = {t["text"]: t for t in line["tokens"] if t["pos"] == "助詞"}
        for text, expected in (("は", "wa"), ("へ", "e"), ("を", "o")):
            self.assertEqual(particles[text]["romaji"], expected)
            self.assertEqual(particles[text]["reading"], "")


if __name__ == "__main__":
    unittest.main()
