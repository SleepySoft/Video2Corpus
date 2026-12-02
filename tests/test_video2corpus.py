import hashlib
from contextlib import closing
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import struct
import subprocess
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch
import wave

from video2corpus import bundled
from video2corpus.online import (
    Collection, Entry, LinkPreview, entries_from_info, entry_key, inspect_link, local_entries, materialize, matching_track,
    preview_from_bilibili, worker as online_worker,
)
from video2corpus.pipeline import Options, run
from video2corpus.progress import Progress
from video2corpus.runtime import StudyError
from video2corpus.subtitles import Cue, align, on_audio_axis, parse, segments
from video2corpus.translation import valid_items


@unittest.skipUnless(find_spec("PySide6"), "requires PySide6")
class PreviewSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        with patch.dict(os.environ, {"QT_QPA_PLATFORM": os.environ.get("QT_QPA_PLATFORM", "offscreen")}):
            cls.app = QApplication.instance() or QApplication([])

    def test_collection_replaces_standalone_duplicates_in_platform_order(self):
        from PySide6.QtCore import Qt
        from video2corpus.link_preview import PreviewDialog

        a = Entry("https://www.bilibili.com/video/BV1a", "A")
        b = Entry("https://www.bilibili.com/video/BV1b", "B")
        c = Entry("https://www.bilibili.com/video/BV1c", "C")
        b1 = Entry(b.locator + "?p=1", "B P1")
        b2 = Entry(b.locator + "?p=2", "B P2")
        first = Entry("https://example.com/first", "First")
        last = Entry("https://example.com/last", "Last")
        season = Collection("1", "Course", (a, b, c))
        dialog = PreviewDialog([
            (1, first.locator, LinkPreview("First", (first,), first)),
            (2, b2.locator, LinkPreview("B", (b1, b2), b2, 2, season)),
            (3, c.locator, LinkPreview("C", (c,), c, 1, season)),
            (4, last.locator, LinkPreview("Last", (last,), last)),
        ], set())
        group = dialog.groups[season.id]
        b_row = dialog.tree.topLevelItem(1)
        c_row = dialog.tree.topLevelItem(2)
        self.assertEqual(dialog.selected_entries(), [first, b2, c, last])
        group.setCheckState(0, Qt.CheckState.Checked)
        self.assertEqual(dialog.selected_entries(), [first, a, b, c, b2, last])
        self.assertTrue(b_row.child(0).isDisabled())
        self.assertFalse(b_row.child(1).isDisabled())
        self.assertTrue(c_row.child(0).isDisabled())

        group.child(2).setCheckState(0, Qt.CheckState.Unchecked)
        self.assertFalse(c_row.child(0).isDisabled())
        self.assertEqual(dialog.selected_entries(), [first, a, b, b2, c, last])
        group.setCheckState(0, Qt.CheckState.Unchecked)
        self.assertFalse(b_row.child(0).isDisabled())
        self.assertEqual(dialog.selected_entries(), [first, b2, c, last])

    def test_desktop_retry_overrides_saved_ollama_with_blank_setting(self):
        from types import SimpleNamespace

        from video2corpus.desktop_window import Window

        window = SimpleNamespace(
            table=SimpleNamespace(currentRow=lambda: 0),
            items=[SimpleNamespace(result=SimpleNamespace(run_id="previous-run"))],
            defaults=lambda: SimpleNamespace(ollama_model=None, output=Path("output")),
            root=Path("."),
        )
        worker = SimpleNamespace(cancel=Event(), notice=Mock(), completed=Mock())
        window.begin = lambda work, _rows: work(worker)
        with patch("video2corpus.desktop_window.run") as retry:
            Window.retry_translation(window)
        self.assertEqual(retry.call_args.kwargs["ollama_override"], "")
        self.assertEqual(retry.call_args.kwargs["queue_output"], (Path("output"), 1))

    def test_desktop_uses_project_or_portable_output_instead_of_legacy_default(self):
        import sys

        from video2corpus.desktop_window import Window

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            window = Window(root)
            window.settings.setValue("output", str(Path.home() / "VideoStudy Library"))
            self.assertEqual(window.output_folder(), Path(__file__).resolve().parents[1] / "output")
            with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(root / "VideoStudy.exe")):
                self.assertEqual(window.output_folder(), root / "output")
                window.settings.setValue("output", str(root / "custom"))
                self.assertEqual(window.output_folder(), root / "custom")
            window.close()

    def test_desktop_uses_list_row_number_when_earlier_row_is_unchecked(self):
        from types import SimpleNamespace

        from PySide6.QtCore import Qt
        from video2corpus.desktop_window import Window

        with tempfile.TemporaryDirectory() as temp:
            window = Window(Path(temp))
            window.append_entries([Entry("first.mp4", "first.mp4"), Entry("second.mp4", "second.mp4")])
            window.table.item(0, 0).setCheckState(Qt.CheckState.Unchecked)
            worker = SimpleNamespace(cancel=Event(), notice=Mock(), completed=Mock())
            with patch.object(window, "begin", side_effect=lambda work, _rows: work(worker)):
                with patch("video2corpus.desktop_window.run") as process:
                    window.start_queue()
            options = process.call_args.args[0]
            self.assertEqual((options.queue_number, options.display_title), (2, "second"))
            window.close()

    def test_desktop_row_progress_bar_stays_centered(self):
        from PySide6.QtWidgets import QProgressBar

        from video2corpus.desktop_window import Window

        with tempfile.TemporaryDirectory() as temp:
            window = Window(Path(temp))
            self.addCleanup(window.close)
            window.append_entries([Entry("lesson.mp4", "lesson.mp4")])
            window.show()
            table = window.table
            cell = table.cellWidget(0, 4)
            assert cell is not None
            bar = cell.findChild(QProgressBar)
            assert bar is not None
            for height, width in ((35, 115), (52, 150)):
                table.setRowHeight(0, height)
                table.setColumnWidth(4, width)
                self.app.processEvents()
                center = bar.mapTo(table.viewport(), bar.rect().center())
                expected = table.visualRect(table.model().index(0, 4)).center()
                self.assertLessEqual(abs(center.x() - expected.x()), 1)
                self.assertLessEqual(abs(center.y() - expected.y()), 1)
            window.set_percent(0, 47)
            self.assertEqual(bar.value(), 47)
            window.close()


