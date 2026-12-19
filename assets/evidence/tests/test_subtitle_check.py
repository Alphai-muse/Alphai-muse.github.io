import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import subtitle_check as sc  # noqa: E402


def codes(issues):
    return [i.code for i in issues]


def check_text(text, **kw):
    cues = sc.parse_subtitles(text, "x.srt")
    return cues, sc.check(cues, **kw)


SRT_HEAD = "1\n00:00:01,000 --> 00:00:03,500\n"


class ParseTests(unittest.TestCase):
    def test_parse_srt(self):
        cues, _ = check_text(SRT_HEAD + "你好世界。\n")
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].start, 1.0)
        self.assertEqual(cues[0].end, 3.5)

    def test_parse_vtt(self):
        cues = sc.parse_subtitles(
            "WEBVTT\n\n00:01.000 --> 00:03.500\n你好。\n", "x.vtt")
        self.assertEqual(len(cues), 1)
        self.assertEqual(cues[0].lines, ["你好。"])

    def test_parse_vtt_note_skipped(self):
        cues = sc.parse_subtitles(
            "WEBVTT\n\nNOTE comment\n\n00:01.000 --> 00:03.500\n你好。\n", "x.vtt")
        self.assertEqual(len(cues), 1)

    def test_parse_ass(self):
        content = (ROOT / "examples" / "sample.ass").read_text(encoding="utf-8")
        cues = sc.parse_subtitles(content, "sample.ass")
        self.assertEqual(len(cues), 3)
        self.assertIn("第二行在這裡", cues[1].lines)

    def test_ass_tags_stripped(self):
        content = (ROOT / "examples" / "sample.ass").read_text(encoding="utf-8")
        cues = sc.parse_subtitles(content, "sample.ass")
        self.assertNotIn("{", "\n".join(cues[1].lines))

    def test_srt_html_tags_stripped(self):
        cues, _ = check_text(SRT_HEAD + "<i>斜體字幕</i>\n")
        self.assertEqual(cues[0].lines, ["斜體字幕"])


class CheckTests(unittest.TestCase):
    def test_clean_no_issues(self):
        content = (ROOT / "examples" / "clean.srt").read_text(encoding="utf-8")
        cues = sc.parse_subtitles(content, "clean.srt")
        self.assertEqual(sc.check(cues), [])

    def test_halfwidth_punctuation(self):
        _, issues = check_text(SRT_HEAD + "你好,世界!\n")
        self.assertIn("halfwidth-punctuation", codes(issues))

    def test_decimal_not_halfwidth(self):
        _, issues = check_text(SRT_HEAD + "完成率 79.2% 很好。\n")
        self.assertNotIn("halfwidth-punctuation", codes(issues))

    def test_time_colon_not_halfwidth(self):
        _, issues = check_text(SRT_HEAD + "現在是 12:30 了。\n")
        self.assertNotIn("halfwidth-punctuation", codes(issues))

    def test_simplified_flagged(self):
        _, issues = check_text(SRT_HEAD + "这是简体字幕。\n")
        self.assertIn("simplified-char", codes(issues))

    def test_traditional_not_flagged(self):
        _, issues = check_text(SRT_HEAD + "這是繁體字幕，貓咪很可愛。\n")
        self.assertNotIn("simplified-char", codes(issues))

    def test_mainland_term(self):
        _, issues = check_text(SRT_HEAD + "這個視頻的軟件很好。\n")
        self.assertEqual(codes(issues).count("mainland-term"), 2)

    def test_line_too_long_cjk(self):
        _, issues = check_text(SRT_HEAD + "這一行的字數明顯超過二十個字的建議上限應該要被標出來\n")
        self.assertIn("line-too-long", codes(issues))

    def test_line_ok_latin(self):
        _, issues = check_text(SRT_HEAD + "This line is fine.\n")
        self.assertNotIn("line-too-long", codes(issues))

    def test_overlap(self):
        text = ("1\n00:00:01,000 --> 00:00:04,000\n第一條。\n\n"
                "2\n00:00:03,500 --> 00:00:06,000\n第二條。\n")
        _, issues = check_text(text)
        self.assertIn("overlap", codes(issues))

    def test_too_short(self):
        _, issues = check_text("1\n00:00:01,000 --> 00:00:01,400\n太短\n")
        self.assertIn("too-short", codes(issues))

    def test_tiny_gap(self):
        text = ("1\n00:00:01,000 --> 00:00:03,000\n第一條。\n\n"
                "2\n00:00:03,050 --> 00:00:05,500\n第二條。\n")
        _, issues = check_text(text)
        self.assertIn("tiny-gap", codes(issues))

    def test_invalid_range(self):
        _, issues = check_text("1\n00:00:03,000 --> 00:00:01,000\n反了。\n")
        self.assertIn("invalid-range", codes(issues))

    def test_repeated_char(self):
        _, issues = check_text(SRT_HEAD + "啊啊啊啊好吵。\n")
        self.assertIn("repeated-char", codes(issues))

    def test_double_char_ok(self):
        _, issues = check_text(SRT_HEAD + "媽媽來了。\n")
        self.assertNotIn("repeated-char", codes(issues))

    def test_whitespace(self):
        _, issues = check_text(SRT_HEAD + " 前後有空白 \n")
        self.assertIn("whitespace", codes(issues))

    def test_number_without_manifest_marked_unchecked(self):
        cues, issues = check_text(SRT_HEAD + "完成率 88%。\n")
        self.assertIn("number-unchecked", codes(issues))
        self.assertNotIn("number-no-source", codes(issues))
        numbers = [c for c in sc.delivery_checklist(cues, issues)
                   if c["key"] == "numbers"][0]
        self.assertIsNone(numbers["pass"])

    def test_contiguous_cue_is_info_not_tiny_gap(self):
        text = SRT_HEAD + "第一條。\n\n2\n00:00:03,500 --> 00:00:06,000\n第二條。\n"
        _, issues = check_text(text)
        self.assertIn("contiguous-cue", codes(issues))
        self.assertNotIn("tiny-gap", codes(issues))

    def test_repo_path_casing_not_flagged(self):
        text = (SRT_HEAD + "看 perplexityai/hydra 這個 repo。\n\n2\n"
                "00:00:04,000 --> 00:00:07,000\nHydra 模型很好。\n")
        _, issues = check_text(text)
        self.assertNotIn("term-inconsistent", codes(issues))

    def test_number_unchecked_info(self):
        _, issues = check_text(SRT_HEAD + "完成率 88%。\n",
                               check_numbers_without_manifest=True)
        self.assertIn("number-unchecked", codes(issues))

    def test_number_in_manifest_ok(self):
        _, issues = check_text(SRT_HEAD + "完成率 88%。\n",
                               manifest={"numbers": ["88"]})
        self.assertNotIn("number-no-source", codes(issues))

    def test_number_not_in_manifest(self):
        _, issues = check_text(SRT_HEAD + "完成率 88%，還有 12345。\n",
                               manifest={"numbers": ["88"]})
        bad = [i for i in issues if i.code == "number-no-source"]
        self.assertEqual(len(bad), 1)
        self.assertIn("12345", bad[0].message_zh)

    def test_sample_file_finds_expected(self):
        content = (ROOT / "examples" / "sample.srt").read_text(encoding="utf-8")
        manifest = json.loads((ROOT / "examples" / "manifest.json")
                              .read_text(encoding="utf-8"))
        cues = sc.parse_subtitles(content, "sample.srt")
        found = set(codes(sc.check(cues, manifest=manifest)))
        for expected in ["halfwidth-punctuation", "simplified-char",
                         "mainland-term", "too-short", "overlap",
                         "whitespace", "repeated-char", "line-too-long",
                         "number-no-source"]:
            self.assertIn(expected, found)


