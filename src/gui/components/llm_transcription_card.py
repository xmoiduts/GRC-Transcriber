from PyQt5.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QWidget

from src.transcriber_core.llm_audio_transcriber import FULL, PROMPT_FILE, STATELESS, SUMMARY, TASK_KEY
from .task_card import TaskCard


class LlmTranscriptionCard(TaskCard):
    def __init__(self, parent=None):
        super().__init__("Gemini Audio Transcription", TASK_KEY, str(PROMPT_FILE), parent)
        # The tab already owns the Start/Stop controls and slice selection.
        self.start_button.hide()
        self.prompt_edit.setMaximumHeight(110)
        self.user_input.setPlaceholderText("主播、游戏角色名和区分线索；可粘贴相关 context-card 摘要")

        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel("Context handoff:"))
        self.context_mode = QComboBox()
        self.context_mode.addItem("Summary + Tail", SUMMARY)
        self.context_mode.addItem("Full Text History", FULL)
        self.context_mode.addItem("Stateless", STATELESS)
        layout.addWidget(self.context_mode)
        layout.addWidget(QLabel("Parts / call:"))
        self.batch_size = QComboBox()
        for count in range(1, 6):
            self.batch_size.addItem(str(count), count)
        layout.addWidget(self.batch_size)
        self.retranscribe = QCheckBox("Re-transcribe slices")
        self.retranscribe.setToolTip("Replace successful results for the selected slices, or all slices if none are selected")
        layout.addWidget(self.retranscribe)
        layout.addStretch()
        self.add_control(row)

    def get_batch_size(self) -> int:
        return self.batch_size.currentData()
