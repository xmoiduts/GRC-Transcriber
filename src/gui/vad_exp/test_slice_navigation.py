"""Focused tests for VAD Exp slice-line navigation overlay."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from PyQt5.QtCore import Qt, QPoint
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from src.gui.vad_exp.tile_store import AudioStrengthTileStore
from src.gui.vad_exp.timeline_controller import TimelineController
from src.gui.vad_exp.timeline_widgets import (
    MethodTimelineTrackWidget,
    VadMethodSpec,
    find_adjacent_slice_cut,
)


_APP = None


def _ensure_app() -> QApplication:
    global _APP
    app = QApplication.instance()
    if app is None:
        _APP = QApplication([])
    else:
        _APP = app
    return _APP


class TestFindAdjacentSliceCut(unittest.TestCase):
    def test_previous_and_next_at_default_zoom(self):
        cuts = [60, 600, 1200]
        # Exactly on a cut (within eps)
        self.assertEqual(find_adjacent_slice_cut(cuts, 600.0, 50.0, -1), 60)
        self.assertEqual(find_adjacent_slice_cut(cuts, 600.0, 50.0, 1), 1200)

        # Between cuts
        self.assertEqual(find_adjacent_slice_cut(cuts, 700.0, 50.0, -1), 600)
        self.assertEqual(find_adjacent_slice_cut(cuts, 700.0, 50.0, 1), 1200)

        # Boundaries
        self.assertIsNone(find_adjacent_slice_cut(cuts, 60.0, 50.0, -1))
        self.assertIsNone(find_adjacent_slice_cut(cuts, 1200.0, 50.0, 1))
        self.assertIsNone(find_adjacent_slice_cut([], 100.0, 50.0, 1))

    def test_min_zoom_rounding_jitter_does_not_stick(self):
        # Minimum zoom: samples_per_second=50 * pixels_per_sample=0.1 => 5 px/sec
        pps = 5.0
        cuts = [1000, 1001, 1002]

        controller = TimelineController(
            duration_sec=7200.0,
            samples_per_second=50,
            pixels_per_sample=0.1,
        )
        controller.set_viewport_width(400)

        # Round-trip center_on_time for consecutive 1-second cuts
        controller.center_on_time(1001.0)
        center = controller.center_time_sec
        # Pixel rounding may shift center slightly away from exact target
        self.assertLess(abs(center - 1001.0), 0.11)

        prev_cut = find_adjacent_slice_cut(cuts, center, pps, -1)
        next_cut = find_adjacent_slice_cut(cuts, center, pps, 1)
        self.assertEqual(prev_cut, 1000)
        self.assertEqual(next_cut, 1002)

        # After centering on prev, next step still advances and never sticks
        controller.center_on_time(float(prev_cut))
        again = find_adjacent_slice_cut(cuts, controller.center_time_sec, pps, 1)
        self.assertEqual(again, 1001)


class TestSliceNavOverlay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_app()

    def setUp(self):
        self.controller = TimelineController(
            duration_sec=3600.0,
            samples_per_second=50,
            pixels_per_sample=1.0,
        )
        self.controller.set_viewport_width(800)
        self.tile_store = AudioStrengthTileStore()
        self.spec = VadMethodSpec(
            method_key="silero",
            title="Silero VAD",
            accent_color="#4A90D9",
            description="test",
        )
        self.track = MethodTimelineTrackWidget(
            controller=self.controller,
            tile_store=self.tile_store,
            method_spec=self.spec,
            vad_intervals=[],
        )
        self.track.resize(800, self.track.height())
        self.track.show()
        QApplication.processEvents()

    def tearDown(self):
        self.track.close()
        self.track.deleteLater()
        QApplication.processEvents()

    def test_overlay_visibility_follows_cuts(self):
        self.assertFalse(self.track._slice_nav_widget.isVisible())

        self.track.add_confirmed_cut(600)
        QApplication.processEvents()
        self.assertTrue(self.track._slice_nav_widget.isVisible())
        self.assertEqual(self.track.confirmed_cuts, [600])

        self.track.clear_confirmed_cuts()
        QApplication.processEvents()
        self.assertFalse(self.track._slice_nav_widget.isVisible())
        self.assertEqual(self.track.confirmed_cuts, [])

    def test_navigation_centers_and_clamps_at_edges(self):
        self.track.add_confirmed_cut(100)
        self.track.add_confirmed_cut(600)
        self.track.add_confirmed_cut(1200)
        QApplication.processEvents()

        # Start near middle
        self.controller.center_on_time(700.0)
        QApplication.processEvents()
        self.assertTrue(self.track.prev_slice_btn.isEnabled())
        self.assertTrue(self.track.next_slice_btn.isEnabled())

        self.track.next_slice_btn.click()
        QApplication.processEvents()
        self.assertAlmostEqual(self.controller.center_time_sec, 1200.0, delta=0.05)
        # At / near last cut with max offset possibly reached
        self.assertFalse(self.track.next_slice_btn.isEnabled())
        self.assertTrue(self.track.prev_slice_btn.isEnabled())

        self.track.prev_slice_btn.click()
        QApplication.processEvents()
        self.assertAlmostEqual(self.controller.center_time_sec, 600.0, delta=0.05)

        self.track.prev_slice_btn.click()
        QApplication.processEvents()
        self.assertAlmostEqual(self.controller.center_time_sec, 100.0, delta=0.05)

        # Jump to start; previous should disable due to offset clamp
        self.controller.set_offset_px(0)
        QApplication.processEvents()
        self.assertEqual(self.controller.offset_px, 0)
        self.assertFalse(self.track.prev_slice_btn.isEnabled())

    def test_blade_mode_nav_click_does_not_insert_cut(self):
        self.track.add_confirmed_cut(600)
        self.track.add_confirmed_cut(1200)
        self.controller.center_on_time(700.0)
        self.track.set_blade_mode(True)
        QApplication.processEvents()

        before = list(self.track.confirmed_cuts)
        self.track.next_slice_btn.click()
        QApplication.processEvents()

        self.assertEqual(self.track.confirmed_cuts, before)
        self.assertAlmostEqual(self.controller.center_time_sec, 1200.0, delta=0.05)

        # Clicking on the track itself (not the overlay) still inserts a cut
        x = int(self.controller.time_to_view_x(900.0))
        # Keep away from overlay Y band near the top
        QTest.mouseClick(self.track, Qt.LeftButton, Qt.NoModifier, QPoint(x, 60))
        QApplication.processEvents()
        self.assertIn(900, self.track.confirmed_cuts)


if __name__ == "__main__":
    unittest.main()
