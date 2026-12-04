from PyQt5.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton, 
    QFileDialog, QToolTip, QApplication
)
from PyQt5.QtCore import Qt, QTimer, QThread, QEvent, QRectF, pyqtSignal
from PyQt5.QtGui import QCursor, QPainter, QPen, QColor
from .tab_interface import TabInterface
from src.time_slicer.time_slicer import get_time_slices
from src.transcriber_core.audio_size_checker import invalidate_probe_cache, probe_info_from_file
from .segment_bar import SegmentBar
import os
import sys
import subprocess
from PyQt5 import sip
from .flying_message import show_flying_message
from .util.add_zero_wide_char_to_str import add_zero_wide_char_to_str
from .styles.style_manager import get_time_slicer_combined_stylesheet

# def get_stylesheet():
#     return """
#         QMainWindow, QWidget {
#             background-color: #f0f0f0;
#             font-family: Arial, sans-serif;
#         }
#         QLabel, QPushButton, QTabBar::tab {
#             color: #333333;
#             font-size: 14px;
#         }
#         QPushButton {
#             background-color: #4CAF50;
#             color: white;
#             border: none;
#             padding: 8px 16px;
#             border-radius: 4px;
#         }
#         QPushButton:hover {
#             background-color: #45a049;
#         }
#         QPushButton:disabled {
#             background-color: #a0a0a0;
#             color: #d0d0d0;
#         }
#         QLabel#drop_label {
#             border: 2px dashed #aaa;
#             padding: 20px;
#             background-color: #ffffff;
#             border-radius: 8px;
#             font-size: 18px;
#             font-weight: bold;
#             color: #888888;
#             /*unfortunately, no transition for QSS*/
#         }
#         QLabel#drop_label[dragOver="true"] {
#             border: 2px dashed #4CAF50;
#             background-color: #E8F5E9;
#             color: #4CAF50;
#         }
#         QPushButton#open_file_button {
#             background-color: #4CAF50;
#             color: white;
#         }
#         QPushButton#open_file_button:hover {
#             background-color: #45a049;
#         }
#         QPushButton#reload_button {
#             background-color: #FFB3B3;
#             color: white;
#             font-weight: bold;
#         }
#         QPushButton#reload_button:hover {
#             background-color: #FFA0A0;
#         }
#         QTabWidget::pane {
#             border: 1px solid #d0d0d0;
#             border-radius: 4px;
#         }
#         QTabBar::tab {
#             background-color: #e0e0e0;
#             border: 1px solid #c0c0c0;
#             border-bottom-color: #d0d0d0;
#             border-top-left-radius: 4px;
#             border-top-right-radius: 4px;
#             padding: 2px 5px;  /* Reduced padding to decrease height */
#             margin-right: 2px;
#         }
#         QTabBar::tab:selected, QTabBar::tab:hover {
#             background-color: #f0f0f0;
#         }
#         QTabBar::tab:selected {
#             border-bottom-color: #f0f0f0;
#         }
#         QComboBox {
#             background-color: #ffffff;
#             border: 1px solid #c0c0c0;
#             border-radius: 4px;
#             padding: 5px;
#             min-width: 100px;
#         }
#         QComboBox:hover {
#             border: 1px solid #4CAF50;
#         }
#         QComboBox:disabled {
#             background-color: #f0f0f0;
#             color: #a0a0a0;
#         }
#         QComboBox::drop-down {
#             border: none;
#             padding-right: 10px;
#         }
#         # QComboBox::down-arrow {
#         #     /* Unicode triangle character ▼ */
#         #     color: #666666;
#         #     font-size: 12px;
#         # }
# }
#     """

