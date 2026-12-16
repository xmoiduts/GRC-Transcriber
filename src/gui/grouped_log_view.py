"""Grouped per-slice log view with progress-line tabs."""

from __future__ import annotations

from typing import Dict

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPainter, QColor
from PyQt5.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QTabWidget,
    QTabBar,
    QTextBrowser,
)

from .slice_manager import SliceStatus


# Progress-line colors (aligned with SegmentBar.get_slice_status_color)
_STATUS_LINE_COLORS = {
    SliceStatus.IDLE.value: "#CCCCCC",
    SliceStatus.SELECTED.value: "#E3E3E3",
    SliceStatus.WAITING_TRANSCODE.value: "#FFF3B0",
    SliceStatus.TRANSCODING.value: "#FFA500",
    SliceStatus.TRANSCODED.value: "#4169E1",
    SliceStatus.TRANSCRIBING.value: "#4169E1",
    SliceStatus.DONE.value: "#32CD32",
    SliceStatus.FAILURE.value: "#FF0000",
}

MAIN_TAB_INDEX = -1
PROGRESS_LINE_HEIGHT = 4
TAB_EXTRA_HEIGHT = 6


class ProgressTabBar(QTabBar):
    """Tab bar with a colored progress line under each tab title."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setUsesScrollButtons(True)
        self.setElideMode(Qt.ElideRight)
        # tab_index -> (status_value, progress_pct)
        self._tab_meta: Dict[int, tuple] = {}

    def set_tab_meta(self, index: int, status: str, progress_pct: float = 0.0):
        self._tab_meta[index] = (status, progress_pct)
        self.update()

    def clear_meta(self):
        self._tab_meta.clear()
        self.update()

    def tabSizeHint(self, index: int):
        size = super().tabSizeHint(index)
        size.setHeight(size.height() + TAB_EXTRA_HEIGHT)
        return size

    def paintEvent(self, event):
        super().paintEvent(event)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)

        for i in range(self.count()):
            # Skip Main tab progress line styling? Still draw a subtle idle line
            rect = self.tabRect(i)
            meta = self._tab_meta.get(i, (SliceStatus.IDLE.value, 0.0))
            status, pct = meta

            line_color = QColor(_STATUS_LINE_COLORS.get(status, "#CCCCCC"))
            y = rect.bottom() - PROGRESS_LINE_HEIGHT
            x = rect.left() + 4
            w = max(1, rect.width() - 8)

            # Background track
            painter.setPen(Qt.NoPen)
            track = QColor(line_color)
            track.setAlpha(60)
            painter.setBrush(track)
            painter.drawRect(x, y, w, PROGRESS_LINE_HEIGHT)

            # Fill
            fill_pct = self._fill_percent(status, pct)
            fill_w = int(w * fill_pct / 100.0)
            if fill_w > 0:
                painter.setBrush(line_color)
                painter.drawRect(x, y, fill_w, PROGRESS_LINE_HEIGHT)

        painter.end()

    @staticmethod
    def _fill_percent(status: str, pct: float) -> float:
        if status == SliceStatus.WAITING_TRANSCODE.value:
            return 0.0
        if status == SliceStatus.TRANSCODING.value:
            return max(0.0, min(100.0, pct))
        if status in (
            SliceStatus.TRANSCODED.value,
            SliceStatus.TRANSCRIBING.value,
            SliceStatus.DONE.value,
            SliceStatus.FAILURE.value,
        ):
            return 100.0
        return 0.0


class GroupedLogView(QWidget):
    """Main tab + per-slice tabs with append-and-autoscroll log browsers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.tabs = QTabWidget()
        self.tab_bar = ProgressTabBar()
        self.tabs.setTabBar(self.tab_bar)
        self.tabs.setDocumentMode(True)

        self._main_browser = QTextBrowser()
        self._main_browser.setOpenExternalLinks(False)
        self.tabs.addTab(self._main_browser, "Main")
        self.tab_bar.set_tab_meta(0, SliceStatus.IDLE.value, 0.0)

        # slice_index -> tab widget index in QTabWidget
        self._slice_to_tab: Dict[int, int] = {}
        # slice_index -> QTextBrowser
        self._browsers: Dict[int, QTextBrowser] = {}

        layout.addWidget(self.tabs)

    def clear_for_new_run(self):
        """Remove slice tabs; clear Main content."""
        # Remove from the end so indices stay valid
        while self.tabs.count() > 1:
            w = self.tabs.widget(self.tabs.count() - 1)
            self.tabs.removeTab(self.tabs.count() - 1)
            if w:
                w.deleteLater()
        self._slice_to_tab.clear()
        self._browsers.clear()
        self.tab_bar.clear_meta()
        self.tab_bar.set_tab_meta(0, SliceStatus.IDLE.value, 0.0)
        self._main_browser.clear()

    def ensure_slice_tab(
        self,
        slice_index: int,
        start: float,
        duration: float,
        initial_status: str = SliceStatus.SELECTED.value,
        *,
        display_index: int | None = None,
    ) -> int:
        """Create tab for slice if missing. Returns QTabWidget index."""
        if slice_index in self._slice_to_tab:
            return self._slice_to_tab[slice_index]

        end = int(start + duration)
        title = f"{int(start)}s-{end}s #{slice_index if display_index is None else display_index}"
        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        tab_idx = self.tabs.addTab(browser, title)
        self._slice_to_tab[slice_index] = tab_idx
        self._browsers[slice_index] = browser
        self.tab_bar.set_tab_meta(tab_idx, initial_status, 0.0)
        return tab_idx

    def append_log(self, slice_index: int, message: str, *, newline=True):
        """Append log line. slice_index=-1 means Main."""
        if slice_index == MAIN_TAB_INDEX or slice_index < 0:
            browser = self._main_browser
        else:
            browser = self._browsers.get(slice_index)
            if browser is None:
                browser = self._main_browser

        cursor = browser.textCursor()
        cursor.movePosition(cursor.End)
        browser.setTextCursor(cursor)
        browser.insertPlainText(message)
        if newline:
            browser.insertHtml("<br>")
        browser.verticalScrollBar().setValue(browser.verticalScrollBar().maximum())

    def set_slice_status(self, slice_index: int, status_value: str):
        tab_idx = self._slice_to_tab.get(slice_index)
        if tab_idx is None:
            return
        pct = 0.0
        # Preserve progress if currently transcoding
        meta = self.tab_bar._tab_meta.get(tab_idx)
        if meta:
            pct = meta[1]
        if status_value != SliceStatus.TRANSCODING.value:
            if status_value in (
                SliceStatus.TRANSCODED.value,
                SliceStatus.TRANSCRIBING.value,
                SliceStatus.DONE.value,
                SliceStatus.FAILURE.value,
            ):
                pct = 100.0
            elif status_value == SliceStatus.WAITING_TRANSCODE.value:
                pct = 0.0
        self.tab_bar.set_tab_meta(tab_idx, status_value, pct)

    def set_slice_progress(self, slice_index: int, pct: float):
        tab_idx = self._slice_to_tab.get(slice_index)
        if tab_idx is None:
            return
        meta = self.tab_bar._tab_meta.get(tab_idx, (SliceStatus.TRANSCODING.value, 0.0))
        status = meta[0]
        if status != SliceStatus.TRANSCODING.value:
            status = SliceStatus.TRANSCODING.value
        self.tab_bar.set_tab_meta(tab_idx, status, pct)
