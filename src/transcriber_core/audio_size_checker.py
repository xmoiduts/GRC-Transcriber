"""Per-slice audio size check: estimate first, walk packets when needed."""

from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

# Defaults when config is missing
DEFAULT_SOFT_LIMIT_MB = 15
DEFAULT_HARD_LIMIT_MB = 25
DEFAULT_MIN_TRANSCODE_BITRATE = 128000


@dataclass
class SliceAudioDecision:
    mode: str  # "copy" | "transcode"
    output_format: Optional[str]  # e.g. "m4a", "webm", "mp3"; None keeps original
    target_bitrate: int
    estimated_size: int
    real_size: Optional[int] = None
    bitrate_reliable: bool = True
    error: Optional[str] = None
    # True when even after re-encode at min bitrate the slice would exceed hard limit
    exceeds_hard_after_transcode: bool = False


@dataclass
class ProbeInfo:
    duration: float
    audio_bitrate: int
    codec_name: str
    file_ext: str
    bitrate_reliable: bool
    can_copy_codec: bool
    # "stream" | "stream_tag" | "packets" | "container"
    bitrate_source: str = "stream"


_probe_cache: Dict[Tuple[str, int, int], ProbeInfo] = {}
_probe_cache_lock = threading.Lock()


def load_limits_from_config(task_config: Optional[Dict[str, Any]] = None) -> Tuple[int, int, int]:
    """Return (soft_bytes, hard_bytes, min_transcode_bitrate_bps)."""
    cfg = task_config or {}
    soft_mb = cfg.get("segment_size_soft_limit_mb", DEFAULT_SOFT_LIMIT_MB)
    hard_mb = cfg.get("segment_size_hard_limit_mb", DEFAULT_HARD_LIMIT_MB)
    min_kbps = cfg.get("min_transcode_bitrate_kbps", DEFAULT_MIN_TRANSCODE_BITRATE // 1000)
    return (
        int(soft_mb) * 1024 * 1024,
        int(hard_mb) * 1024 * 1024,
        int(min_kbps) * 1000,
    )


def probe_info_from_file(file_path: str) -> ProbeInfo:
    """Probe once per file version; shared by Time Slicer and Transcription New."""
    path = Path(file_path).resolve()
    stat = path.stat()
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    with _probe_cache_lock:
        cached = _probe_cache.get(key)
        if cached is None:
            cached = _probe_uncached(path)
            _probe_cache[key] = cached
        return cached


def invalidate_probe_cache(file_path: str) -> None:
    path = str(Path(file_path).resolve())
    with _probe_cache_lock:
        for key in [k for k in _probe_cache if k[0] == path]:
            del _probe_cache[key]


def _stream_tag_bitrate(audio_stream: Dict[str, Any]) -> int:
    # mkvmerge writes per-track statistics tags such as BPS / BPS-eng
    for name, value in (audio_stream.get("tags") or {}).items():
        if name.upper().split("-")[0] == "BPS" and str(value).strip().isdigit():
            return int(value)
    return 0


def _probe_uncached(path: Path) -> ProbeInfo:
    import ffmpeg

    probe = ffmpeg.probe(str(path))

    try:
        duration = float(probe["format"]["duration"])
    except (KeyError, ValueError, TypeError):
        duration = None
        for stream in probe.get("streams", []):
            if "duration" in stream:
                duration = float(stream["duration"])
                break
        if duration is None:
            raise ValueError("Could not determine file duration")

    audio_stream = next(
        (s for s in probe.get("streams", []) if s.get("codec_type") == "audio"),
        None,
    )
    if audio_stream is None:
        raise ValueError("No audio stream found in the file")

    codec_name = (audio_stream.get("codec_name") or "").lower()
    file_ext = path.suffix.lower()

    bitrate_source = "stream"
    audio_bitrate = int(audio_stream.get("bit_rate") or 0)
    if audio_bitrate == 0:
        bitrate_source = "stream_tag"
        audio_bitrate = _stream_tag_bitrate(audio_stream)
    if audio_bitrate == 0 and duration > 0:
        bitrate_source = "packets"
        try:
            audio_bitrate = int(_measure_packet_bytes(str(path)) * 8 / duration)
        except Exception:
            audio_bitrate = 0
    if audio_bitrate == 0:
        # Container bitrate includes video: an upper bound, not the audio rate
        bitrate_source = "container"
        try:
            audio_bitrate = int(probe["format"]["bit_rate"])
        except (KeyError, ValueError, TypeError):
            pass
    if audio_bitrate == 0:
        raise ValueError("Could not determine audio bit rate")
    bitrate_reliable = bitrate_source != "container"

    can_copy_codec = (
        (file_ext == ".mp3" and codec_name == "mp3")
        or (file_ext in [".m4a", ".mp4", ".mkv"] and codec_name == "aac")
        or (file_ext == ".webm" and codec_name == "opus")
    )

    return ProbeInfo(
        duration=duration,
        audio_bitrate=audio_bitrate,
        codec_name=codec_name,
        file_ext=file_ext,
        bitrate_reliable=bitrate_reliable,
        can_copy_codec=can_copy_codec,
        bitrate_source=bitrate_source,
    )


def _copy_output_format(codec_name: str, file_ext: str) -> Optional[str]:
    if codec_name == "aac":
        return "m4a"
    if codec_name == "opus":
        return "webm"
    if codec_name == "mp3":
        return "mp3"
    # Keep original container when already a known copyable pair
    if file_ext in [".mp3", ".m4a", ".webm"]:
        return file_ext.lstrip(".")
    return None


def _measure_packet_bytes(
    input_file: str, start: Optional[float] = None, duration: Optional[float] = None
) -> int:
    """Sum demux packet sizes for audio stream in [start, start+duration), or the whole file."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "a:0",
        "-show_entries",
        "packet=size",
        "-of",
        "csv=p=0",
    ]
    if start is not None and duration is not None:
        # ffprobe -read_intervals START%+DURATION
        cmd += ["-read_intervals", f"{start}%+{duration}"]
    cmd.append(str(input_file))
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"ffprobe packet walk failed: {result.stderr.strip() or result.stdout.strip()}"
        )

    total = 0
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        # csv may be "size" or "size," depending on version
        part = line.split(",")[0].strip()
        if part.isdigit():
            total += int(part)
    return total


def check_slice(
    input_file: str,
    actual_start: float,
    duration: float,
    probe_info: ProbeInfo,
    perturbation: bool = False,
    soft_limit_bytes: int = DEFAULT_SOFT_LIMIT_MB * 1024 * 1024,
    hard_limit_bytes: int = DEFAULT_HARD_LIMIT_MB * 1024 * 1024,
    min_transcode_bitrate: int = DEFAULT_MIN_TRANSCODE_BITRATE,
) -> SliceAudioDecision:
    """Decide copy vs transcode for one slice."""
    estimated_size = int(duration * probe_info.audio_bitrate / 8)
    target_bitrate = max(min_transcode_bitrate, probe_info.audio_bitrate)
    estimated_after_transcode = int(duration * target_bitrate / 8)
    exceeds_hard_after = estimated_after_transcode > hard_limit_bytes

    if perturbation:
        return SliceAudioDecision(
            mode="transcode",
            output_format="m4a",
            target_bitrate=target_bitrate,
            estimated_size=estimated_size,
            real_size=None,
            bitrate_reliable=probe_info.bitrate_reliable,
            exceeds_hard_after_transcode=exceeds_hard_after,
        )

    need_walk = (estimated_size > soft_limit_bytes) or (not probe_info.bitrate_reliable)

    if not need_walk and probe_info.can_copy_codec:
        return SliceAudioDecision(
            mode="copy",
            output_format=_copy_output_format(probe_info.codec_name, probe_info.file_ext),
            target_bitrate=probe_info.audio_bitrate,
            estimated_size=estimated_size,
            real_size=None,
            bitrate_reliable=probe_info.bitrate_reliable,
            exceeds_hard_after_transcode=False,
        )

    if not need_walk and not probe_info.can_copy_codec:
        return SliceAudioDecision(
            mode="transcode",
            output_format="m4a",
            target_bitrate=target_bitrate,
            estimated_size=estimated_size,
            real_size=None,
            bitrate_reliable=probe_info.bitrate_reliable,
            exceeds_hard_after_transcode=exceeds_hard_after,
        )

    # Packet walk path
    try:
        real_size = _measure_packet_bytes(input_file, actual_start, duration)
    except Exception as e:
        # Fallback: copy with best-effort format mapping; let API fail if needed
        return SliceAudioDecision(
            mode="copy",
            output_format=_copy_output_format(probe_info.codec_name, probe_info.file_ext),
            target_bitrate=probe_info.audio_bitrate,
            estimated_size=estimated_size,
            real_size=None,
            bitrate_reliable=probe_info.bitrate_reliable,
            error=str(e),
            exceeds_hard_after_transcode=exceeds_hard_after,
        )

    if real_size > hard_limit_bytes or not probe_info.can_copy_codec:
        return SliceAudioDecision(
            mode="transcode",
            output_format="m4a",
            target_bitrate=target_bitrate,
            estimated_size=estimated_size,
            real_size=real_size,
            bitrate_reliable=probe_info.bitrate_reliable,
            exceeds_hard_after_transcode=exceeds_hard_after,
        )

    return SliceAudioDecision(
        mode="copy",
        output_format=_copy_output_format(probe_info.codec_name, probe_info.file_ext),
        target_bitrate=probe_info.audio_bitrate,
        estimated_size=estimated_size,
        real_size=real_size,
        bitrate_reliable=probe_info.bitrate_reliable,
        exceeds_hard_after_transcode=False,
    )
