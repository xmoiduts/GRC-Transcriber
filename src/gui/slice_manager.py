from enum import Enum
from typing import List, Tuple, Dict, Optional, Any
from PyQt5.QtCore import QObject, pyqtSignal
import threading


class SliceStatus(Enum):
    IDLE = "idle"
    SELECTED = "selected"
    WAITING_TRANSCODE = "waiting_transcode"
    TRANSCODING = "transcoding"
    TRANSCODED = "transcoded"  # waiting for API
    TRANSCRIBING = "transcribing"
    DONE = "done"
    FAILURE = "failure"


class SliceInfo:
    """单个slice的信息"""
    def __init__(self, start_time: float, duration: float, actual_start: float = None):
        self.start_time = start_time  # 显示的开始时间
        self.duration = duration      # 持续时间
        self.actual_start = actual_start if actual_start is not None else start_time  # 实际开始时间
        self.status = SliceStatus.IDLE
        self.audio_decision: Optional[Any] = None  # SliceAudioDecision or None
        self.decision_ready = threading.Event()
        self.progress_pct: float = 0.0  # 0-100, used during TRANSCODING

    def __repr__(self):
        return (
            f"SliceInfo(start={self.start_time}, duration={self.duration}, "
            f"actual={self.actual_start}, status={self.status.value})"
        )


class SliceManager(QObject):
    """管理所有slice的状态和信息"""

    # 信号：slice状态改变时发出
    slice_status_changed = pyqtSignal(int, str)  # (slice_index, new_status)
    slices_updated = pyqtSignal()  # 当slice列表被更新时发出
    decision_changed = pyqtSignal(int)  # (slice_index) when audio_decision is set
    slice_progress_changed = pyqtSignal(int, float)  # (slice_index, pct 0-100)
    slice_start_changed = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.slices: List[SliceInfo] = []

    def set_slices(self, time_slices: List[Tuple[float, float]], actual_starts: List[float] = None):
        """设置slice列表

        Args:
            time_slices: [(start_time, duration), ...] 的列表
            actual_starts: 实际开始时间列表，如果不提供则使用start_time
        """
        self.slices.clear()

        if actual_starts is None:
            actual_starts = [start for start, _ in time_slices]

        for i, (start, duration) in enumerate(time_slices):
            actual_start = actual_starts[i] if i < len(actual_starts) else start
            slice_info = SliceInfo(start, duration, actual_start)
            self.slices.append(slice_info)

        self.slices_updated.emit()

    def get_slice_count(self) -> int:
        """获取slice数量"""
        return len(self.slices)

    def get_slice(self, index: int) -> Optional[SliceInfo]:
        """获取指定索引的slice"""
        if 0 <= index < len(self.slices):
            return self.slices[index]
        return None

    def set_slice_actual_start(self, index: int, actual_start: float):
        """设置slice的实际开始时间（用于手动调整切分起始点）"""
        if 0 <= index < len(self.slices):
            self.slices[index].actual_start = actual_start
            # Keep existing audio_decision: start-offset tweaks rarely change
            # copy/transcode mode enough to warrant blocking a re-check.
            self.slice_start_changed.emit(index)

    def get_slice_actual_start(self, index: int) -> Optional[float]:
        """获取slice的实际开始时间"""
        if 0 <= index < len(self.slices):
            return self.slices[index].actual_start
        return None

    def set_slice_status(self, index: int, status: SliceStatus):
        """设置slice状态"""
        if 0 <= index < len(self.slices):
            old_status = self.slices[index].status
            self.slices[index].status = status
            if old_status != status:
                self.slice_status_changed.emit(index, status.value)

    def get_slice_status(self, index: int) -> Optional[SliceStatus]:
        """获取指定索引的slice状态"""
        if 0 <= index < len(self.slices):
            return self.slices[index].status
        return None

    def set_audio_decision(self, index: int, decision: Any):
        """Set per-slice audio size decision and mark ready."""
        if 0 <= index < len(self.slices):
            self.slices[index].audio_decision = decision
            self.slices[index].decision_ready.set()
            self.decision_changed.emit(index)

    def get_audio_decision(self, index: int) -> Optional[Any]:
        if 0 <= index < len(self.slices):
            return self.slices[index].audio_decision
        return None

    def set_slice_progress(self, index: int, pct: float):
        if 0 <= index < len(self.slices):
            self.slices[index].progress_pct = max(0.0, min(100.0, pct))
            self.slice_progress_changed.emit(index, self.slices[index].progress_pct)

    def clear_decisions(self):
        """Clear all audio decisions (e.g. before re-check)."""
        for slice_info in self.slices:
            slice_info.audio_decision = None
            slice_info.decision_ready.clear()
            slice_info.progress_pct = 0.0

    def get_all_statuses(self) -> Dict[int, SliceStatus]:
        """获取所有slice的状态"""
        return {i: slice_info.status for i, slice_info in enumerate(self.slices)}

    def get_slices_by_status(self, status: SliceStatus) -> List[int]:
        """获取指定状态的slice索引列表"""
        return [i for i, slice_info in enumerate(self.slices) if slice_info.status == status]

    def reset_slice_to_idle(self, index: int):
        """重置slice为idle状态"""
        if 0 <= index < len(self.slices):
            self.slices[index].progress_pct = 0.0
            self.set_slice_status(index, SliceStatus.IDLE)

    def toggle_slice_selection(self, index: int):
        """切换slice的选择状态（idle <-> selected）"""
        if 0 <= index < len(self.slices):
            current_status = self.slices[index].status
            if current_status == SliceStatus.IDLE:
                self.set_slice_status(index, SliceStatus.SELECTED)
            elif current_status == SliceStatus.SELECTED:
                self.set_slice_status(index, SliceStatus.IDLE)

    def get_selected_slices(self) -> List[int]:
        """获取所有被选中的slice索引"""
        return self.get_slices_by_status(SliceStatus.SELECTED)

    def get_transcribable_slices(self) -> List[int]:
        """获取所有可以转录的slice（非进行中和 done）"""
        busy = {
            SliceStatus.WAITING_TRANSCODE,
            SliceStatus.TRANSCODING,
            SliceStatus.TRANSCODED,
            SliceStatus.TRANSCRIBING,
            SliceStatus.DONE,
        }
        return [i for i, s in enumerate(self.slices) if s.status not in busy]

    def get_legacy_format(self) -> Tuple[List[Tuple[float, float]], List[float]]:
        """获取兼容旧格式的数据，用于与现有代码兼容"""
        time_slices = [(slice_info.start_time, slice_info.duration) for slice_info in self.slices]
        actual_starts = [slice_info.actual_start for slice_info in self.slices]
        return time_slices, actual_starts

    def clear(self):
        """清空所有slice"""
        self.slices.clear()
        self.slices_updated.emit()
