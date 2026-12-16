# AI-Assisted Development Note:
# To prevent Windows MAX_PATH (260 character) errors, this module must adhere to the following rule:
#
# DO NOT construct file paths for writing to disk within this file.
#
# All file-writing operations related to transcription results are delegated to the
# `WhisperTranscriber` class, which implements environment-aware path shortening.
# This GUI module receives the final, safe, absolute path of the result directory
# via the `transcription_finished` signal and stores it in `self.last_result_dir`.
#
# Any new feature requiring access to result files MUST use the path from
# `self.last_result_dir` and MUST NOT attempt to guess or reconstruct the path
# from the original media filename.

from PyQt5.QtWidgets import (
    QWidget,
    QHBoxLayout,
    QVBoxLayout,
    QLabel,
    QPushButton,
    QMenu,
    QAction,
    QLineEdit,
    QFormLayout,
    QDialog,
    QDialogButtonBox,
    QProgressBar,
    QMessageBox,
    QToolButton,
)
from PyQt5.QtCore import QThread, pyqtSignal, Qt, QEvent
from .tab_interface import TabInterface
from .segment_bar import SegmentBar
from .slice_manager import SliceManager, SliceStatus
from .grouped_log_view import GroupedLogView, MAIN_TAB_INDEX
from src.transcriber_core.transcriber import WhisperTranscriber
from src.chatbot_core.model_resolver import ModelResolver
from src.chatbot_core.thinking_resolver import resolve_thinking
from src.transcriber_core.llm_audio_transcriber import (
    AudioSlice, LLMAudioTranscriber, TASK_KEY, TranscriptionStopped, invalid_slices, overlaps,
)
from src.transcriber_core.audio_size_checker import (
    check_slice,
    probe_info_from_file,
    load_limits_from_config,
    SliceAudioDecision,
)
from .flying_message import show_flying_message
from .util.add_zero_wide_char_to_str import add_zero_wide_char_to_str
from .components.llm_transcription_card import LlmTranscriptionCard
from .components.model_selector import ModelSelectorWidget
from src.util.open_in_tools import (
    OpenInTool,
    OpenInUsageStore,
    load_open_in_tools,
    probe_open_in_tools,
    launch_open_in_tool,
)
import os
import sys
import subprocess
import time
import threading
import concurrent.futures
import heapq
from collections import deque
from pathlib import Path
from typing import Optional, Any


