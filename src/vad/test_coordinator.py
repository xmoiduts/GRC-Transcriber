import sys
import threading
import time
import unittest
from pathlib import Path

import numpy as np


SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import vad.coordinator as coordinator_module
from vad.auto_slicer import build_auto_slice_probe_plan, get_slice_length_preset
from vad.coordinator import (
    ChunkedVadCoordinator,
    ParallelAutoSliceCoordinator,
    ParallelVadConfig,
    _align_strength_patch_range,
    _covered_ratio,
)
from vad.models import SpeechSegment, VadAnalysisRequest, VadTimeRange
from vad.store import InMemoryVadResultStore


class TestChunkedVadCoordinator(unittest.TestCase):
    def test_should_use_parallel_requires_long_full_pipeline(self):
        request = VadAnalysisRequest(
            media_path="demo.wav",
            time_range=VadTimeRange(0.0, 1800.0),
            media_duration_sec=1800.0,
            include_amplitude=True,
            include_vad=True,
        )
        config = ParallelVadConfig(
            parallel_workers=4,
            slice_minutes=2,
            parallel_min_duration_seconds=900,
        )

        self.assertTrue(ChunkedVadCoordinator.should_use_parallel(request, config))

        vad_only_request = VadAnalysisRequest(
            media_path="demo.wav",
            time_range=VadTimeRange(0.0, 1800.0),
            media_duration_sec=1800.0,
            include_amplitude=False,
            include_vad=True,
        )
        self.assertFalse(ChunkedVadCoordinator.should_use_parallel(vad_only_request, config))

        short_request = VadAnalysisRequest(
            media_path="demo.wav",
            time_range=VadTimeRange(0.0, 600.0),
            media_duration_sec=600.0,
            include_amplitude=True,
            include_vad=True,
        )
        self.assertFalse(ChunkedVadCoordinator.should_use_parallel(short_request, config))

    def test_align_strength_patch_range_snaps_to_strength_bins(self):
        aligned = _align_strength_patch_range(
            time_range=VadTimeRange(1.01, 3.99),
            media_duration_sec=10.0,
            points_per_second=4,
        )

        self.assertIsNotNone(aligned)
        self.assertEqual(aligned.start_index, 4)
        self.assertEqual(aligned.time_range.start_sec, 1.0)
        self.assertEqual(aligned.time_range.end_sec, 4.0)

    def test_covered_ratio_uses_total_range(self):
        ratio = _covered_ratio(
            processed_ranges=[
                VadTimeRange(0.0, 2.0),
                VadTimeRange(2.0, 4.0),
                VadTimeRange(8.0, 12.0),
            ],
            total_range=VadTimeRange(0.0, 10.0),
        )

        self.assertAlmostEqual(ratio, 0.6)

    def test_resolve_slice_result_drops_last_chunk_and_rewinds(self):
        coordinator = ChunkedVadCoordinator(lambda: None)
        confirmed_range, confirmed_segments, next_cursor = coordinator._resolve_slice_result(
            analysis_range=VadTimeRange(120.0, 240.0),
            worker_range=VadTimeRange(100.0, 400.0),
            speech_segments=[
                SpeechSegment(130.0, 160.0),
                SpeechSegment(200.0, 230.0),
            ],
        )

        self.assertEqual((confirmed_range.start_sec, confirmed_range.end_sec), (120.0, 200.0))
        self.assertEqual(
            [(segment.start_sec, segment.end_sec) for segment in confirmed_segments],
            [(130.0, 160.0)],
        )
        self.assertEqual(next_cursor, 200.0)

    def test_resolve_slice_result_keeps_full_slice_for_long_opening_speech(self):
        coordinator = ChunkedVadCoordinator(lambda: None)
        confirmed_range, confirmed_segments, next_cursor = coordinator._resolve_slice_result(
            analysis_range=VadTimeRange(120.0, 240.0),
            worker_range=VadTimeRange(100.0, 400.0),
            speech_segments=[SpeechSegment(120.0, 230.0)],
        )

        self.assertEqual((confirmed_range.start_sec, confirmed_range.end_sec), (120.0, 240.0))
        self.assertEqual(
            [(segment.start_sec, segment.end_sec) for segment in confirmed_segments],
            [(120.0, 230.0)],
        )
        self.assertEqual(next_cursor, 240.0)

    def test_run_emits_partial_updates_and_commits_final_result(self):
        class FakeEngine:
            def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                if should_stop is not None and should_stop():
                    return []
                duration = time_range.duration_sec
                if duration <= 40.0:
                    return [SpeechSegment(time_range.start_sec + 5.0, time_range.end_sec - 5.0)]
                return [
                    SpeechSegment(time_range.start_sec + 10.0, time_range.start_sec + 20.0),
                    SpeechSegment(time_range.end_sec - 20.0, time_range.end_sec - 10.0),
                ]

        def fake_strength_extractor(
            media_path,
            time_range,
            points_per_second=50,
            sample_rate=8000,
            should_stop=None,
            normalize=False,
        ):
            sample_count = max(int(round(time_range.duration_sec * points_per_second)), 1)
            return np.full(sample_count, 0.25, dtype=np.float32)

        final_store = InMemoryVadResultStore()
        coordinator = ChunkedVadCoordinator(lambda: FakeEngine(), final_store=final_store)
        request = VadAnalysisRequest(
            media_path="demo.wav",
            time_range=VadTimeRange(0.0, 1000.0),
            media_duration_sec=1000.0,
            include_amplitude=True,
            include_vad=True,
            amplitude_points_per_second=2,
            amplitude_sample_rate=8,
        )
        config = ParallelVadConfig(
            parallel_workers=2,
            slice_minutes=2,
            parallel_min_duration_seconds=900,
        )
        partial_updates = []
        original_strength_extractor = coordinator_module.extract_audio_strength_range_series
        coordinator_module.extract_audio_strength_range_series = fake_strength_extractor
        try:
            output = coordinator.run(
                request=request,
                config=config,
                on_partial_update=partial_updates.append,
            )
        finally:
            coordinator_module.extract_audio_strength_range_series = original_strength_extractor

        self.assertGreater(len(partial_updates), 0)
        self.assertIsNotNone(output.vad_result)
        self.assertIsNotNone(output.amplitude_series)
        self.assertEqual(len(output.amplitude_series), 2000)
        self.assertAlmostEqual(output.amplitude_peak, 0.25)
        self.assertTrue(np.any(output.amplitude_series > 0))

        cached = final_store.get_result("demo.wav", "silero")
        self.assertIsNotNone(cached)
        self.assertGreaterEqual(len(cached.speech_segments), 10)
        self.assertEqual(
            (cached.speech_segments[0].start_sec, cached.speech_segments[0].end_sec),
            (10.0, 20.0),
        )
        self.assertEqual(
            (cached.speech_segments[-1].start_sec, cached.speech_segments[-1].end_sec),
            (980.0, 990.0),
        )