class ReportTests(unittest.TestCase):
    def setUp(self):
        content = (ROOT / "examples" / "sample.srt").read_text(encoding="utf-8")
        self.cues = sc.parse_subtitles(content, "sample.srt")
        self.issues = sc.check(self.cues)

    def test_json_report(self):
        data = sc.report_dict(self.cues, self.issues, "sample.srt")
        self.assertEqual(data["summary"]["cues"], 7)
        self.assertGreater(data["summary"]["issues"], 0)
        json.dumps(data, ensure_ascii=False)

    def test_html_report_zh_en(self):
        self.assertIn("字幕檢查報告", sc.report_html(self.cues, self.issues, "s", "zh"))
        self.assertIn("Subtitle Check Report", sc.report_html(self.cues, self.issues, "s", "en"))

    def test_text_report(self):
        self.assertIn("cues=7", sc.report_text(self.cues, self.issues, "s", "zh"))


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(ROOT / "subtitle_check.py"), *args],
            capture_output=True, text=True)

    def test_cli_clean_exit_zero(self):
        r = self.run_cli(str(ROOT / "examples" / "clean.srt"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_cli_overlap_exit_one(self):
        r = self.run_cli(str(ROOT / "examples" / "sample.srt"))
        self.assertEqual(r.returncode, 1, r.stderr)

    def test_cli_json(self):
        r = self.run_cli(str(ROOT / "examples" / "sample.srt"),
                         "--format", "json",
                         "--manifest", str(ROOT / "examples" / "manifest.json"))
        data = json.loads(r.stdout)
        self.assertEqual(data["summary"]["cues"], 7)

    def test_cli_html_en(self):
        r = self.run_cli(str(ROOT / "examples" / "sample.vtt"),
                         "--format", "html", "--lang", "en")
        self.assertIn("Subtitle Check Report", r.stdout)


if __name__ == "__main__":
    unittest.main()


class V11Tests(unittest.TestCase):
    def test_cps_too_high_cjk(self):
        _, issues = check_text(
            "1\n00:00:01,000 --> 00:00:02,000\n這一條字幕字數很多讀不完啊啊\n")
        self.assertIn("cps-too-high", codes(issues))

    def test_cps_ok(self):
        _, issues = check_text(SRT_HEAD + "慢慢讀就好。\n")
        self.assertNotIn("cps-too-high", codes(issues))

    def test_cps_latin_limit(self):
        _, issues = check_text(
            "1\n00:00:01,000 --> 00:00:02,000\n"
            "This subtitle is far too dense to read in one second\n")
        self.assertIn("cps-too-high", codes(issues))

    def test_metrics(self):
        cues, _ = check_text(SRT_HEAD + "你好世界。\n第二行在這\n")
        m = sc.cue_metrics(cues)[0]
        self.assertEqual(m["chars"], 10)
        self.assertAlmostEqual(m["cps"], 4.0)
        self.assertEqual(m["line_lengths"], [5, 5])

    def test_line_unbalanced(self):
        _, issues = check_text(SRT_HEAD + "這一行的字數明顯比較長很多\n短\n")
        self.assertIn("line-unbalanced", codes(issues))

    def test_line_balanced_ok(self):
        _, issues = check_text(SRT_HEAD + "第一行差不多長\n第二行也差不多\n")
        self.assertNotIn("line-unbalanced", codes(issues))

    def test_too_many_lines(self):
        _, issues = check_text(SRT_HEAD + "一\n二\n三\n")
        self.assertIn("too-many-lines", codes(issues))

    def test_common_typo(self):
        _, issues = check_text(SRT_HEAD + "我以經覺的因該這樣。\n")
        self.assertEqual(codes(issues).count("common-typo"), 3)

    def test_glossary_term(self):
        _, issues = check_text(
            SRT_HEAD + "請看 Youtube 頻道。\n",
            manifest={"terms": {"YouTube": ["Youtube", "youtube"]}})
        self.assertIn("term-inconsistent", codes(issues))

    def test_casing_consistency(self):
        text = ("1\n00:00:01,000 --> 00:00:03,500\n請看 YouTube 頻道。\n\n"
                "2\n00:00:04,000 --> 00:00:06,500\n也看 Youtube 頻道。\n")
        _, issues = check_text(text)
        self.assertIn("term-inconsistent", codes(issues))

    def test_fixed_srt(self):
        cues, _ = check_text(
            SRT_HEAD + "這個視頻,以經好了!完成率 79.2% 在 12:30\n")
        out = sc.fixed_srt(cues)
        self.assertIn("這個影片，已經好了！完成率 79.2% 在 12:30", out)
        self.assertIn("00:00:01,000 --> 00:00:03,500", out)

    def test_grade_and_checklist(self):
        content = (ROOT / "examples" / "clean.srt").read_text(encoding="utf-8")
        cues = sc.parse_subtitles(content, "clean.srt")
        issues = sc.check(cues)
        s = sc.summarize(cues, issues)
        self.assertEqual(s["grade"], "A")
        self.assertTrue(all(c["pass"] for c in sc.delivery_checklist(cues, issues)))
        data = sc.report_dict(cues, issues, "clean.srt")
        self.assertIn("checklist", data)
        self.assertIn("metrics", data)
        self.assertIn("grade", data["summary"])

    def test_cli_batch_and_fix(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            fix = Path(td) / "fixed.srt"
            r = subprocess.run(
                [sys.executable, str(ROOT / "subtitle_check.py"),
                 str(ROOT / "examples" / "sample.srt"),
                 str(ROOT / "examples" / "clean.srt"),
                 "--format", "json", "--fix-dir", td],
                capture_output=True, text=True)
            data = json.loads(r.stdout)
            self.assertEqual(data["totals"]["files"], 2)
            self.assertTrue((Path(td) / "sample.fixed.srt").exists())
            self.assertTrue((Path(td) / "clean.fixed.srt").exists())
            r2 = subprocess.run(
                [sys.executable, str(ROOT / "subtitle_check.py"),
                 str(ROOT / "examples" / "sample.srt"), "--fix", str(fix)],
                capture_output=True, text=True)
            self.assertIn("，", fix.read_text(encoding="utf-8"))


class RobustnessTests(unittest.TestCase):
    def test_huge_unspaced_line_completes(self):
        # Regression: casing probe regex was quadratic on huge lines.
        _, issues = check_text(SRT_HEAD + "字" * 50000 + "\n")
        self.assertIn("line-too-long", codes(issues))

    def test_manifest_wrong_types_rejected(self):
        cues = sc.parse_subtitles(SRT_HEAD + "完成率 88%。\n", "x.srt")
        with self.assertRaises(ValueError):
            sc.check(cues, manifest={"numbers": "88"})
        with self.assertRaises(ValueError):
            sc.check(cues, manifest={"terms": [1, 2]})

    def test_cli_missing_input_clean_error(self):
        r = subprocess.run(
            [sys.executable, str(ROOT / "subtitle_check.py"),
             str(ROOT / "no-such-file.srt")],
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)

    def test_cli_bad_threshold_rejected(self):
        r = subprocess.run(
            [sys.executable, str(ROOT / "subtitle_check.py"),
             str(ROOT / "examples" / "clean.srt"), "--max-cps-cjk", "0"],
            capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("Traceback", r.stderr)