class SettingsDialog(QDialog):
    def __init__(self, parent=None, concurrency=4, delay=15, transcode_workers=None):
        super().__init__(parent)
        self.setWindowTitle("Transcription Settings")
        self.setModal(True)

        layout = QFormLayout()

        self.concurrency_input = QLineEdit(str(concurrency))
        self.delay_input = QLineEdit(str(delay))
        default_tw = (
            transcode_workers
            if transcode_workers is not None
            else max(1, (os.cpu_count() or 4) // 4)
        )
        self.transcode_workers_input = QLineEdit(str(default_tw))

        layout.addRow("API Concurrency:", self.concurrency_input)
        layout.addRow("Delay between API calls (seconds):", self.delay_input)
        layout.addRow("Transcode workers:", self.transcode_workers_input)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        main_layout = QVBoxLayout()
        main_layout.addLayout(layout)
        main_layout.addWidget(buttons)
        self.setLayout(main_layout)

    def get_values(self):
        try:
            concurrency = int(self.concurrency_input.text())
            delay = int(self.delay_input.text())
            tw = int(self.transcode_workers_input.text())
            return concurrency, delay, tw
        except ValueError:
            return None, None, None


class AudioSizeCheckThread(QThread):
    """Background per-slice audio size check."""

    progress_signal = pyqtSignal(int, int)  # done, total
    decision_signal = pyqtSignal(int, object)  # slice_index, SliceAudioDecision
    finished_signal = pyqtSignal(str)  # summary message
    log_signal = pyqtSignal(str)  # main-tab messages
    warning_signal = pyqtSignal(bool)  # True if any exceeds_hard_after_transcode

    def __init__(
        self,
        file_path,
        slice_manager: SliceManager,
        soft_limit,
        hard_limit,
        min_bitrate,
        perturbation_enabled: bool,
        parent=None,
    ):
        super().__init__(parent)
        self.file_path = file_path
        self.slice_manager = slice_manager
        self.soft_limit = soft_limit
        self.hard_limit = hard_limit
        self.min_bitrate = min_bitrate
        self.perturbation_enabled = perturbation_enabled
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        total = self.slice_manager.get_slice_count()
        if total == 0 or not self.file_path:
            self.finished_signal.emit("No slices to check")
            return

        try:
            probe_info = probe_info_from_file(self.file_path)
        except Exception as e:
            self.log_signal.emit(f"Probe failed: {e}. Falling back to copy for all slices.")
            for i in range(total):
                if self._stop:
                    break
                slice_info = self.slice_manager.get_slice(i)
                decision = SliceAudioDecision(
                    mode="copy",
                    output_format=None,
                    target_bitrate=128000,
                    estimated_size=0,
                    error=str(e),
                )
                self.decision_signal.emit(i, decision)
                self.progress_signal.emit(i + 1, total)
            self.warning_signal.emit(False)
            self.finished_signal.emit(f"Check failed (fallback copy): {e}")
            return

        copy_n = 0
        transcode_n = 0
        err_n = 0
        warn = False

        for i in range(total):
            if self._stop:
                break
            slice_info = self.slice_manager.get_slice(i)
            if slice_info is None:
                continue
            try:
                decision = check_slice(
                    self.file_path,
                    slice_info.actual_start,
                    slice_info.duration,
                    probe_info,
                    perturbation=self.perturbation_enabled,
                    soft_limit_bytes=self.soft_limit,
                    hard_limit_bytes=self.hard_limit,
                    min_transcode_bitrate=self.min_bitrate,
                )
            except Exception as e:
                decision = SliceAudioDecision(
                    mode="copy",
                    output_format=None,
                    target_bitrate=probe_info.audio_bitrate,
                    estimated_size=0,
                    error=str(e),
                )
                self.log_signal.emit(f"Slice #{i} size check error: {e} (fallback copy)")

            if decision.error:
                err_n += 1
                self.log_signal.emit(
                    f"Slice #{i} check error: {decision.error} (fallback {decision.mode})"
                )
            if decision.mode == "copy":
                copy_n += 1
            else:
                transcode_n += 1
            if decision.exceeds_hard_after_transcode:
                warn = True
                self.log_signal.emit(
                    f"WARNING: Slice #{i} may still exceed hard limit after transcode "
                    f"({slice_info.duration:.0f}s @ {decision.target_bitrate/1000:.0f}kbps)"
                )

            self.decision_signal.emit(i, decision)
            self.progress_signal.emit(i + 1, total)

        summary = f"Audio size check done: {copy_n} copy / {transcode_n} transcode"
        if err_n:
            summary += f" ({err_n} errors, fallback applied)"
        self.warning_signal.emit(warn)
        self.finished_signal.emit(summary)


class ToolProbeThread(QThread):
    """Background thread probing configured 'Open In' executables without blocking UI."""

    probed_signal = pyqtSignal(list, list)

    def __init__(self, tools, parent=None):
        super().__init__(parent)
        self._tools = list(tools)

    def run(self):
        available, undetected = probe_open_in_tools(self._tools)
        self.probed_signal.emit(available, undetected)


class TranscriptionNewTab(TabInterface):
    MAX_DIRECT_OPEN_IN_TOOLS = 3
    HIDE_MORE_WHEN_EMPTY = True

    def __init__(self):
        super().__init__("Transcription New")
        self.transcriber = WhisperTranscriber()
        self.config = self._load_config()
        self.concurrency = 4
        self.api_delay = 30
        self.transcode_workers = max(1, (os.cpu_count() or 4) // 4)
        self.perturbation_seed = None
        self.preserve_audio_clips = False
        self.dry_run = False
        self._open_in_usage_store = OpenInUsageStore()
        self._available_open_in_tools = []
        self._overflow_open_in_tools = []
        self._undetected_open_in_tools = []
        self._open_in_buttons = []
        self._tool_probe_thread = None
        self.file_path = None
        self.duration = None
        self.slices = None
        self.needs_transcoding = False  # legacy global hint from slicer
        self.target_bitrate = 128000
        self.output_format = None
        self.last_result_dir = None
        self.transcription_in_progress = False
        self._check_thread = None
        self._selected_backend = None
        self._deferred_slice_update = None
        self._gemini_scope = []

        soft, hard, min_br = load_limits_from_config(
            (self.config or {}).get("tasks", {}).get("transcription", {})
        )
        self.soft_limit = soft
        self.hard_limit = hard
        self.min_transcode_bitrate = min_br
        self.init_ui()
        self._start_open_in_tool_probe()

    def _load_config(self):
        try:
            with open("config.yaml", "r", encoding="utf-8") as f:
                import yaml

                return yaml.safe_load(f) or {}
        except Exception as e:
            print(f"Error loading config: {e}")
            return {}

    def _legacy_models(self):
        return (self.config.get("tasks", {}).get("transcription", {}).get("models") or {})

    def _audio_model_filter(self, model, config):
        scheme = config.get("api-scheme")
        if scheme == "google-gemini":
            return ("audio-transcription" in (config.get("applicable-tasks") or [])
                    and "audio-input" in (config.get("additional-capabilities") or []))
        return scheme == "openai-whisper" or (not scheme and model in self._legacy_models())

    def _on_model_changed(self, model, provider):
        old = self._selected_backend
        self._selected_backend = (model, provider)
        gemini = self._is_gemini()
        self.prompt_toggle.setVisible(gemini)
        self.llm_card.setVisible(gemini and self.prompt_toggle.isChecked())
        if gemini:
            config = ModelResolver().resolve(model, provider)
            if config:
                supported = resolve_thinking(config, None, task_key=TASK_KEY).ui_supported_levels
                self.llm_card.set_supported_thinking_levels(supported or ["auto"])
        if old is not None and old != self._selected_backend:
            sm = self.segment_bar.slice_manager
            for index in range(sm.get_slice_count()):
                if sm.get_slice_status(index) != SliceStatus.SELECTED:
                    sm.reset_slice_to_idle(index)
        if old != self._selected_backend and self.file_path and self.slices:
            self._start_audio_size_check()

    def _is_gemini(self):
        model, _ = self.model_selector.get_current_selection()
        return self.config.get("api", {}).get("models", {}).get(model, {}).get("api-scheme") == "google-gemini"

    def init_ui(self):
        layout = QVBoxLayout()

        top_section = QVBoxLayout()
        self.file_info_label = QLabel("No file selected")
        self.file_info_label.setWordWrap(True)
        top_section.addWidget(self.file_info_label)
        self.segment_bar = SegmentBar(mode="transcription")
        self.segment_bar.perturbation_changed.connect(self.set_perturbation_seed)
        top_section.addWidget(self.segment_bar)

        self.check_status_label = QLabel("")
        self.check_status_label.setWordWrap(True)
        self.check_status_label.setStyleSheet("color: #555555;")
        top_section.addWidget(self.check_status_label)

        # Keep segment bar colors / log tabs in sync
        self.segment_bar.slice_manager.slice_status_changed.connect(
            self._on_slice_status_for_logs
        )
        self.segment_bar.slice_manager.slice_progress_changed.connect(
            self._on_slice_progress_for_logs
        )
        self.segment_bar.slice_manager.slice_start_changed.connect(lambda _: self._show_gemini_validation())

        progress_section = QVBoxLayout()
        self.progress_bar = QProgressBar()
        self.progress_bar.hide()
        progress_section.addWidget(self.progress_bar)

        middle_section = QVBoxLayout()
        self.prompt_toggle = QToolButton()
        self.prompt_toggle.setText("Gemini transcription prompt")
        self.prompt_toggle.setCheckable(True)
        self.prompt_toggle.setChecked(True)
        self.prompt_toggle.hide()
        self.llm_card = LlmTranscriptionCard(self)
        self.llm_card.hide()
        self.prompt_toggle.toggled.connect(self.llm_card.setVisible)
        middle_section.addWidget(self.prompt_toggle)
        middle_section.addWidget(self.llm_card)
        self.log_view = GroupedLogView()
        middle_section.addWidget(self.log_view, 1)

        # External tool button bar (shown immediately upon entering the tab)
        self.tool_bar = QHBoxLayout()
        self.open_dir_btn = QPushButton("Open Result Dir")
        self.open_dir_btn.clicked.connect(self.open_result_directory)
        self.tool_bar.addWidget(self.open_dir_btn)

        self.open_in_buttons_layout = QHBoxLayout()
        self.open_in_buttons_layout.setContentsMargins(0, 0, 0, 0)
        self.tool_bar.addLayout(self.open_in_buttons_layout)

        self.more_tools_btn = QPushButton("More...")
        self.more_tools_btn.clicked.connect(self.show_more_tools_menu)
        self.more_tools_btn.hide()
        self.tool_bar.addWidget(self.more_tools_btn)

        self.tool_bar.addStretch()

        bottom_section = QHBoxLayout()
        self.model_selector = ModelSelectorWidget(
            "audio-transcription", model_filter=self._audio_model_filter, parent=self
        )
        self.model_selector.selection_confirmed.connect(self._on_model_changed)
        models = self.config.get("api", {}).get("models", {})
        for model in self._legacy_models():
            providers = models.get(model, {}).get("providers") or {}
            if providers and self.model_selector.set_selection(model, next(iter(providers))):
                self._on_model_changed(model, next(iter(providers)))
                break

        self.settings_button = QPushButton("⚙")
        self.settings_button.setObjectName("settings_button")
        self.settings_button.setFixedSize(32, 32)
        self.settings_button.clicked.connect(self.show_settings_dialog)
        self.settings_button.setContextMenuPolicy(Qt.CustomContextMenu)
        self.settings_button.customContextMenuRequested.connect(self.show_settings_menu)

        self.transcribe_button = QPushButton("Transcribe")
        self.transcribe_button.clicked.connect(self.start_transcription)
        self.transcribe_button.setEnabled(False)
        self.transcribe_button.installEventFilter(self)

        self.stop_button = QPushButton("⏹")
        self.stop_button.setObjectName("stop_button")
        self.stop_button.clicked.connect(self.stop_transcription)
        self.stop_button.setEnabled(False)
        self.stop_button.setFixedSize(32, 32)

        bottom_section.addStretch()
        bottom_section.addWidget(self.model_selector)
        bottom_section.addStretch()
        bottom_section.addWidget(self.settings_button)
        bottom_section.addWidget(self.stop_button)
        bottom_section.addWidget(self.transcribe_button)

        layout.addLayout(top_section)
        layout.addLayout(progress_section)
        layout.addLayout(middle_section, stretch=1)
        layout.addLayout(self.tool_bar)
        layout.addLayout(bottom_section)
        self.setLayout(layout)

    def _on_slice_status_for_logs(self, slice_index: int, status_value: str):
        self.log_view.set_slice_status(slice_index, status_value)
        if not self.transcription_in_progress:
            self._show_gemini_validation()

    def _on_slice_progress_for_logs(self, slice_index: int, pct: float):
        self.log_view.set_slice_progress(slice_index, pct)

    def eventFilter(self, obj, event):
        if obj == self.transcribe_button:
            if event.type() == QEvent.Enter and not self.transcription_in_progress:
                self.mark_slices_for_transcription()
            elif event.type() == QEvent.Leave and not self.transcription_in_progress:
                self.segment_bar.clear_marked_slices()
        return super().eventFilter(obj, event)

    def mark_slices_for_transcription(self):
        if not hasattr(self.segment_bar, "slice_manager"):
            return
        slice_manager = self.segment_bar.slice_manager
        self.segment_bar.set_marked_slices(self._selected_indices())

    def _selected_indices(self):
        manager = self.segment_bar.slice_manager
        selected = manager.get_selected_slices()
        if selected:
            return selected
        if self._is_gemini():
            return list(range(manager.get_slice_count()))
        return manager.get_transcribable_slices()

    def _gemini_slices(self):
        manager = self.segment_bar.slice_manager
        return [
            AudioSlice.from_display(i, item.start_time, item.duration, item.actual_start)
            for i, item in enumerate(manager.slices)
        ]

    def _show_gemini_validation(self):
        if not self._is_gemini() or not self.slices:
            return []
        slices = self._gemini_slices()
        selected = set(self._selected_indices())
        invalid = invalid_slices(item for item in slices if item.index in selected)
        message = "Gemini: audio must be under 300s per slice; MP3, sequential API calls."
        if invalid:
            details = ", ".join(f"#{item.index + 1} ({item.duration:.3f}s)" for item in invalid)
            message = f"Gemini: adjust these slices in Time Slicer / VAD-exp: {details}. Limit: < 300s."
        self.check_status_label.setStyleSheet("color: #b00020; font-weight: bold;" if invalid else "color: #555555;")
        self.check_status_label.setText(message)
        return invalid

    def update_from_other_tab(self, data):
        if self.transcription_in_progress:
            self._deferred_slice_update = (self.update_from_other_tab, (data,))
            return
        self.file_path = data.get("file_path")
        self.duration = data.get("duration")
        self.slices = data.get("slices")
        self.needs_transcoding = data.get("needs_transcoding", False)
        self.target_bitrate = data.get("effective_bitrate", 128000)
        self.output_format = data.get("output_format")
        if self.file_path and self.duration:
            display_path = add_zero_wide_char_to_str(self.file_path)
            self.file_info_label.setText(
                f"File: {display_path} | Duration: {self.duration:.2f}s"
            )
            self.transcribe_button.setEnabled(True)
            self.segment_bar.set_segments(
                self.slices, self.needs_transcoding, self.target_bitrate
            )
            self._start_audio_size_check()
        else:
            self.file_info_label.setText("No file selected")
            self.transcribe_button.setEnabled(False)
            self.segment_bar.set_segments([])
            self.check_status_label.setText("")

    def replace_slices(self, file_path, duration, slices, needs_transcoding=None, target_bitrate=None):
        """Replace the slice data; transcoding hints are kept unless given."""
        if self.transcription_in_progress:
            self._deferred_slice_update = (
                self.replace_slices, (file_path, duration, slices, needs_transcoding, target_bitrate)
            )
            return
        self.file_path = file_path
        self.duration = duration
        self.slices = slices
        if needs_transcoding is not None:
            self.needs_transcoding = needs_transcoding
        if target_bitrate is not None:
            self.target_bitrate = target_bitrate
        if self.file_path and self.duration:
            display_path = add_zero_wide_char_to_str(self.file_path)
            self.file_info_label.setText(
                f"File: {display_path} | Duration: {self.duration:.2f}s"
            )
            self.transcribe_button.setEnabled(True)
            self.segment_bar.set_segments(
                self.slices,
                self.needs_transcoding,
                self.target_bitrate,
            )
            self._start_audio_size_check()
        else:
            self.file_info_label.setText("No file selected")
            self.transcribe_button.setEnabled(False)
            self.segment_bar.set_segments([])
            self.check_status_label.setText("")

    def _start_audio_size_check(self):
        if self._check_thread and self._check_thread.isRunning():
            self._check_thread.stop()
            self._check_thread.wait(2000)

        sm = self.segment_bar.slice_manager
        sm.clear_decisions()
        if self._is_gemini():
            self._show_gemini_validation()
            return

        self.check_status_label.setStyleSheet("color: #555555;")
        total = sm.get_slice_count()
        self.check_status_label.setText(
            f"Checking audio size to decide transcoding… (0/{total})"
        )

        self._check_thread = AudioSizeCheckThread(
            self.file_path,
            sm,
            self.soft_limit,
            self.hard_limit,
            self.min_transcode_bitrate,
            perturbation_enabled=self.perturbation_seed is not None,
        )
        self._check_thread.progress_signal.connect(self._on_check_progress)
        self._check_thread.decision_signal.connect(self._on_check_decision)
        self._check_thread.finished_signal.connect(self._on_check_finished)
        self._check_thread.log_signal.connect(
            lambda msg: self.log_view.append_log(MAIN_TAB_INDEX, msg)
        )
        self._check_thread.warning_signal.connect(self._on_check_warning)
        self._check_thread.start()

    def _on_check_progress(self, done, total):
        if self.sender() is not self._check_thread or self._is_gemini():
            return
        self.check_status_label.setText(
            f"Checking audio size to decide transcoding… ({done}/{total})"
        )

    def _on_check_decision(self, slice_index, decision):
        if self.sender() is not self._check_thread or self._is_gemini():
            return
        self.segment_bar.slice_manager.set_audio_decision(slice_index, decision)

    def _on_check_warning(self, warn: bool):
        if self.sender() is not self._check_thread or self._is_gemini():
            return
        if warn:
            self.check_status_label.setStyleSheet("color: #FFA500; font-weight: bold;")

    def _on_check_finished(self, summary: str):
        if self.sender() is not self._check_thread or self._is_gemini():
            return
        # If warning style already set, keep it; else note-level
        if "color: #FFA500" not in self.check_status_label.styleSheet():
            self.check_status_label.setStyleSheet("color: #555555;")
        self.check_status_label.setText(summary)
        self.log_view.append_log(MAIN_TAB_INDEX, summary)

    def start_transcription(self):
        if self.transcription_in_progress:
            return
        if not self.file_path or not self.duration or not self.slices:
            show_flying_message(self, "Missing required information")
            return

        slice_manager = self.segment_bar.slice_manager
        slices_to_transcribe = self._selected_indices()

        if not slices_to_transcribe:
            show_flying_message(self, "No slices available for transcription")
            return

        try:
            selected_model, selected_provider = self.model_selector.get_current_selection()
            if not selected_model or not selected_provider:
                show_flying_message(self, "Invalid model or provider selection")
                return
            if self._is_gemini():
                self._start_gemini(selected_model, selected_provider, slices_to_transcribe)
                return
            if not self.transcriber.set_model_and_provider(selected_model, selected_provider):
                raise ValueError(f"Invalid configuration for {selected_model} @ {selected_provider}")
            self._begin_run(slices_to_transcribe)

            # Precompute result dir so external tool buttons can open it immediately
            self.last_result_dir = self.transcriber.get_result_dir_for(self.file_path)

            all_slices, all_offsets = slice_manager.get_legacy_format()
            slices_for_transcription = [
                (all_slices[i], all_offsets[i]) for i in slices_to_transcribe
            ]

            self.log_view.append_log(
                MAIN_TAB_INDEX,
                f"Starting transcription: {len(slices_to_transcribe)} slices, "
                f"API concurrency={self.concurrency}, "
                f"transcode workers={self.transcode_workers}, "
                f"api_delay={self.api_delay}s",
            )

            self.transcription_thread = TranscriptionThread(
                self.transcriber,
                self.file_path,
                slices_for_transcription,
                slices_to_transcribe,
                slice_manager,
                self.concurrency,
                self.api_delay,
                self.transcode_workers,
                self.perturbation_seed,
                self.preserve_audio_clips,
                self.dry_run,
            )
            self.transcription_thread.log_signal.connect(self._on_thread_log)
            self.transcription_thread.finished_signal.connect(self.transcription_finished)
            self.transcription_thread.progress_signal.connect(self.progress_bar.setValue)
            self.transcription_thread.start()

            self.stop_button.setEnabled(True)

        except Exception as e:
            import traceback

            error_message = (
                f"Error during transcription: {str(e)}\n\n"
                f"Call Stack:\n{traceback.format_exc()}"
            )
            self.log_view.append_log(MAIN_TAB_INDEX, error_message)
            self.transcription_finished(False)

    def _begin_run(self, indices):
        self.transcribe_button.setEnabled(False)
        self.transcription_in_progress = True
        self.model_selector.setEnabled(False)
        self.llm_card.setEnabled(False)
        self.llm_card.controls_container.setEnabled(False)
        self.segment_bar.setEnabled(False)
        self.progress_bar.setValue(0)
        self.progress_bar.show()
        self.log_view.clear_for_new_run()
        self.segment_bar.set_marked_slices(indices)
        manager = self.segment_bar.slice_manager
        for index in indices:
            manager.set_slice_status(index, SliceStatus.SELECTED)
            item = manager.get_slice(index)
            self.log_view.ensure_slice_tab(
                index, item.start_time, item.duration,
                display_index=index + 1 if self._is_gemini() else None,
            )

    def _start_gemini(self, model, provider, indices):
        if self._show_gemini_validation():
            show_flying_message(self, "Gemini requires actual slices shorter than 300s")
            return
        slices = self._gemini_slices()
        selected = set(indices)
        conflicts = [pair for pair in overlaps(slices) if selected.intersection(pair)]
        if conflicts and not self.dry_run:
            pairs = ", ".join(f"#{left + 1}/#{right + 1}" for left, right in conflicts)
            if QMessageBox.question(
                self, "Overlapping audio",
                f"Slices {pairs} overlap. This can duplicate lines after alignment. Continue?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        config = ModelResolver().resolve(model, provider)
        if not config or config.api_scheme != "google-gemini" or (not config.token and not self.dry_run):
            raise ValueError(f"Gemini model/provider not configured: {model} @ {provider}")
        if not self.llm_card.get_prompt().strip():
            raise ValueError("The transcription prompt is empty")
        result_dir = self.transcriber.get_result_dir_for(self.file_path)
        batch_size = self.llm_card.get_batch_size()
        core = LLMAudioTranscriber(
            config, self.file_path, result_dir, slices,
            self.llm_card.get_prompt(), self.llm_card.get_user_input(),
            self.llm_card.get_thinking_level(), self.llm_card.context_mode.currentData(),
            batch_size=batch_size,
        )
        self._begin_run(indices)
        self.last_result_dir = result_dir
        self._gemini_scope = list(indices)
        batch_info = f" • batch_size={batch_size}" if batch_size > 1 else ""
        self.log_view.append_log(
            MAIN_TAB_INDEX,
            f"{model} @ {provider} • {len(indices)} slices{batch_info} • alignment prefix: {core.prefix}",
        )
        if self.perturbation_seed is not None:
            self.log_view.append_log(MAIN_TAB_INDEX, "Audio perturbation applies to Whisper only.")
        thread = GeminiTranscriptionThread(
            core, indices, self.dry_run, self.preserve_audio_clips, self.llm_card.retranscribe.isChecked()
        )
        self.transcription_thread = thread
        thread.log_signal.connect(self._on_thread_log)
        thread.token_signal.connect(self._on_gemini_token)
        thread.status_signal.connect(self._on_gemini_status)
        thread.finished_signal.connect(self.transcription_finished)
        thread.progress_signal.connect(self.progress_bar.setValue)
        thread.start()
        self.stop_button.setEnabled(True)

    def _on_gemini_token(self, index, text):
        self.log_view.append_log(index, text, newline=False)

    def _on_gemini_status(self, index, status):
        self.segment_bar.slice_manager.set_slice_status(index, SliceStatus(status))

    def _on_thread_log(self, slice_index: int, message: str):
        self.log_view.append_log(slice_index, message)

    def open_result_directory(self):
        result_dir = self._get_result_directory()
        if not result_dir:
            return
        try:
            if sys.platform == "win32":
                os.startfile(result_dir)
            else:
                subprocess.Popen(["xdg-open", result_dir])
        except Exception as e:
            self.log_view.append_log(MAIN_TAB_INDEX, f"Error opening directory: {e}")

    def _start_open_in_tool_probe(self):
        configured_tools = load_open_in_tools(self.config)
        if not configured_tools:
            self._on_open_in_tools_probed([], [])
            return
        self._tool_probe_thread = ToolProbeThread(configured_tools, parent=self)
        self._tool_probe_thread.probed_signal.connect(self._on_open_in_tools_probed)
        self._tool_probe_thread.start()

    def _on_open_in_tools_probed(self, available_tools, undetected_tools):
        self._available_open_in_tools = list(available_tools)
        self._undetected_open_in_tools = list(undetected_tools)
        self._rebuild_open_in_toolbar()

    def _rebuild_open_in_toolbar(self):
        while self.open_in_buttons_layout.count():
            item = self.open_in_buttons_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._open_in_buttons = []

        direct_tools, overflow_tools = (
            self._open_in_usage_store.partition_available_tools(
                self._available_open_in_tools,
                max_direct=self.MAX_DIRECT_OPEN_IN_TOOLS,
            )
        )
        self._overflow_open_in_tools = overflow_tools

        for tool in direct_tools:
            btn = QPushButton(tool.name)
            btn.setToolTip(tool.resolved_path or tool.command)
            btn.clicked.connect(lambda _checked=False, t=tool: self.open_with_tool(t))
            self.open_in_buttons_layout.addWidget(btn)
            self._open_in_buttons.append(btn)

        has_more_items = bool(
            self._overflow_open_in_tools or self._undetected_open_in_tools
        )
        self.more_tools_btn.setVisible(has_more_items or not self.HIDE_MORE_WHEN_EMPTY)

    def show_more_tools_menu(self):
        menu = QMenu(self)
        menu.setToolTipsVisible(True)

        for tool in self._overflow_open_in_tools:
            action = QAction(tool.name, self)
            action.setToolTip(tool.resolved_path or tool.command)
            action.triggered.connect(
                lambda _checked=False, t=tool: self.open_with_tool(t)
            )
            menu.addAction(action)

        if self._overflow_open_in_tools and self._undetected_open_in_tools:
            menu.addSeparator()

        for tool in self._undetected_open_in_tools:
            action = QAction(tool.name, self)
            action.setToolTip(f"Not found in PATH: {tool.probe_target}")
            action.triggered.connect(
                lambda _checked=False, t=tool: self.open_with_tool(t)
            )
            menu.addAction(action)

        if not self._overflow_open_in_tools and not self._undetected_open_in_tools:
            empty_action = QAction("All configured tools are shown", self)
            empty_action.setEnabled(False)
            menu.addAction(empty_action)

        global_pos = self.more_tools_btn.mapToGlobal(
            self.more_tools_btn.rect().bottomLeft()
        )
        menu.exec_(global_pos)

    def open_with_tool(self, tool: OpenInTool):
        result_dir = self._get_result_directory()
        if not result_dir:
            return
        try:
            launch_open_in_tool(tool, result_dir)
            # Persist usage count only; button order stays stable until next launch.
            self._open_in_usage_store.record_use(tool.name)
        except FileNotFoundError:
            self.log_view.append_log(
                MAIN_TAB_INDEX,
                f"{tool.name}: executable not found in system PATH ({tool.command})",
            )
        except Exception as e:
            self.log_view.append_log(
                MAIN_TAB_INDEX, f"Error launching {tool.name}: {e}"
            )

    def _get_result_directory(self):
        candidate_dir = None
        if self.file_path:
            try:
                candidate_dir = self.transcriber.get_result_dir_for(
                    self.file_path, create=False
                )
            except Exception as e:
                self.log_view.append_log(
                    MAIN_TAB_INDEX, f"Failed to resolve result directory: {e}"
                )
                return None
        elif self.last_result_dir:
            candidate_dir = self.last_result_dir

        if not candidate_dir:
            self.log_view.append_log(
                MAIN_TAB_INDEX,
                "Result directory not available. Please select a media file or run a transcription first.",
            )
            return None
        candidate_dir = os.path.abspath(candidate_dir)
        if not os.path.isdir(candidate_dir):
            self.log_view.append_log(
                MAIN_TAB_INDEX, f"Directory not found: {candidate_dir}"
            )
            return None
        self.last_result_dir = candidate_dir
        return candidate_dir

    def transcription_finished(self, success, result_dir=""):
        if success and result_dir:
            self.last_result_dir = result_dir
            self.log_view.append_log(
                MAIN_TAB_INDEX, "Transcription completed successfully"
            )
        else:
            self.log_view.append_log(MAIN_TAB_INDEX, "Transcription failed or stopped")

        manager = self.segment_bar.slice_manager
        for index in self._gemini_scope:
            if manager.get_slice_status(index) not in (SliceStatus.DONE, SliceStatus.FAILURE):
                manager.reset_slice_to_idle(index)
        self._gemini_scope = []
        self.transcribe_button.setEnabled(bool(self.file_path and self.slices))
        self.transcription_in_progress = False
        self.model_selector.setEnabled(True)
        self.llm_card.setEnabled(True)
        self.llm_card.controls_container.setEnabled(True)
        self.segment_bar.setEnabled(True)
        self.progress_bar.hide()
        self.stop_button.setEnabled(False)
        self.segment_bar.clear_marked_slices()
        if self._deferred_slice_update:
            handler, args = self._deferred_slice_update
            self._deferred_slice_update = None
            handler(*args)

    def stop_transcription(self):
        if hasattr(self, "transcription_thread"):
            self.transcription_thread.stop_requested = True
            self.stop_button.setEnabled(False)
            self.log_view.append_log(
                MAIN_TAB_INDEX, "Stopping transcription after current work..."
            )

    def show_settings_dialog(self):
        self.show_settings_menu(self.settings_button.rect().bottomLeft())

    def show_settings_menu(self, position):
        menu = QMenu(self)

        concurrency_action = QAction(f"API Concurrency: {self.concurrency}", self)
        delay_action = QAction(f"API Delay: {self.api_delay}s", self)
        tw_action = QAction(f"Transcode workers: {self.transcode_workers}", self)

        preserve_clips_action = QAction("Preserve cut audio clips", self)
        preserve_clips_action.setCheckable(True)
        preserve_clips_action.setChecked(self.preserve_audio_clips)

        dry_run_action = QAction("Dry Run (Clip only)", self)
        dry_run_action.setCheckable(True)
        dry_run_action.setChecked(self.dry_run)
        dry_run_action.setToolTip(
            "Process audio clips without sending to transcription API"
        )

        concurrency_action.triggered.connect(lambda: self.edit_setting("concurrency"))
        delay_action.triggered.connect(lambda: self.edit_setting("delay"))
        tw_action.triggered.connect(lambda: self.edit_setting("transcode"))
        preserve_clips_action.triggered.connect(
            lambda: self.toggle_preserve_clips(preserve_clips_action.isChecked())
        )
        dry_run_action.triggered.connect(
            lambda: self.toggle_dry_run(dry_run_action.isChecked())
        )

        menu.addAction(concurrency_action)
        menu.addAction(delay_action)
        menu.addAction(tw_action)
        menu.addSeparator()
        menu.addAction(preserve_clips_action)
        menu.addAction(dry_run_action)

        global_pos = self.settings_button.mapToGlobal(position)
        menu.exec_(global_pos)

    def edit_setting(self, setting_type):
        dialog = SettingsDialog(
            self, self.concurrency, self.api_delay, self.transcode_workers
        )
        if dialog.exec_() == QDialog.Accepted:
            concurrency, delay, tw = dialog.get_values()
            if concurrency is not None and delay is not None and tw is not None:
                self.concurrency = max(1, concurrency)
                self.api_delay = max(0, delay)
                self.transcode_workers = max(1, tw)
                show_flying_message(
                    self,
                    f"Settings: API={self.concurrency}, Delay={self.api_delay}s, "
                    f"Transcode={self.transcode_workers}",
                )

    def toggle_preserve_clips(self, checked):
        self.preserve_audio_clips = checked
        status = "enabled" if checked else "disabled"
        show_flying_message(self, f"Preserve audio clips {status}")

    def toggle_dry_run(self, checked):
        self.dry_run = checked
        status = "enabled" if checked else "disabled"
        show_flying_message(self, f"Dry run {status}")

    def set_perturbation_seed(self, seed):
        self.perturbation_seed = seed
        if seed is not None:
            show_flying_message(self, f"Perturbation enabled with seed: {seed:04x}")
        else:
            show_flying_message(self, "Perturbation disabled")
        # Re-check when perturbation toggles (affects copy vs transcode)
        if self.file_path and self.slices and not self.transcription_in_progress:
            self._start_audio_size_check()


class GeminiTranscriptionThread(QThread):
    log_signal = pyqtSignal(int, str)
    token_signal = pyqtSignal(int, str)
    status_signal = pyqtSignal(int, str)
    progress_signal = pyqtSignal(int)
    finished_signal = pyqtSignal(bool, str)

    def __init__(self, core, indices, dry_run, keep_audio, force):
        super().__init__()
        self.core = core
        self.indices = tuple(indices)
        self.dry_run = dry_run
        self.keep_audio = keep_audio
        self.force = force
        self.stop_requested = False
        self.completed = 0

    def _status(self, index, state):
        if state == "failure":
            self.log_signal.emit(index, "\nSlice failed; see Main for details.")
        if state == "done":
            self.completed += 1
            self.progress_signal.emit(int(100 * self.completed / len(self.indices)))
        self.status_signal.emit(index, state)

    def run(self):
        try:
            result = self.core.run(
                self.indices, stopped=lambda: self.stop_requested, status=self._status,
                on_token=self.token_signal.emit, dry_run=self.dry_run,
                keep_audio=self.keep_audio, force=self.force,
            )
        except TranscriptionStopped:
            self.log_signal.emit(MAIN_TAB_INDEX, "Stopped; completed slice files were kept.")
            self.finished_signal.emit(False, str(self.core.result_dir))
        except Exception as exc:
            self.log_signal.emit(MAIN_TAB_INDEX, f"Gemini failed: {exc}")
            self.finished_signal.emit(False, str(self.core.result_dir))
        else:
            self.finished_signal.emit(True, result)


class TranscriptionThread(QThread):
    log_signal = pyqtSignal(int, str)  # slice_index (-1=Main), message
    finished_signal = pyqtSignal(bool, str)
    progress_signal = pyqtSignal(int)

    def __init__(
        self,
        transcriber,
        file_path,
        slices_with_offsets,
        slice_indices,
        slice_manager,
        concurrency,
        api_delay,
        transcode_workers,
        perturbation_seed=None,
        preserve_audio_clips=False,
        dry_run=False,
    ):
        super().__init__()
        self.transcriber = transcriber
        self.file_path = file_path
        self.slices_with_offsets = slices_with_offsets
        self.slice_indices = slice_indices
        self.slice_manager = slice_manager
        self.concurrency = concurrency
        self.api_delay = api_delay
        self.transcode_workers = max(1, transcode_workers)
        self.perturbation_seed = perturbation_seed
        self.preserve_audio_clips = preserve_audio_clips
        self.dry_run = dry_run
        self.stop_requested = False

        self.completed_slices = 0
        self.total_slices = len(slices_with_offsets)
        self.lock = threading.Lock()
        self.last_successful_result_dir = None
        self._fail_event = threading.Event()

    def _emit_progress(self):
        with self.lock:
            self.completed_slices += 1
            progress = int((self.completed_slices / max(self.total_slices, 1)) * 100)
            self.progress_signal.emit(progress)

    def _wait_decision(self, slice_index: int) -> Optional[Any]:
        """Wait until audio decision is ready. Returns decision or None if stopped."""
        slice_info = self.slice_manager.get_slice(slice_index)
        if slice_info is None:
            return None
        while not slice_info.decision_ready.wait(timeout=0.2):
            if self.stop_requested or self._fail_event.is_set():
                return None
        return slice_info.audio_decision

    def run(self):
        try:
            self._run_pipeline()
        except Exception as e:
            self.log_signal.emit(MAIN_TAB_INDEX, f"Error during transcription: {e}")
            self.finished_signal.emit(False, "")

    def _run_pipeline(self):
        max_parallel = max(1, self.concurrency)
        remaining = deque(
            (task_i, self.slice_indices[task_i], slice_start, duration, actual_start)
            for task_i, ((slice_start, duration), actual_start) in enumerate(
                self.slices_with_offsets
            )
        )
        active_prepare = {}  # future -> (task_i, slice_index)
        ready_heap = []      # min-heap of (task_i, slice_index, prepared)
        active_api = {}      # future -> (slice_index, prepared)
        last_api_submit: Optional[float] = None

        def stop_flag():
            return self.stop_requested or self._fail_event.is_set()

        def cleanup_prepared(prepared):
            self._cleanup_prepared(prepared)

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=self.transcode_workers
        ) as prepare_pool, concurrent.futures.ThreadPoolExecutor(
            max_workers=max_parallel
        ) as api_pool:
            while (
                not stop_flag()
                and (remaining or active_prepare or ready_heap or active_api)
            ):
                # 1. Stage 2 dispatch (API in process <= max_parallel, paced by api_delay,
                #    min task_i first among ready slices)
                while ready_heap and len(active_api) < max_parallel and not stop_flag():
                    now = time.monotonic()
                    if last_api_submit is not None and self.api_delay > 0:
                        if (now - last_api_submit) < self.api_delay:
                            break
                    _task_i, slice_index, prepared = heapq.heappop(ready_heap)
                    self.slice_manager.set_slice_status(
                        slice_index, SliceStatus.TRANSCRIBING
                    )
                    api_fut = api_pool.submit(
                        self._api_one, slice_index, prepared, stop_flag
                    )
                    active_api[api_fut] = (slice_index, prepared)
                    last_api_submit = time.monotonic()

                # 2. Stage 1 admission (prepare + ready buffer <= max_parallel, in order)
                while (
                    remaining
                    and (len(active_prepare) + len(ready_heap)) < max_parallel
                    and not stop_flag()
                ):
                    task_i, slice_index, slice_start, duration, actual_start = (
                        remaining.popleft()
                    )
                    self.slice_manager.set_slice_status(
                        slice_index, SliceStatus.WAITING_TRANSCODE
                    )
                    fut = prepare_pool.submit(
                        self._prepare_one,
                        task_i,
                        slice_index,
                        slice_start,
                        duration,
                        actual_start,
                        stop_flag,
                    )
                    active_prepare[fut] = (task_i, slice_index)

                if stop_flag():
                    break

                # 3. Wait for any active prepare/API completion or api_delay expiry
                wait_timeout = 0.15
                if (
                    ready_heap
                    and len(active_api) < max_parallel
                    and last_api_submit is not None
                    and self.api_delay > 0
                ):
                    delay_left = self.api_delay - (time.monotonic() - last_api_submit)
                    if delay_left <= 0:
                        continue
                    wait_timeout = min(wait_timeout, delay_left)

                wait_set = set(active_prepare.keys()) | set(active_api.keys())
                if not wait_set:
                    if ready_heap:
                        time.sleep(max(0.01, wait_timeout))
                    continue

                done, _ = concurrent.futures.wait(
                    wait_set,
                    timeout=wait_timeout,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )

                # 4. Drain ALL completed futures before next dispatch so simultaneous
                #    prepare completions enter ready_heap together and dispatch in order.
                for fut in done:
                    if fut in active_prepare:
                        task_i, slice_index = active_prepare.pop(fut)
                        try:
                            prepared = fut.result()
                        except Exception as e:
                            self.slice_manager.set_slice_status(
                                slice_index, SliceStatus.FAILURE
                            )
                            self.log_signal.emit(
                                slice_index, f"Prepare failed: {e}"
                            )
                            self._fail_event.set()
                            continue

                        if prepared is None:
                            if self.stop_requested or self._fail_event.is_set():
                                continue
                            self.slice_manager.set_slice_status(
                                slice_index, SliceStatus.FAILURE
                            )
                            self.log_signal.emit(slice_index, "Prepare returned None")
                            self._fail_event.set()
                            continue

                        if stop_flag():
                            cleanup_prepared(prepared)
                            continue

                        self.slice_manager.set_slice_status(
                            slice_index, SliceStatus.TRANSCODED
                        )
                        heapq.heappush(ready_heap, (task_i, slice_index, prepared))
                    elif fut in active_api:
                        slice_index, _prepared = active_api.pop(fut)
                        try:
                            ok = fut.result()
                            if not ok and not self.stop_requested:
                                self._fail_event.set()
                        except Exception as e:
                            self.log_signal.emit(slice_index, f"API error: {e}")
                            self.slice_manager.set_slice_status(
                                slice_index, SliceStatus.FAILURE
                            )
                            self._fail_event.set()

            if stop_flag():
                for fut, (_task_i, slice_index) in list(active_prepare.items()):
                    if fut.cancel():
                        self.slice_manager.set_slice_status(
                            slice_index, SliceStatus.SELECTED
                        )
                for fut, (slice_index, prepared) in list(active_api.items()):
                    if fut.cancel():
                        cleanup_prepared(prepared)
                        if self.stop_requested:
                            self.slice_manager.set_slice_status(
                                slice_index, SliceStatus.SELECTED
                            )
                while ready_heap:
                    _task_i, slice_index, prepared = heapq.heappop(ready_heap)
                    cleanup_prepared(prepared)
                    if self.stop_requested:
                        self.slice_manager.set_slice_status(
                            slice_index, SliceStatus.SELECTED
                        )
                for fut in list(active_prepare.keys()):
                    if not fut.cancelled():
                        try:
                            prepared = fut.result()
                        except Exception:
                            prepared = None
                        cleanup_prepared(prepared)

        any_fail = self._fail_event.is_set()
        if self.stop_requested:
            self.log_signal.emit(MAIN_TAB_INDEX, "Transcription stopped by user")
            self.finished_signal.emit(False, self.last_successful_result_dir or "")
        elif any_fail:
            self.finished_signal.emit(False, self.last_successful_result_dir or "")
        else:
            self.finished_signal.emit(
                True, self.last_successful_result_dir or ""
            )

    def _prepare_one(
        self, task_i, slice_index, slice_start, duration, actual_start, stop_flag
    ):
        self.log_signal.emit(
            slice_index,
            f"Waiting for audio size check… "
            f"(segment {task_i + 1}/{self.total_slices})",
        )
        decision = self._wait_decision(slice_index)
        if decision is None or stop_flag():
            return None

        needs_transcoding = decision.mode == "transcode"
        output_format = decision.output_format
        target_bitrate = decision.target_bitrate or 128000

        self.log_signal.emit(
            slice_index,
            f"Decision: {decision.mode}, format={output_format}, "
            f"bitrate={target_bitrate/1000:.0f}kbps, "
            f"est={decision.estimated_size}, real={decision.real_size}",
        )
        self.slice_manager.set_slice_status(slice_index, SliceStatus.TRANSCODING)

        def progress_cb(pct):
            self.slice_manager.set_slice_progress(slice_index, pct)

        prepared = self.transcriber.prepare_audio_segment(
            input_file=self.file_path,
            display_start=int(slice_start),
            actual_start=int(actual_start),
            duration=int(duration),
            log_callback=lambda msg: self.log_signal.emit(slice_index, msg),
            progress_callback=progress_cb,
            perturbation_seed=self.perturbation_seed,
            needs_transcoding=needs_transcoding,
            target_bitrate=target_bitrate,
            output_format=output_format,
            preserve_audio_clips=self.preserve_audio_clips,
            stop_flag=stop_flag,
        )
        return prepared

    @staticmethod
    def _cleanup_prepared(prepared):
        if not prepared or not isinstance(prepared, dict):
            return
        audio_seg = prepared.get("audio_segment")
        if audio_seg is None:
            return
        try:
            seg_path = Path(audio_seg)
            if seg_path.exists():
                seg_path.unlink()
        except Exception:
            pass

    def _api_one(self, slice_index, prepared, stop_flag):
        if stop_flag():
            self._cleanup_prepared(prepared)
            return False
        self.slice_manager.set_slice_status(slice_index, SliceStatus.TRANSCRIBING)
        result = self.transcriber.transcribe_prepared(
            prepared,
            cleanup_tmp=True,
            log_callback=lambda msg: self.log_signal.emit(slice_index, msg),
            dry_run=self.dry_run,
        )
        if result is None:
            self.slice_manager.set_slice_status(slice_index, SliceStatus.FAILURE)
            self.log_signal.emit(slice_index, "Transcription failed")
            return False

        with self.lock:
            self.last_successful_result_dir = result.get("result_dir")
        self.slice_manager.set_slice_status(slice_index, SliceStatus.DONE)
        self._emit_progress()
        self.log_signal.emit(slice_index, "Completed")
        return True