"""
class SegmentBar(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(30)
        self.setStyleSheet("background-color: #d3d3d3; border-radius: 5px;")
        self.segments = []
        self.setMouseTracking(True)
        self.hovered_segment = -1

    def set_segments(self, segments):
        self.segments = segments
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.segments:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        total_duration = sum(duration for _, duration in self.segments)
        width = self.width()
        height = self.height()

        x_prev = 0
        for i, (start, duration) in enumerate(self.segments):
            x = round((sum(d for _, d in self.segments[:i+1]) / total_duration) * width)
            segment_width = x - x_prev

            if i > 0:
                painter.setPen(QPen(QColor("#a0a0a0"), 2))
                painter.drawLine(x_prev, 0, x_prev, height)

            segment_rect = QRectF(x_prev + 2, 5, segment_width - 4, height - 10)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#FFA500"))
            painter.drawRoundedRect(segment_rect, 5, 5)

            if i == self.hovered_segment:
                painter.setPen(QPen(QColor("#FF4500"), 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(segment_rect, 5, 5)

            x_prev = x

    def mouseMoveEvent(self, event):
        if not self.segments:
            return

        total_duration = sum(duration for _, duration in self.segments)
        width = self.width()
        x = event.x()

        cumulative_duration = 0
        for i, (start, duration) in enumerate(self.segments):
            segment_width = (duration / total_duration) * width
            if x <= segment_width:
                self.hovered_segment = i
                QToolTip.showText(event.globalPos(), f"Start: {start}s, Duration: {duration}s")
                self.update()
                break
            x -= segment_width
            cumulative_duration += duration
        else:
            self.hovered_segment = -1
            self.update()

        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self.hovered_segment = -1
        self.update()
        super().leaveEvent(event)
"""

class MediaProbeThread(QThread):
    """Background worker that probes media duration/bitrate without blocking UI."""

    probe_succeeded = pyqtSignal(int, object)  # (request_id, ProbeInfo)
    probe_failed = pyqtSignal(int, str)        # (request_id, error_message)

    def __init__(self, request_id: int, file_path: str, parent=None):
        super().__init__(parent)
        self.request_id = request_id
        self.file_path = file_path

    def run(self):
        try:
            info = probe_info_from_file(self.file_path)
            self.probe_succeeded.emit(self.request_id, info)
        except Exception as e:
            self.probe_failed.emit(self.request_id, str(e))