class SubtitleTests(unittest.TestCase):
    def test_source_can_still_merge_when_one_translation_spans_two_cues(self):
        source = [Cue("1", 0, 1000, "One"), Cue("2", 1200, 2000, "sentence")]
        target = [Cue("1", 0, 2000, "One translation")]
        units = segments(source, "track", "en", target_cues=target)
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["source_text"], "One sentence")
        self.assertEqual(align(units, target)[0]["text"], "One translation")
        self.assertEqual(units, segments(source, "track", "en"))

    def test_vtt_strips_markup_without_stripping_encoded_literal_text(self):
        text = ("WEBVTT\n\n00:00.000 --> 00:01.000\n"
                "<v Alice><i>Tom &amp; Jerry</i> <00:00.500><c.yellow>&lt;b&gt;</c>\n\n"
                "00:01.200 --> 00:02.000\n<v Bob>Next\n\n"
                "00:02.000 --> 00:03.000\n<i></i>\n")
        cues, warnings = parse(text, vtt=True)
        self.assertEqual([cue.text for cue in cues], ["Tom & Jerry <b>", "Next"])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(len(segments(cues, "track", "en")), 2)

    def test_rounding_does_not_export_zero_duration_asr_cue(self):
        mapped, warnings = on_audio_axis([Cue("1", 250, 250, "unplayable")], 0, 1000)
        self.assertEqual(mapped, [])
        self.assertEqual(warnings, ["1 subtitle cues have no positive duration"])

    def test_vtt_does_not_invent_word_times_or_duplicate_target(self):
        cues, warnings = parse(
            "WEBVTT\n\nNOTE skip me\n\n00:01.000 --> 00:02.000\nFirst. Second.\n\n"
            "cue-id\n00:02.000 --> 00:03.000 align:start\nThird.\n", vtt=True)
        self.assertEqual(warnings, [])
        units = segments(cues, "track", "en")
        self.assertEqual([(u["start_ms"], u["end_ms"]) for u in units], [(1000, 2000), (2000, 3000)])
        self.assertEqual(units[0]["source_text"], "First. Second.")
        values = align(units, [Cue("1", 1000, 3000, "One translation for both")])
        self.assertEqual([x["status"] for x in values], ["low_confidence", "low_confidence"])

    def test_translation_rejects_duplicate_unknown_and_blank_ids(self):
        self.assertEqual(valid_items([{"id": "a", "text": "first"}, {"id": "a", "text": "again"},
                                      {"id": "b", "text": " "}, {"id": "c", "text": "ok"}],
                                     {"a", "b", "c"}), {"c": "ok"})
        self.assertEqual(valid_items([{"id": "other", "text": "not requested"}], {"a"}), {})


