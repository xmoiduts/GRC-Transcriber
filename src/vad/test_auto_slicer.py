import sys
import unittest
from pathlib import Path

import numpy as np


SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import vad.service as service_module
from vad.auto_slicer import (
    build_auto_slice_probe_plan,
    choose_auto_cut_point,
    get_slice_length_preset,
    is_tail_cut,
)
from vad.models import AudioStrengthPatch, SpeechSegment, VadAnalysisRequest, VadTimeRange
from vad.service import VadApplicationService


class FakeEngine:
    engine_key = "fake"

    def analyze_range(self, media_path, time_range, media_duration_sec, should_stop=None):
        return []


class TestAutoSlicer(unittest.TestCase):
    def test_long_silence_biases_cut_toward_right_edge(self):
        cut = choose_auto_cut_point(
            base_sec=0.0,
            duration_sec=1200.0,
            preset=get_slice_length_preset("~10min"),
            speech_segments=[
                SpeechSegment(540.0, 550.0),
                SpeechSegment(650.0, 660.0),
            ],
        )

        self.assertEqual(cut, 647.0)

    def test_hard_limit_does_not_cut_after_target(self):
        cut = choose_auto_cut_point(
            base_sec=0.0,
            duration_sec=120.0,
            preset=get_slice_length_preset("<1min"),
            speech_segments=[SpeechSegment(30.0, 40.0)],
        )

        self.assertLessEqual(cut, 60.0)

    def test_strength_fallback_uses_lowest_point_when_no_silence_gap(self):
        patch = AudioStrengthPatch(
            time_range=VadTimeRange(30.0, 60.0),
            start_index=30,
            values=np.asarray([1.0, 0.2, 0.0, 0.4, 0.9], dtype=np.float32),
        )

        cut = choose_auto_cut_point(
            base_sec=0.0,
            duration_sec=120.0,
            preset=get_slice_length_preset("<1min"),
            speech_segments=[SpeechSegment(30.0, 60.0)],
            strength_patch=patch,
        )

        self.assertAlmostEqual(cut, 42.0)


class TestAutoSliceProbePlan(unittest.TestCase):
    def test_ten_minute_plan_steps_by_slice_length_and_stops_before_end(self):
        plan = build_auto_slice_probe_plan(0.0, 5846.0, get_slice_length_preset("~10min"))

        self.assertEqual([task.target_sec for task in plan], [600.0 * k for k in range(1, 10)])
        for task in plan:
            self.assertEqual(task.base_sec, task.target_sec - 600.0)
            self.assertEqual(task.probe_range.start_sec, task.target_sec - 60.0)
            self.assertEqual(task.probe_range.end_sec, task.target_sec + 60.0)
            self.assertAlmostEqual(task.probe_range.duration_sec, 120.0)

    def test_plan_starts_from_latest_cut(self):
        plan = build_auto_slice_probe_plan(1234.0, 5846.0, get_slice_length_preset("~10min"))

        self.assertEqual(plan[0].target_sec, 1834.0)
        self.assertEqual(plan[-1].target_sec, 5434.0)

    def test_plan_is_empty_when_less_than_one_slice_remains(self):
        plan = build_auto_slice_probe_plan(5415.0, 5846.8, get_slice_length_preset("~10min"))

        self.assertEqual(plan, [])

    def test_last_window_is_clipped_to_media_end(self):
        plan = build_auto_slice_probe_plan(0.0, 1230.0, get_slice_length_preset("~10min"))

        self.assertEqual([task.target_sec for task in plan], [600.0, 1200.0])
        self.assertEqual(plan[-1].probe_range.end_sec, 1230.0)

    def test_hard_preset_window_ends_at_target(self):
        plan = build_auto_slice_probe_plan(0.0, 400.0, get_slice_length_preset("<3min"))

        self.assertEqual(
            [(task.probe_range.start_sec, task.probe_range.end_sec) for task in plan],
            [(120.0, 180.0), (300.0, 360.0)],
        )

    def test_five_minute_preset_leaves_room_for_encoding_padding(self):
        preset = get_slice_length_preset("<5min")
        self.assertTrue(preset.is_hard_limit)
        plan = build_auto_slice_probe_plan(0.0, 600.0, preset)
        self.assertEqual([task.probe_range for task in plan],
                         [VadTimeRange(239.0, 299.0), VadTimeRange(538.0, 598.0)])

    def test_cut_near_media_end_is_tail(self):
        duration = 1230.0
        cut = choose_auto_cut_point(
            base_sec=600.0,
            duration_sec=duration,
            preset=get_slice_length_preset("~10min"),
            speech_segments=[SpeechSegment(1140.0, 1228.5)],
        )

        self.assertGreater(cut, 1228.0)
        self.assertTrue(is_tail_cut(cut, duration))
        self.assertFalse(is_tail_cut(1200.0, duration))


class TestRangeStrengthService(unittest.TestCase):
    def test_range_amplitude_request_returns_patch_not_full_series(self):
        def fake_range_extractor(
            media_path,
            time_range,
            points_per_second=50,
            sample_rate=8000,
            should_stop=None,
            normalize=False,
        ):
            return np.full(int(time_range.duration_sec * points_per_second), 0.25, dtype=np.float32)

        original_extractor = service_module.extract_audio_strength_range_series
        service_module.extract_audio_strength_range_series = fake_range_extractor
        try:
            service = VadApplicationService([FakeEngine()])
            output = service.request_analysis(
                VadAnalysisRequest(
                    media_path="demo.wav",
                    time_range=VadTimeRange(10.0, 20.0),
                    media_duration_sec=100.0,
                    engine_key="fake",
                    include_amplitude=True,
                    include_vad=False,
                    amplitude_points_per_second=2,
                    amplitude_sample_rate=8,
                )
            )
        finally:
            service_module.extract_audio_strength_range_series = original_extractor

        self.assertIsNone(output.amplitude_series)
        self.assertIsNotNone(output.amplitude_patch)
        self.assertEqual(output.amplitude_patch.start_index, 20)
        self.assertEqual(len(output.amplitude_patch.values), 20)
        self.assertAlmostEqual(output.amplitude_peak, 0.25)


if __name__ == "__main__":
    unittest.main()