def _fake_strength_extractor(
    media_path,
    time_range,
    points_per_second=50,
    sample_rate=8000,
    should_stop=None,
    normalize=False,
):
    sample_count = max(int(round(time_range.duration_sec * points_per_second)), 1)
    return np.full(sample_count, 0.25, dtype=np.float32)


class TestParallelAutoSliceCoordinator(unittest.TestCase):
    def setUp(self):
        self._original_extractor = coordinator_module.extract_audio_strength_range_series
        coordinator_module.extract_audio_strength_range_series = _fake_strength_extractor

    def tearDown(self):
        coordinator_module.extract_audio_strength_range_series = self._original_extractor

    def _run(self, engine_factory, duration_sec, max_workers, store=None, *,
             label="~10min", start_base=0.0, include_amplitude=True):
        preset = get_slice_length_preset(label)
        plan = build_auto_slice_probe_plan(start_base, duration_sec, preset)
        request = VadAnalysisRequest(
            media_path="demo.wav",
            time_range=(VadTimeRange(plan[0].probe_range.start_sec, plan[-1].probe_range.end_sec)
                        if plan else VadTimeRange(0.0, duration_sec)),
            media_duration_sec=duration_sec,
            include_amplitude=include_amplitude,
            amplitude_points_per_second=2,
            amplitude_sample_rate=8,
        )
        partial_updates = []
        coordinator = ParallelAutoSliceCoordinator(engine_factory, store=store)
        output = coordinator.run(
            request=request,
            probe_plan=plan,
            preset=preset,
            max_workers=max_workers,
            on_partial_update=partial_updates.append,
        )
        return plan, output, partial_updates

    def test_runs_windows_concurrently_and_reports_every_cut(self):
        counter_lock = threading.Lock()
        concurrency = {"current": 0, "peak": 0}
        engine_threads = []

        class FakeEngine:
            def __init__(self):
                engine_threads.append(threading.get_ident())

            def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                with counter_lock:
                    concurrency["current"] += 1
                    concurrency["peak"] = max(concurrency["peak"], concurrency["current"])
                time.sleep(0.02)
                with counter_lock:
                    concurrency["current"] -= 1
                center = (time_range.start_sec + time_range.end_sec) / 2.0
                return [
                    SpeechSegment(time_range.start_sec, center - 2.0),
                    SpeechSegment(center + 2.0, time_range.end_sec),
                ]

        store = InMemoryVadResultStore()
        plan, output, partial_updates = self._run(FakeEngine, 5846.0, max_workers=3, store=store)

        cuts = sorted(update.confirmed_cut_sec for update in partial_updates if update.confirmed_cut_sec is not None)
        self.assertEqual(cuts, [task.target_sec for task in plan])
        self.assertEqual(concurrency["peak"], 3)
        self.assertLessEqual(len(engine_threads), 3)
        self.assertEqual(output.status_message, f"Auto Slice ready: {len(plan)} windows, {len(plan)} cuts")

        cached = store.get_result("demo.wav", "silero")
        self.assertEqual(len(cached.covered_ranges), len(plan))
        self.assertEqual(len(cached.speech_segments), 2 * len(plan))
        self.assertEqual(len(output.vad_result.speech_segments), 2 * len(plan))
        self.assertAlmostEqual(output.amplitude_peak, 0.25)

    def test_merge_keeps_previously_cached_segments(self):
        class FakeEngine:
            def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                return []

        store = InMemoryVadResultStore()
        store.merge_range_result(
            media_path="demo.wav",
            engine_key="silero",
            duration_sec=1900.0,
            time_range=VadTimeRange(0.0, 100.0),
            speech_segments=[SpeechSegment(10.0, 20.0)],
        )
        self._run(FakeEngine, 1900.0, max_workers=4, store=store)

        cached = store.get_result("demo.wav", "silero")
        self.assertEqual([(s.start_sec, s.end_sec) for s in cached.speech_segments], [(10.0, 20.0)])
        self.assertEqual(len(cached.covered_ranges), 4)

    def test_tail_cut_is_dropped(self):
        class FakeEngine:
            def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                if time_range.end_sec >= media_duration_sec:
                    return [SpeechSegment(time_range.start_sec, media_duration_sec - 1.5)]
                center = (time_range.start_sec + time_range.end_sec) / 2.0
                return [
                    SpeechSegment(time_range.start_sec, center - 2.0),
                    SpeechSegment(center + 2.0, time_range.end_sec),
                ]

        plan, output, partial_updates = self._run(FakeEngine, 1201.0, max_workers=2)

        self.assertEqual([task.target_sec for task in plan], [600.0, 1200.0])
        cuts = [update.confirmed_cut_sec for update in partial_updates if update.confirmed_cut_sec is not None]
        self.assertEqual(cuts, [600.0])
        self.assertEqual(output.status_message, "Auto Slice ready: 2 windows, 1 cuts")

    def test_hard_limit_repairs_interior_gap_and_long_tail(self):
        duration_sec = 1194.0
        interior_repair = VadTimeRange(481.0, 541.0)
        tail_repair = VadTimeRange(1079.0, 1139.0)

        for use_cache in (False, True):
            with self.subTest(use_cache=use_cache):
                analyzed = []

                class FakeEngine:
                    def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                        start, end = time_range.start_sec, time_range.end_sec
                        analyzed.append((start, end))
                        return [SpeechSegment(start + 6 if end in (299.0, 897.0) else start, end)]

                store = InMemoryVadResultStore()
                if use_cache:
                    store.merge_range_result(
                        "demo.wav", "silero", duration_sec, interior_repair, [SpeechSegment(481.0, 541.0)]
                    )
                plan, output, updates = self._run(
                    FakeEngine, duration_sec, max_workers=3, store=store, label="<5min", include_amplitude=False
                )
                cuts = [update.confirmed_cut_sec for update in updates if update.confirmed_cut_sec is not None]
                self.assertEqual(cuts[-2:], [541.0, 1139.0])  # Interior repair arrives after later nominal cuts.
                boundaries = [0.0, *sorted(cuts), duration_sec]
                self.assertTrue(all(b - a <= 299.0 for a, b in zip(boundaries, boundaries[1:])))
                expected = [task.probe_range for task in plan] + [tail_repair]
                if not use_cache:
                    expected.append(interior_repair)
                self.assertCountEqual(analyzed, [(window.start_sec, window.end_sec) for window in expected])
                self.assertEqual(output.status_message, "Auto Slice ready: 5 windows, 5 cuts")

    def test_hard_limit_does_not_reprobe_valid_windows(self):
        analyzed = []

        class FakeEngine:
            def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                analyzed.append(time_range)
                return [SpeechSegment(time_range.start_sec, time_range.end_sec)]

        plan, output, updates = self._run(
            FakeEngine, 997.0, max_workers=2, label="<5min", start_base=100.0, include_amplitude=False
        )
        self.assertCountEqual(analyzed, [task.probe_range for task in plan])
        self.assertCountEqual([update.confirmed_cut_sec for update in updates if update.confirmed_cut_sec is not None],
                              [399.0, 698.0])
        self.assertEqual(output.status_message, "Auto Slice ready: 2 windows, 2 cuts")

    def test_required_cut_near_media_end_is_not_dropped(self):
        class FakeEngine:
            def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                return [SpeechSegment(time_range.start_sec, time_range.end_sec)]

        _, output, updates = self._run(FakeEngine, 300.0, max_workers=1, label="<5min", include_amplitude=False)
        self.assertEqual([update.confirmed_cut_sec for update in updates if update.confirmed_cut_sec is not None],
                         [299.0])
        self.assertEqual(output.status_message, "Auto Slice ready: 1 windows, 1 cuts")

    def test_stop_cancels_queued_windows(self):
        analyzed = []

        class FakeEngine:
            def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
                analyzed.append(time_range.start_sec)
                return []

        preset = get_slice_length_preset("~10min")
        plan = build_auto_slice_probe_plan(0.0, 5846.0, preset)
        request = VadAnalysisRequest(
            media_path="demo.wav",
            time_range=VadTimeRange(plan[0].probe_range.start_sec, plan[-1].probe_range.end_sec),
            media_duration_sec=5846.0,
            amplitude_points_per_second=2,
            amplitude_sample_rate=8,
        )
        coordinator = ParallelAutoSliceCoordinator(FakeEngine)
        with self.assertRaises(Exception) as context:
            coordinator.run(
                request=request,
                probe_plan=plan,
                preset=preset,
                max_workers=1,
                should_stop=lambda: len(analyzed) >= 2,
            )

        self.assertEqual(type(context.exception).__name__, "VadProcessingCancelled")
        self.assertEqual(len(analyzed), 2)


if __name__ == "__main__":
    unittest.main()
