from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.cdgz_aligner_integration.huhu_align import discover_slices, lyrics_payload
from src.scripts.alignment_slicer import Segment, chunk_text, parse_sentence_axis
from src.scripts.assemble_aligned_axis import assemble, discover_srt_chunks, write_axis
from src.scripts.generate_subtitles import generate_subtitles, parse_line
from src.util.axis_line import (
    dedup_consecutive_speaker_tags, format_axis_line, iter_with_speaker_inheritance, parse_axis_line,
)
from src.util.text_metrics import extract_body_text


class TestAxisLine(unittest.TestCase):
    def test_metadata_does_not_consume_timestamp_slot(self):
        source = "{1.00} {c-ななひら} {scene-A} 訳文 {literal}"
        row = parse_axis_line(source)
        self.assertEqual((row.start, row.end), (1, None))
        self.assertEqual(row.text, "訳文 {literal}")
        self.assertEqual(row.tags, ("c-ななひら", "scene-A"))
        self.assertEqual(format_axis_line(row), source)
        self.assertEqual(extract_body_text(source), row.text)
        self.assertEqual(parse_line(source)["speaker"], "ななひら")
        self.assertEqual(parse_axis_line("{1.0} {c-A}").text, "")

    def test_legacy_and_malformed(self):
        for bad in ("{147b", "{1475.31s}", "{broken"):
            with self.subTest(bad=bad):
                row = parse_axis_line(bad + " broken", tolerant=True)
                self.assertIsNone(row.start)
                self.assertEqual(row.text, "broken")
        self.assertEqual(parse_axis_line("{1.00}{2.0} hello").end, 2)

    def test_inheritance_and_dedup(self):
        rows = list(iter_with_speaker_inheritance(map(parse_axis_line, (
            "{c-A} one", "two", "{c-A} {scene-x} three", "{c-B} four", "five",
        ))))
        self.assertEqual([row.active_speaker for row in rows], ["A", "A", "A", "B", "B"])
        self.assertEqual(
            [format_axis_line(row) for row in dedup_consecutive_speaker_tags(rows)],
            ["{c-A} one", "two", "{scene-x} three", "{c-B} four", "five"],
        )

    def test_recut_and_bilingual_export(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            orig, trans, srt = [path / name for name in ("orig.txt", "trans.txt", "a.srt")]
            orig.write_text("{1} {2} {c-A} やあ\n{2} {3} またね\n{3} {4} {c-B} はい\n", encoding="utf-8")
            self.assertEqual(chunk_text(parse_sentence_axis(str(orig)), Segment(1, 2)),
                             "{c-A} またね\n{c-B} はい\n")
            orig.write_text("{0} {1} 前\n{1} {2} {c-A} やあ\n{2} {3} またね\n{3} {4} {c-B} はい\n"
                            "{4} {5} {c-A} また\n{5} {6} {c-A・} 別\n", encoding="utf-8")
            trans.write_text("{0} 前\n{1} {c-A} 嗨\n{2} 回见\n{3} {c-B} 好\n{4} {c-A} 又\n{5} {c-A・} 别\n",
                             encoding="utf-8")
            result = generate_subtitles(orig, trans, srt)
            self.assertEqual(result["num_entries"], 6)
            self.assertEqual(sorted(result["outputs"]), ["A", "A・", "B", "不明"])
            self.assertFalse(srt.exists())
            read = lambda name: (path / f"a.{name}.srt").read_text(encoding="utf-8")
            self.assertEqual(read("A"), "1\n00:00:01,000 --> 00:00:02,000\n嗨\nやあ\n\n"
                                        "2\n00:00:02,000 --> 00:00:03,000\n回见\nまたね\n\n"
                                        "3\n00:00:04,000 --> 00:00:05,000\n又\nまた\n\n")
            self.assertIn("1\n00:00:03,000 --> 00:00:04,000\n好\nはい", read("B"))
            self.assertIn("别\n別", read("A・"))
            self.assertIn("前\n前", read("不明"))

            untagged = path / "plain.srt"
            orig.write_text("{1} {2} やあ\n", encoding="utf-8")
            trans.write_text("{1} 嗨\n", encoding="utf-8")
            self.assertEqual(generate_subtitles(orig, trans, untagged)["outputs"], {None: str(untagged)})
            self.assertIn("嗨\nやあ", untagged.read_text(encoding="utf-8"))

    def test_aligner_round_trip_and_same_size_mismatch(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            stem = directory / "gem-example-01-ss1.25-t5.75"
            txt = directory / (stem.name + ".txt")
            audio = directory / (stem.name + ".mp3")
            srt = directory / (stem.name + ".srt")
            out = directory / "out.txt"
            audio.touch()
            txt.write_text("{c-A} やあ\n{c-B} …\n{scene-x} またね // [叠音: test]\n", encoding="utf-8")
            self.assertEqual(lyrics_payload(txt), "やあ\nまたね\n")
            self.assertEqual(discover_slices(directory, "gem-example"), [(audio, txt)])
            for body, expected in (
                ("やあ\n\n2\n00:00:02,000 --> 00:00:03,000\nまたね",
                 "{1.50} {2.25} {c-A} やあ\n{3.25} {4.25} {c-B} {scene-x} またね\n"),
                ("またね\n\n2\n00:00:02,000 --> 00:00:03,000\nやあ",
                 "{1.50} {2.25} またね\n{3.25} {4.25} やあ\n"),
            ):
                srt.write_text("1\n00:00:00,250 --> 00:00:01,000\n" + body + "\n", encoding="utf-8")
                write_axis(out, assemble(discover_srt_chunks(directory, "gem-example")))
                self.assertEqual(out.read_text(encoding="utf-8"), expected)
