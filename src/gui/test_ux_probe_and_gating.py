"""Focused tests for async Time Slicer probing and two-stage transcription gating."""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from PyQt5.QtWidgets import QApplication

from src.gui.grouped_log_view import GroupedLogView
from src.gui.segment_bar import SegmentBar
from src.gui.slice_manager import SliceManager, SliceStatus
from src.gui.time_slicer_tab import TimeSlicerTab
from src.gui.transcription_new_tab import TranscriptionNewTab, TranscriptionThread
from src.gui.vad_exp.slicer_preferences import VadSlicerPreferences
from src.gui.vad_exp.timeline_widgets import SLICE_LENGTH_PRESETS
from src.gui.vad_exp_tab import VADExpTab
from src.transcriber_core.audio_size_checker import ProbeInfo, SliceAudioDecision
from src.vad.models import VadPartialAnalysisOutput


_APP = None


def _ensure_app() -> QApplication:
    global _APP
    app = QApplication.instance()
    if app is None:
        _APP = QApplication([])
    else:
        _APP = app
    return _APP


def _wait_until(predicate, timeout: float = 5.0, poll: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(poll)
    QApplication.processEvents()
    return predicate()


class TestSegmentBarLoading(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def setUp(self):
        self.bar = SegmentBar(mode="time_slicer")
        self.bar.resize(400, 30)
        self.bar.show()
        QApplication.processEvents()

    def tearDown(self):
        self.bar.set_loading(False)
        self.bar.close()
        self.bar.deleteLater()
        QApplication.processEvents()

    def test_loading_toggle_and_auto_clear_on_set_segments(self):
        self.assertFalse(self.bar.is_loading())
        self.assertFalse(self.bar._loading_timer.isActive())

        self.bar.set_loading(True, "Loading media info...")
        self.assertTrue(self.bar.is_loading())
        self.assertTrue(self.bar._loading_timer.isActive())
        # Trigger repaint and timer tick without errors
        self.bar._on_loading_tick()
        self.bar.repaint()
        QApplication.processEvents()

        # set_segments should automatically clear loading state and stop timer
        self.bar.set_segments([(0, 600), (600, 300)])
        self.assertFalse(self.bar.is_loading())
        self.assertFalse(self.bar._loading_timer.isActive())
        self.assertEqual(len(self.bar.segments), 2)


class TestTimeSlicerAsyncProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def setUp(self):
        self.tab = TimeSlicerTab()

    def tearDown(self):
        # Wait briefly for any background probe thread to finish before tearing down
        _wait_until(lambda: len(self.tab._probe_threads) == 0, timeout=3.0)
        self.tab.close()
        self.tab.deleteLater()
        QApplication.processEvents()

    def test_async_probe_sets_loading_and_ignores_stale_results(self):
        gate_a = threading.Event()
        gate_b = threading.Event()

        info_a = ProbeInfo(
            duration=1800.0,
            audio_bitrate=128000,
            codec_name="aac",
            file_ext=".m4a",
            bitrate_reliable=True,
            can_copy_codec=True,
            bitrate_source="stream",
        )
        info_b = ProbeInfo(
            duration=300.0,
            audio_bitrate=96000,
            codec_name="aac",
            file_ext=".m4a",
            bitrate_reliable=True,
            can_copy_codec=True,
            bitrate_source="stream",
        )

        def fake_probe(path):
            if path == "file_a.m4a":
                gate_a.wait(timeout=3.0)
                return info_a
            if path == "file_b.m4a":
                gate_b.wait(timeout=3.0)
                return info_b
            raise ValueError(f"Unexpected path: {path}")

        with patch("src.gui.time_slicer_tab.probe_info_from_file", side_effect=fake_probe):
            # Start probing A (slow) -> UI returns immediately with loading state
            self.tab.current_file_path = "file_a.m4a"
            self.tab.update_file_info()
            self.assertTrue(self.tab.segment_bar.is_loading())
            self.assertIn("Probing", self.tab.file_length_label.text())

            # Before A finishes, drop B -> B supersedes A
            self.tab.current_file_path = "file_b.m4a"
            self.tab.update_file_info()
            self.assertTrue(self.tab.segment_bar.is_loading())

            # Let B finish first
            gate_b.set()
            self.assertTrue(
                _wait_until(lambda: not self.tab.segment_bar.is_loading(), timeout=3.0)
            )
            self.assertEqual(self.tab.file_duration, 300.0)
            self.assertEqual(len(self.tab.segment_bar.segments), 1)

            # Now let stale A finish; it must NOT overwrite B's state
            gate_a.set()
            self.assertTrue(
                _wait_until(lambda: len(self.tab._probe_threads) == 0, timeout=3.0)
            )
            self.assertEqual(self.tab.file_duration, 300.0)
            self.assertEqual(self.tab.file_audio_bitrate, 96000)

    def test_async_probe_failure_clears_loading_and_shows_error(self):
        def fake_probe(_path):
            raise RuntimeError("corrupt media")

        with patch("src.gui.time_slicer_tab.probe_info_from_file", side_effect=fake_probe):
            self.tab.current_file_path = "broken.mp4"
            self.tab.update_file_info()
            self.assertTrue(
                _wait_until(lambda: not self.tab.segment_bar.is_loading(), timeout=3.0)
            )
            self.assertEqual(self.tab.file_duration, 0)
            self.assertEqual(self.tab.segment_bar.segments, [])
            self.assertIn("corrupt media", self.tab.file_length_label.text())


class TestGroupedLogViewInitialStatus(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def test_ensure_slice_tab_defaults_to_selected(self):
        view = GroupedLogView()
        try:
            tab_idx = view.ensure_slice_tab(0, 0, 600)
            meta = view.tab_bar._tab_meta.get(tab_idx)
            self.assertIsNotNone(meta)
            self.assertEqual(meta[0], SliceStatus.SELECTED.value)
        finally:
            view.close()
            view.deleteLater()
            QApplication.processEvents()


class TestGeminiTabGating(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def test_select_gemini_and_block_300_second_slice_before_launch(self):
        import yaml

        config = yaml.safe_load((REPO_ROOT / "config.example.yaml").read_text(encoding="utf-8"))
        config["open_in"] = []
        with (
            patch.object(TranscriptionNewTab, "_load_config", return_value=config),
            patch("src.gui.transcription_new_tab.WhisperTranscriber"),
            patch("src.gui.transcription_new_tab.show_flying_message") as message,
            patch("src.gui.components.model_selector.model_selector_popup.ModelSelectorPopup._load_config",
                  lambda popup: setattr(popup, "_config", config)),
        ):
            tab = TranscriptionNewTab()
            try:
                self.assertTrue(tab.llm_card.isHidden())
                self.assertTrue(tab.model_selector.set_selection("gemini-4-hydrogen", "aihubmix"))
                tab._on_model_changed("gemini-4-hydrogen", "aihubmix")
                self.assertFalse(tab.llm_card.isHidden())
                self.assertEqual(tab.llm_card.get_batch_size(), 1)
                tab.llm_card.batch_size.setCurrentIndex(2)
                tab.update_from_other_tab({"file_path": "example.webm", "duration": 330, "slices": [(0, 300), (300, 30)]})
                tab.start_transcription()
                self.assertIn("shorter than 300s", message.call_args.args[1])
                self.assertFalse(tab.transcription_in_progress)
                self.assertIn("#1", tab.check_status_label.text())
                tab.segment_bar.slice_manager.set_slice_actual_start(0, 1)
                self.assertFalse(tab._show_gemini_validation())
                fake_config = type("Config", (), {"api_scheme": "google-gemini", "token": "fake"})()
                with patch("src.gui.transcription_new_tab.ModelResolver.resolve", return_value=fake_config), \
                     patch("src.gui.transcription_new_tab.LLMAudioTranscriber") as core_class:
                    core = core_class.return_value
                    core.prefix = "gem-test"

                    def complete(indices, *, status, on_token, **_):
                        for index in indices:
                            on_token(index, "{c-A} ")
                            on_token(index, "テスト")
                            status(index, "done")
                        return "mock-results"

                    core.run.side_effect = complete
                    tab.start_transcription()
                    self.assertTrue(_wait_until(lambda: not tab.transcription_in_progress))
                    tab.transcription_thread.wait(2000)
                    self.assertEqual(core_class.call_args.kwargs["batch_size"], 3)
                    self.assertIn("batch_size=3", tab.log_view.tabs.widget(0).toPlainText())
                    self.assertEqual(tab.last_result_dir, "mock-results")
                    self.assertEqual(tab.segment_bar.slice_manager.get_slice_status(0), SliceStatus.DONE)
                    self.assertEqual(tab.log_view.tabs.widget(1).toPlainText(), "{c-A} テスト")
            finally:
                tab.close()
                tab.deleteLater()
                QApplication.processEvents()


class TestVadHardSliceGating(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def test_hard_cut_updates_are_sorted_deduplicated_and_keep_export_under_300(self):
        tab = VADExpTab()
        try:
            row = tab.timeline_panel.method_rows[0]
            tab.active_auto_row = row
            tab.current_request_context = {"purpose": "auto_slice", "row": row, "hard_limit": True}
            for cut in (597.5, 298.5, 298.5):
                tab._on_partial_update(tab.parse_generation, VadPartialAnalysisOutput(confirmed_cut_sec=cut))
            self.assertEqual(row.track_widget.confirmed_cuts, [299, 598])
            self.assertEqual(row.track_widget.get_slices(896.5), [(0, 299), (299, 299), (598, 299)])
        finally:
            tab.close()
            tab.deleteLater()
            QApplication.processEvents()

    def test_five_minute_preset_roundtrips_with_lookaround(self):
        import yaml

        self.assertEqual(SLICE_LENGTH_PRESETS, ("~10min", "<5min", "<3min", "<1min", "<30s"))
        with tempfile.TemporaryDirectory() as temp:
            prefs = VadSlicerPreferences()
            prefs._storage_path = Path(temp) / "prefs.yaml"
            prefs.save_slice_length_preset("<5min")
            self.assertEqual(prefs.load_slice_length_preset(), "<5min")
            data = yaml.safe_load(prefs._storage_path.read_text(encoding="utf-8"))
            self.assertEqual(data["lookaround"]["<5min"], {"before_seconds": 60, "after_seconds": 0})


class _FakeTranscriber:
    def __init__(
        self,
        tmp_dir: Path,
        prepare_fn=None,
        api_fn=None,
    ):
        self.tmp_dir = tmp_dir
        self.prepare_fn = prepare_fn
        self.api_fn = api_fn

    def prepare_audio_segment(
        self,
        input_file,
        display_start,
        actual_start,
        duration,
        log_callback=None,
        progress_callback=None,
        perturbation_seed=None,
        needs_transcoding=False,
        target_bitrate=128000,
        output_format=None,
        preserve_audio_clips=False,
        stop_flag=None,
    ):
        seg_path = self.tmp_dir / f"seg_{display_start}.m4a"
        seg_path.write_bytes(b"audio")
        if self.prepare_fn is not None:
            res = self.prepare_fn(display_start, stop_flag)
            if res is False:
                return None
        return {
            "audio_segment": seg_path,
            "result_dir": self.tmp_dir,
            "result_file": self.tmp_dir / f"seg_{display_start}.json",
            "duration": duration,
            "actual_start": actual_start,
            "display_start": display_start,
        }

    def transcribe_prepared(
        self,
        prepared,
        cleanup_tmp=True,
        log_callback=None,
        dry_run=False,
    ):
        if self.api_fn is not None:
            self.api_fn(prepared["display_start"])
        if cleanup_tmp:
            p = Path(prepared["audio_segment"])
            if p.exists():
                p.unlink()
        return {"result": {"text": "ok"}, "result_dir": str(self.tmp_dir)}


def _build_slice_manager(count: int) -> tuple[SliceManager, list, list]:
    sm = SliceManager()
    slices = [(i * 100, 100) for i in range(count)]
    sm.set_slices(slices)
    for i in range(count):
        sm.set_slice_status(i, SliceStatus.SELECTED)
        sm.set_audio_decision(
            i,
            SliceAudioDecision(
                mode="copy",
                output_format="m4a",
                target_bitrate=128000,
                estimated_size=1024,
            ),
        )
    slices_with_offsets = [((i * 100, 100), i * 100) for i in range(count)]
    indices = list(range(count))
    return sm, slices_with_offsets, indices


class TestTwoStageConcurrencyGating(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def test_two_stage_bounds_and_selected_backlog(self):
        """With 12 slices and concurrency=3, Stage 1 <= 3 and Stage 2 <= 3 throughout."""
        concurrency = 3
        total = 12
        sm, slices_with_offsets, indices = _build_slice_manager(total)

        lock = threading.Lock()
        api_started = []
        api_release_gate = threading.Event()
        stage1_peak = 0
        stage2_peak = 0
        active_api_now = 0

        def sample_bounds():
            nonlocal stage1_peak, stage2_peak
            statuses = [sm.get_slice_status(i) for i in range(total)]
            s1 = sum(
                1
                for st in statuses
                if st
                in (
                    SliceStatus.WAITING_TRANSCODE,
                    SliceStatus.TRANSCODING,
                    SliceStatus.TRANSCODED,
                )
            )
            s2 = sum(1 for st in statuses if st == SliceStatus.TRANSCRIBING)
            stage1_peak = max(stage1_peak, s1)
            stage2_peak = max(stage2_peak, s2)

        def on_prepare(_display_start, _stop_flag):
            with lock:
                sample_bounds()
            time.sleep(0.01)

        def on_api(display_start):
            nonlocal active_api_now
            with lock:
                active_api_now += 1
                api_started.append(display_start // 100)
                sample_bounds()
            api_release_gate.wait(timeout=3.0)
            with lock:
                active_api_now -= 1

        with tempfile.TemporaryDirectory() as tmp:
            transcriber = _FakeTranscriber(Path(tmp), prepare_fn=on_prepare, api_fn=on_api)
            thread = TranscriptionThread(
                transcriber=transcriber,
                file_path="dummy.m4a",
                slices_with_offsets=slices_with_offsets,
                slice_indices=indices,
                slice_manager=sm,
                concurrency=concurrency,
                api_delay=0,
                transcode_workers=2,
            )
            finished = []
            thread.finished_signal.connect(lambda ok, _d: finished.append(ok))
            thread.start()

            # Wait until Stage 2 is full (3 API calls in flight) and Stage 1 buffer fills (3 ready)
            self.assertTrue(_wait_until(lambda: len(api_started) == concurrency, timeout=3.0))
            time.sleep(0.15)
            QApplication.processEvents()

            statuses = [sm.get_slice_status(i) for i in range(total)]
            # At most concurrency in Stage 2 and at most concurrency in Stage 1;
            # remaining 6 slices MUST still be SELECTED (not yellow/transcoding/transcoded).
            in_stage2 = sum(1 for st in statuses if st == SliceStatus.TRANSCRIBING)
            in_stage1 = sum(
                1
                for st in statuses
                if st
                in (
                    SliceStatus.WAITING_TRANSCODE,
                    SliceStatus.TRANSCODING,
                    SliceStatus.TRANSCODED,
                )
            )
            still_selected = sum(1 for st in statuses if st == SliceStatus.SELECTED)
            self.assertEqual(in_stage2, concurrency)
            self.assertLessEqual(in_stage1, concurrency)
            self.assertEqual(still_selected, total - in_stage1 - in_stage2)
            self.assertGreaterEqual(still_selected, total - 2 * concurrency)

            # Release API gate and let all 12 complete
            api_release_gate.set()
            self.assertTrue(_wait_until(lambda: len(finished) == 1, timeout=5.0))
            thread.wait(2000)

            self.assertEqual(finished, [True])
            self.assertLessEqual(stage1_peak, concurrency)
            self.assertLessEqual(stage2_peak, concurrency)
            for i in range(total):
                self.assertEqual(sm.get_slice_status(i), SliceStatus.DONE)

    def test_min_heap_dispatches_ready_slices_in_index_order_without_hol_blocking(self):
        """Simultaneously ready slices dispatch in ascending index order,
        while a slow slice 0 does not block an already-ready slice 1."""
        sm, slices_with_offsets, indices = _build_slice_manager(4)
        slice0_gate = threading.Event()
        api_order = []
        lock = threading.Lock()

        def on_prepare(display_start, _stop_flag):
            idx = display_start // 100
            if idx == 0:
                # Slow transcode for slice 0
                slice0_gate.wait(timeout=3.0)
            else:
                # Fast copy for slices 1, 2, 3 (stagger slightly so 1,2,3 finish together)
                time.sleep(0.02)

        def on_api(display_start):
            idx = display_start // 100
            with lock:
                api_order.append(idx)
            if idx == 1:
                # Once slice 1 reaches API (proving no HOL blocking), release slice 0
                slice0_gate.set()
            time.sleep(0.05)

        with tempfile.TemporaryDirectory() as tmp:
            transcriber = _FakeTranscriber(Path(tmp), prepare_fn=on_prepare, api_fn=on_api)
            thread = TranscriptionThread(
                transcriber=transcriber,
                file_path="dummy.m4a",
                slices_with_offsets=slices_with_offsets,
                slice_indices=indices,
                slice_manager=sm,
                concurrency=4,
                api_delay=0.1,
                transcode_workers=4,
            )
            finished = []
            thread.finished_signal.connect(lambda ok, _d: finished.append(ok))
            thread.start()
            self.assertTrue(_wait_until(lambda: len(finished) == 1, timeout=5.0))
            thread.wait(2000)

            self.assertEqual(finished, [True])
            # Slice 1 bypassed slow slice 0, then slice 0 beat slices 2 & 3 via min-heap
            self.assertEqual(api_order[0], 1)
            self.assertEqual(api_order[1:], [0, 2, 3])

    def test_stop_cleans_up_buffered_temp_files(self):
        """Stopping while slices sit in ready_heap cleans up their temp files cleanly."""
        sm, slices_with_offsets, indices = _build_slice_manager(6)
        api_started = threading.Event()
        api_release = threading.Event()

        def on_api(_display_start):
            api_started.set()
            api_release.wait(timeout=2.0)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            transcriber = _FakeTranscriber(tmp_path, api_fn=on_api)
            thread = TranscriptionThread(
                transcriber=transcriber,
                file_path="dummy.m4a",
                slices_with_offsets=slices_with_offsets,
                slice_indices=indices,
                slice_manager=sm,
                concurrency=2,
                api_delay=10,  # keeps buffered slices in ready_heap
                transcode_workers=2,
            )
            finished = []
            thread.finished_signal.connect(lambda ok, _d: finished.append(ok))
            thread.start()

            self.assertTrue(api_started.wait(timeout=3.0))
            # Give prepare pool time to buffer slices in ready_heap
            time.sleep(0.15)

            thread.stop_requested = True
            api_release.set()

            self.assertTrue(_wait_until(lambda: len(finished) == 1, timeout=5.0))
            thread.wait(2000)
            self.assertEqual(finished, [False])
            # All temporary .m4a files should be cleaned up
            leftover = list(tmp_path.glob("*.m4a"))
            self.assertEqual(leftover, [])


if __name__ == "__main__":
    unittest.main()