class TimeSlicerTab(TabInterface):
    def __init__(self):
        super().__init__("Time Slicer")
        self.setAcceptDrops(True)
        self.current_file_path = ""
        self.file_duration = 0
        self.file_audio_bitrate = 0
        self.can_copy_codec = False
        self.has_perturbation = False
        self.needs_transcoding = False
        self.effective_bitrate = 0
        self.output_format = None
        self.external_slices = None
        self.current_flying_label = None
        self._probe_request_id = 0
        self._probe_threads = set()
        self._pending_probe_meta = {}

        self.init_ui()
        self.setStyleSheet(get_time_slicer_combined_stylesheet())

    def init_ui(self):
        layout = QVBoxLayout()
        
        self.drop_label = QLabel("Drag a media file here to load")
        self.drop_label.setObjectName("drop_label")
        self.drop_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.drop_label)

        file_button_layout = QHBoxLayout()
        self.open_file_button = QPushButton("Open File")
        self.open_file_button.clicked.connect(self.open_file_dialog)
        self.open_file_button.setObjectName("open_file_button")

        self.reload_button = QPushButton("Reload")
        self.reload_button.setToolTip("Reload Application")
        self.reload_button.setObjectName("reload_button")
        self.reload_button.clicked.connect(self.reload_application)

        file_button_layout.addWidget(self.open_file_button, 4)
        file_button_layout.addWidget(self.reload_button, 1)
        layout.addLayout(file_button_layout)

        self.file_path_label = QLabel("File path: ")
        self.file_path_label.setWordWrap(True)
        layout.addWidget(self.file_path_label)

        self.file_length_label = QLabel("File length: ")
        self.file_length_label.setWordWrap(True)
        layout.addWidget(self.file_length_label)

        self.segment_bar = SegmentBar(mode="time_slicer")
        # Connect perturbation signal to handle slicing recalculation
        self.segment_bar.perturbation_changed.connect(self.on_perturbation_changed)
        layout.addWidget(self.segment_bar)

        button_layout = QHBoxLayout()
        self.copy_full_path_button = self.create_copy_button("Copy Full Path", self.copy_full_path)
        self.copy_relative_path_button = self.create_copy_button("Copy Relative Path", self.copy_relative_path)
        self.copy_file_name_button = self.create_copy_button("Copy File Name", self.copy_file_name)

        button_layout.addWidget(self.copy_full_path_button)
        button_layout.addWidget(self.copy_relative_path_button)
        button_layout.addWidget(self.copy_file_name_button)

        layout.addLayout(button_layout)

        self.setLayout(layout)

    def create_copy_button(self, text, slot):
        button = QPushButton(text)
        button.clicked.connect(slot)
        button.installEventFilter(self)
        return button

    def eventFilter(self, obj, event):
        if isinstance(obj, QPushButton):
            if event.type() == QEvent.HoverEnter:
                preview_text = self.get_preview_text(obj.text())
                QToolTip.showText(QCursor.pos(), preview_text)
            elif event.type() == QEvent.HoverLeave:
                QToolTip.hideText()
        return super().eventFilter(obj, event)

    def get_preview_text(self, button_text):
        if not self.current_file_path:
            return "No file selected"
        
        if "Full Path" in button_text:
            return self.current_file_path
        elif "Relative Path" in button_text:
            try:
                relative_path = os.path.relpath(self.current_file_path)
                return relative_path.replace(os.path.sep, '/')
            except ValueError:
                return self.current_file_path
        elif "File Name" in button_text:
            return os.path.basename(self.current_file_path)
        return ""

    def copy_full_path(self):
        if self.current_file_path:
            QApplication.clipboard().setText(self.current_file_path)
            show_flying_message(self, f"Copied: {self.current_file_path}")
        else:
            show_flying_message(self, "No file selected")

    def copy_relative_path(self):
        if self.current_file_path:
            try:
                relative_path = os.path.relpath(self.current_file_path)
                unified_path = relative_path.replace(os.path.sep, '/')
                QApplication.clipboard().setText(unified_path)
                show_flying_message(self, f"Copied: {unified_path}")
            except ValueError:
                self.copy_full_path()
        else:
            show_flying_message(self, "No file selected")

    def copy_file_name(self):
        if self.current_file_path:
            file_name = os.path.basename(self.current_file_path)
            QApplication.clipboard().setText(file_name)
            show_flying_message(self, f"Copied: {file_name}")
        else:
            show_flying_message(self, "No file selected")

    # drag and drop #
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            self.drop_label.setProperty("dragOver", True)
            self.drop_label.style().unpolish(self.drop_label)
            self.drop_label.style().polish(self.drop_label)
            self.drop_label.setText("Drop to load file")
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.drop_label.setProperty("dragOver", False)
        self.drop_label.style().unpolish(self.drop_label)
        self.drop_label.style().polish(self.drop_label)
        self.drop_label.setText("Drag a media file here to load")
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self.drop_label.setProperty("dragOver", False)
        self.drop_label.style().unpolish(self.drop_label)
        self.drop_label.style().polish(self.drop_label)
        files = [u.toLocalFile() for u in event.mimeData().urls()]
        if files:
            self.current_file_path = files[0]
            self.drop_label.setText("Probing dropped file...")
            self.update_file_info(
                success_drop_text="File opened successfully from drag and drop!",
                failure_drop_text="Failed to load dropped file",
            )
    # end frag and drop #

    # click to open file #
    def open_file_dialog(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Open Media File", "medias",
            "Media Files (*.mp3 *.mp4 *.avi *.mov *.wav *.m4a)")
        if file_path:
            self.current_file_path = file_path
            self.drop_label.setText("Probing selected file...")
            self.update_file_info(
                success_drop_text="File opened successfully from explorer!",
                failure_drop_text="Failed to load selected file",
            )
    # end click to open file #

    def _start_async_probe(
        self,
        file_path,
        notify_other_tabs=True,
        external_slices=None,
        success_drop_text=None,
        failure_drop_text=None,
    ):
        self._probe_request_id += 1
        req_id = self._probe_request_id

        # Clear stale metadata while probing
        self.file_duration = 0
        self.file_audio_bitrate = 0
        self.can_copy_codec = False
        self.needs_transcoding = False
        self.effective_bitrate = 0
        self.output_format = None
        self.external_slices = list(external_slices) if external_slices is not None else None

        self.file_length_label.setText("File length: Probing media metadata...")
        self.segment_bar.set_loading(True, "Loading media info...")

        self._pending_probe_meta[req_id] = {
            "notify_other_tabs": notify_other_tabs,
            "success_drop_text": success_drop_text,
            "failure_drop_text": failure_drop_text,
        }

        thread = MediaProbeThread(req_id, file_path, parent=self)
        self._probe_threads.add(thread)
        thread.probe_succeeded.connect(self._on_probe_succeeded)
        thread.probe_failed.connect(self._on_probe_failed)
        thread.finished.connect(lambda t=thread: self._on_probe_thread_finished(t))
        thread.start()

    def _on_probe_thread_finished(self, thread):
        self._probe_threads.discard(thread)
        thread.deleteLater()

    def _on_probe_succeeded(self, req_id, info):
        meta = self._pending_probe_meta.pop(req_id, None) or {}
        if req_id != self._probe_request_id:
            return

        self.file_duration = info.duration
        self.file_audio_bitrate = info.audio_bitrate
        self.can_copy_codec = info.can_copy_codec
        codec_str = " (can copy)" if self.can_copy_codec else " (needs transcode)"
        self.file_length_label.setText(
            f"File length: {self.file_duration:.2f} seconds, "
            f"Audio bitrate: {self.file_audio_bitrate/1000:.2f} kbps "
            f"[{info.bitrate_source}]{codec_str}")
        if meta.get("success_drop_text"):
            self.drop_label.setText(meta["success_drop_text"])

        self.segment_bar.set_loading(False)
        self.update_segments()

        if meta.get("notify_other_tabs", True):
            main_window = self.get_main_window()
            if main_window and hasattr(main_window, 'update_transcription_tab'):
                main_window.update_transcription_tab(
                    self.current_file_path, self.file_duration, self.segment_bar.segments,
                    self.needs_transcoding, self.effective_bitrate, self.output_format)
            else:
                print("Warning: Could not update transcription tab")

    def _on_probe_failed(self, req_id, error_msg):
        meta = self._pending_probe_meta.pop(req_id, None) or {}
        if req_id != self._probe_request_id:
            return

        self.file_duration = 0
        self.segment_bar.set_loading(False)
        self.segment_bar.set_segments([])
        self.file_length_label.setText(f"Error: {error_msg}")
        if meta.get("failure_drop_text"):
            self.drop_label.setText(meta["failure_drop_text"])

    def update_file_info(self, success_drop_text=None, failure_drop_text=None):
        display_path = add_zero_wide_char_to_str(self.current_file_path)
        self.file_path_label.setText(f"File path: {display_path}")
        self._start_async_probe(
            self.current_file_path,
            notify_other_tabs=True,
            external_slices=None,
            success_drop_text=success_drop_text,
            failure_drop_text=failure_drop_text,
        )

    def get_main_window(self):
        parent = self.parent()
        while parent is not None:
            if hasattr(parent, 'update_transcription_tab'):
                return parent
            parent = parent.parent()
        return None

    def update_segments(self):
        if self.file_duration:
            slices, needs_transcoding, effective_bitrate, output_format = get_time_slices(
                self.file_duration, self.file_audio_bitrate, 
                self.can_copy_codec, self.has_perturbation
            )
            if self.external_slices is not None:
                slices = self.external_slices
            self.needs_transcoding = needs_transcoding
            self.effective_bitrate = effective_bitrate
            self.output_format = output_format
            self.segment_bar.set_segments(slices, needs_transcoding, effective_bitrate)
            # Note: Transcoding info is shown in the segment bar visualization (serrated edges + tooltip)
        else:
            self.segment_bar.set_segments([])

    def apply_external_slices(self, file_path, slices):
        """Adopt a slice plan pushed from another tab (VAD) and re-probe the file asynchronously."""
        if file_path != self.current_file_path:
            self.current_file_path = file_path
            display_path = add_zero_wide_char_to_str(file_path)
            self.file_path_label.setText(f"File path: {display_path}")
        invalidate_probe_cache(file_path)
        self._start_async_probe(
            file_path,
            notify_other_tabs=False,
            external_slices=list(slices),
        )

    def on_perturbation_changed(self, seed):
        """Handle perturbation toggle - recalculate slicing as it affects can_copy"""
        was_perturbation = self.has_perturbation
        self.has_perturbation = (seed is not None)
        
        # Only recalculate if we have a file loaded and perturbation state changed
        if self.file_duration > 0 and was_perturbation != self.has_perturbation:
            old_can_copy = self.can_copy_codec and not was_perturbation
            new_can_copy = self.can_copy_codec and not self.has_perturbation
            
            # Recalculate slicing
            self.update_segments()
            
            # Show flying message to inform user
            if old_can_copy and not new_can_copy:
                from .flying_message import show_flying_message
                show_flying_message(self, "Perturbation enabled: Audio will be re-encoded")
            elif not old_can_copy and new_can_copy:
                from .flying_message import show_flying_message
                show_flying_message(self, "Perturbation disabled: Audio can be copied without re-encoding")
            
            # Update main window with new slicing info
            main_window = self.get_main_window()
            if main_window and hasattr(main_window, 'update_transcription_tab'):
                main_window.update_transcription_tab(
                    self.current_file_path, self.file_duration, self.segment_bar.segments,
                    self.needs_transcoding, self.effective_bitrate, self.output_format)
    
    def reload_application(self):
        QApplication.quit()
        subprocess.Popen([sys.executable] + sys.argv)