class ImportTests(unittest.TestCase):
    def test_bilibili_preview_keeps_parts_separate_from_collection(self):
        data = {"bvid": "BV1test", "title": "Lessons",
                "pages": [{"page": i, "part": f"Lesson {i}"} for i in range(1, 4)]}
        self.assertIsNone(preview_from_bilibili(data, None).collection)
        self.assertEqual(preview_from_bilibili(data, None).warning, "")
        self.assertEqual(preview_from_bilibili(data, None).current_part, 1)
        data["ugc_season"] = {"id": 42, "title": "Course", "sections": [{"episodes": [
            {"bvid": "BV1test", "title": "Lessons"}, {"bvid": "BV2test", "title": "Exercises"},
        ]}]}
        preview = preview_from_bilibili(data, "03")
        self.assertEqual(preview.current_part, 3)
        self.assertEqual(preview.default, preview.entries[2])
        self.assertIsNotNone(preview.collection)
        assert preview.collection is not None
        self.assertEqual(preview.collection.id, "42")
        self.assertEqual(len(preview.collection.entries), 2)
        self.assertEqual(entry_key(preview.entries[0]), entry_key(preview.collection.entries[0]))
        self.assertEqual(entry_key(Entry("https://m.bilibili.com/video/BV1test/?p=01&foo=2", "")),
                         entry_key(preview.entries[0]))
        self.assertNotEqual(entry_key(preview.entries[2]), entry_key(preview.collection.entries[0]))
        for invalid in ("4", "0", "", "abc"):
            with self.subTest(page=invalid), self.assertRaises(StudyError):
                preview_from_bilibili(data, invalid)
        data["ugc_season"] = {"id": 42, "title": "Course"}
        self.assertIn("未确认", preview_from_bilibili(data, None).warning)

    @unittest.skipUnless(find_spec("yt_dlp"), "requires yt-dlp")
    def test_preview_fallback_does_not_download_or_silently_change_part(self):
        base = "https://www.bilibili.com/video/av123"
        with (
            tempfile.TemporaryDirectory() as temp,
            patch("video2corpus.online.bilibili_metadata", side_effect=StudyError("unavailable")),
            patch("yt_dlp.YoutubeDL", autospec=True) as downloader,
        ):
            extract = downloader.return_value.__enter__.return_value.extract_info
            extract.return_value = {"id": "BV1test_p2", "title": "Second lesson"}
            online_worker("preview", base + "?p=2", temp, "auto", "zh-Hans")
            extract.assert_called_once_with(base + "?p=2", download=False)
            preview = json.loads((Path(temp) / "online.json").read_bytes())
            self.assertIn("合集信息未确认", preview["warning"])
            self.assertEqual(preview["default"]["locator"], "https://www.bilibili.com/video/BV1test?p=2")
            with self.assertRaisesRegex(StudyError, "无法确认链接指定的 P3"):
                online_worker("preview", base + "?p=3", temp, "auto", "zh-Hans")

    @unittest.skipUnless(find_spec("yt_dlp"), "requires yt-dlp")
    def test_explicit_playlist_requires_manual_selection(self):
        url = "https://example.com/playlist"
        with tempfile.TemporaryDirectory() as temp, patch("yt_dlp.YoutubeDL", autospec=True) as downloader:
            extract = downloader.return_value.__enter__.return_value.extract_info
            extract.return_value = {"title": "List", "entries": [
                {"url": "https://example.com/video?token=keep", "title": "One"},
            ]}
            online_worker("preview", url, temp, "auto", "zh-Hans")
            extract.assert_called_once_with(url, download=False)
            preview = json.loads((Path(temp) / "online.json").read_bytes())
            self.assertIsNone(preview["default"])
            self.assertEqual(preview["entries"][0]["locator"], "https://example.com/video?token=keep")

    def test_collection_deduplicates_tracking_links_but_keeps_distinct_parts(self):
        playlist = {"title": "Lessons", "entries": [
            {"url": "https://www.bilibili.com/video/BV1test?p=1&spm_id_from=tracking"},
            {"url": "https://www.bilibili.com/video/BV1test/?p=1"},
            {"url": "https://www.bilibili.com/video/BV1test?p=2"},
            {"url": "file:///C:/test.mp4"},
        ]}
        result = entries_from_info(playlist, "https://www.bilibili.com/video/BV1test")
        self.assertEqual([entry["title"] for entry in result], ["Lessons · P1", "Lessons · P2"])
        self.assertEqual([entry["locator"].split("?")[-1] for entry in result], ["p=1", "p=2"])
        self.assertEqual(matching_track({"zh-TW": [], "ai-zh": []}, "zh-Hans"), "ai-zh")
        self.assertIsNone(matching_track({"zh-TW": []}, "zh-Hans"))

    def test_folder_and_explicit_file_are_deduplicated_and_find_sidecars(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            lesson = root / "lesson.mp4"
            lesson.touch()
            source, target = root / "lesson.en.srt", root / "lesson.zh-Hans.vtt"
            source.touch()
            target.touch()
            (root / "second.wav").touch()
            entries = local_entries([temp, str(lesson)])
            self.assertEqual([item.title for item in entries], ["lesson.mp4", "second.wav"])
            options = materialize(entries[0], Options(root, root / "out", source_language="en"), root, Event())
            self.assertEqual((options.subtitle, options.target_subtitle), (source, target))


BIN = Path(os.environ["VIDEO2CORPUS_TEST_FFMPEG_BIN"]) if "VIDEO2CORPUS_TEST_FFMPEG_BIN" in os.environ else None
FFMPEG = str(BIN / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")) if BIN else shutil.which("ffmpeg")


@unittest.skipUnless(FFMPEG and (BIN or shutil.which("ffprobe")), "FFmpeg/ffprobe unavailable")
class MediaTests(unittest.TestCase):
    def setUp(self):
        self.root_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.root_dir.cleanup)
        self.root = Path(self.root_dir.name).resolve()
        self.state = self.root / "state"
        self.output = self.root / "output"
        self.audio = self.root / "media.wav"
        with wave.open(str(self.audio), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            stream.writeframes(b"".join(struct.pack("<h", round(5000 * math.sin(i / 10))) for i in range(48000)))
        self.source = self.root / "source.srt"
        self.source.write_text("1\n00:00:00,250 --> 00:00:01,000\n<script>alert(1)</script> Hello.\n\n"
                               "2\n00:00:01,500 --> 00:00:02,500\nGoodbye.\n", encoding="utf-8")
        self.target = self.root / "target.vtt"
        self.target.write_text("WEBVTT\n\n00:00.250 --> 00:01.000\nHello translated\n", encoding="utf-8")

    def process(self, options=None, **kwargs):
        return run(options, self.state, Event(), lambda _: None, **kwargs)

    def test_numbered_publication_reuses_matching_result_and_preserves_old_versions(self):
        options = Options(self.audio, self.output, self.source, self.target, ffmpeg_bin=BIN,
                          display_title="Course: Hello/Again?", queue_number=3)
        first = self.process(options)
        self.assertEqual(first.directory, self.output / "003 - Course_ Hello_Again_")
        self.assertEqual(self.process(previous=first.run_id).directory, first.directory)

        self.target.write_text("WEBVTT\n\n00:00.250 --> 00:01.000\nUpdated\n", encoding="utf-8")
        revised = self.process(previous=first.run_id)
        self.assertEqual(revised.directory, self.output / "003 - Course_ Hello_Again_ (2)")
        translation = "translation.zh-Hans.srt"
        self.assertIn("Hello translated", (first.directory / translation).read_text(encoding="utf-8"))
        self.assertIn("Updated", (revised.directory / translation).read_text(encoding="utf-8"))

        imported = self.process(previous=first.run_id, queue_output=(self.root / "other", 1))
        self.assertEqual(imported.directory, self.root / "other" / "001 - Course_ Hello_Again_")

    def test_source_merge_preserves_distinct_aligned_translations(self):
        self.source.write_text("1\n00:00:00,250 --> 00:00:01,000\nHello\n\n"
                               "2\n00:00:01,200 --> 00:00:02,000\nGoodbye\n", encoding="utf-8")
        self.target.write_text("WEBVTT\n\n00:00.250 --> 00:01.000\nFirst\n\n"
                               "00:01.200 --> 00:02.000\nSecond\n", encoding="utf-8")
        options = Options(self.audio, self.output, self.source, self.target, ffmpeg_bin=BIN)
        result = self.process(options)
        corpus = json.loads((result.directory / "corpus.json").read_bytes())
        self.assertEqual([(unit["translation"]["source"], unit["translation"]["text"])
                          for unit in corpus["segments"] if unit["translation"]["status"] == "available"],
                         [("subtitle", "First"), ("subtitle", "Second")])

    def test_bilingual_package_and_checkpoint_recovery(self):
        options = Options(self.audio, self.output, self.source, self.target,
                          source_language="en", ffmpeg_bin=BIN)
        original = self.process(options)
        self.assertEqual((original.status, original.translated, original.total), ("partial_bilingual", 1, 2))
        page = (original.directory / "study.html").read_text(encoding="utf-8")
        self.assertIn('data-start="250" data-end="1000"', page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("Hello translated", (original.directory / "translation.zh-Hans.srt").read_text())
        manifest = json.loads((original.directory / "manifest.json").read_bytes())
        for path, digest in manifest["files"].items():
            self.assertEqual(hashlib.sha256((original.directory / path).read_bytes()).hexdigest(), digest)
        with patch("video2corpus.media.MediaTools.convert", side_effect=AssertionError("unexpected conversion")):
            self.assertEqual(self.process(previous=original.run_id).directory, original.directory)
            self.target.write_text("WEBVTT\n\n00:00.250 --> 00:01.000\nDifferent translation\n", encoding="utf-8")
            updated = self.process(previous=original.run_id)
        self.assertNotEqual(updated.directory, original.directory)
        self.assertIn("Hello translated", (original.directory / "study.html").read_text(encoding="utf-8"))
        with closing(sqlite3.connect(self.state / "state.sqlite3")) as database:
            objects = [self.state / "objects" / row[0] for row in database.execute("SELECT folder FROM stages")]
        audio_cache = next(path / "audio.mp3" for path in objects if (path / "audio.mp3").exists())
        audio_cache.unlink()
        repaired = self.process(previous=updated.run_id)
        self.assertTrue((repaired.directory / "audio.mp3").is_file())
        self.assertTrue((original.directory / "audio.mp3").is_file())

    def test_pipeline_reports_audio_time_and_committed_publish_progress(self):
        events = []
        result = self.process(Options(self.audio, self.output, self.source, ffmpeg_bin=BIN), report=events.append)
        self.assertTrue(any(event.stage == "audio" and event.total == 3000 and event.done > 0 for event in events))
        final = events[-1]
        self.assertEqual(final.stage, "publish")
        self.assertEqual(final.done, final.total)
        self.assertTrue((result.directory / "manifest.json").is_file())

    @unittest.skipUnless(os.environ.get("VIDEO2CORPUS_TEST_MODELS"), "Optional release models unavailable")
    def test_release_model_translates_without_ollama_and_keeps_imported_translation(self):
        root = Path(os.environ["VIDEO2CORPUS_TEST_MODELS"])
        self.source.write_text("1\n00:00:00,250 --> 00:00:01,000\nHello.\n\n"
                               "2\n00:00:01,500 --> 00:00:02,500\nThank you very much.\n", encoding="utf-8")
        options = Options(self.audio, self.output, self.source, self.target,
                          source_language="en", ffmpeg_bin=BIN)
        with patch.object(bundled, "models_dir", return_value=root):
            result = self.process(options)
            self.assertEqual(result.status, "bilingual", result.warnings)
            with patch.object(bundled, "command", side_effect=AssertionError("unexpected translation")):
                self.assertEqual(self.process(options).directory, result.directory)
        corpus = json.loads((result.directory / "corpus.json").read_bytes())
        first, second = [unit["translation"] for unit in corpus["segments"]]
        self.assertEqual((first["source"], first["text"]), ("subtitle", "Hello translated"))
        self.assertEqual(second["source"], "bundled")
        self.assertRegex(second["text"], "[\u4e00-\u9fff]")

    @unittest.skipUnless(os.environ.get("VIDEO2CORPUS_TEST_SPEECH") and os.environ.get("VIDEO2CORPUS_TEST_MODELS"),
                         "Optional speech fixture or release models unavailable")
    def test_release_models_publish_unsubtitled_audio_without_configuration(self):
        models = Path(os.environ["VIDEO2CORPUS_TEST_MODELS"])
        speech = Path(os.environ["VIDEO2CORPUS_TEST_SPEECH"])
        events = []
        with patch.object(bundled, "models_dir", return_value=models):
            result = self.process(Options(speech, self.output, ffmpeg_bin=BIN), report=events.append)
        corpus = json.loads((result.directory / "corpus.json").read_bytes())
        self.assertEqual(result.status, "bilingual", result.warnings)
        self.assertEqual(corpus["source_evidence"]["type"], "asr")
        self.assertTrue(all(unit["translation"]["source"] == "bundled" for unit in corpus["segments"]))
        self.assertTrue(any(event.stage == "asr" and event.total and event.done > 0 for event in events))
        self.assertIn(Progress("translate", result.total, result.total), events)

    def test_audio_offset_and_no_translation(self):
        video = self.root / "offset.mp4"
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=black:s=64x64:d=4",
                        "-itsoffset", "0.5", "-i", str(self.audio), "-c:v", "mpeg4", "-c:a", "alac",
                        str(video)], check=True)
        result = self.process(Options(video, self.output, self.source, ffmpeg_bin=BIN))
        corpus = json.loads((result.directory / "corpus.json").read_bytes())
        self.assertAlmostEqual(corpus["source_offset_ms"], 500, delta=50)
        self.assertAlmostEqual(corpus["segments"][1]["start_ms"], 1000, delta=50)
        self.assertEqual(result.status, "source_only")
        self.assertFalse((result.directory / "translation.zh-Hans.srt").exists())

    def test_unregistered_release_and_missing_source(self):
        options = Options(self.audio, self.output, self.source, ffmpeg_bin=BIN)
        with patch("video2corpus.pipeline.export.publish_files", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.process(options)
        self.assertEqual(list(self.output.iterdir()), [])
        restored = self.process()
        with closing(sqlite3.connect(self.state / "state.sqlite3")) as database, database:
            database.execute("DELETE FROM releases WHERE path=?", (str(restored.directory),))
        self.assertNotEqual(self.process().directory, restored.directory)
        with self.assertRaisesRegex(StudyError, "No usable source subtitle"):
            self.process(Options(self.audio, self.output, ffmpeg_bin=BIN))

    def test_translation_retries_and_keeps_valid_results(self):
        requests = []

        def fake_request(_method, endpoint, payload=None):
            if endpoint == "/api/tags":
                return {"models": [{"name": "local:latest", "digest": "sha256:example"}]}
            if endpoint == "/api/show":
                return {"model_info": {"architecture": "example"}}
            inputs = json.loads(payload["prompt"])["items"]
            requests.append(inputs)
            index = 0 if len(requests) == 1 else 1
            return {"response": json.dumps({"items": [{"id": inputs[index]["id"], "text": "translated"}]})}

        options = Options(self.audio, self.output, self.source, ffmpeg_bin=BIN, ollama_model="local")
        with patch("video2corpus.translation.request", side_effect=fake_request):
            first = self.process(options)
            second = self.process(previous=first.run_id)
            third = self.process(previous=second.run_id)
        self.assertEqual((first.translated, second.translated, third.translated), (1, 2, 2))
        self.assertEqual(second.directory, third.directory)
        self.assertEqual(len(requests), 2)

    @unittest.skipUnless(find_spec("yt_dlp"), "Optional online dependency unavailable")
    def test_direct_media_url_downloads_and_reuses_checkpoints(self):
        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, _format, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(self.root))) as server:
            serving = Thread(target=server.serve_forever)
            serving.start()
            try:
                url = f"http://127.0.0.1:{server.server_port}/{self.audio.name}"
                entries = inspect_link(url, Event())
                defaults = Options(self.audio, self.output, self.source, ffmpeg_bin=BIN)
                events = []
                options = materialize(entries[0], defaults, self.state, Event(), events.append)
                self.assertIn(Progress("download", self.audio.stat().st_size, self.audio.stat().st_size), events)
                first = self.process(options)
                self.assertEqual(first.status, "source_only")
                with patch("video2corpus.online.invoke", side_effect=AssertionError("unexpected download")):
                    again = materialize(entries[0], defaults, self.state, Event())
                self.assertEqual(again.input, options.input)
            finally:
                server.shutdown()
                serving.join()
