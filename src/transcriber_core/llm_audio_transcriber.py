"""Prepare short audio in parallel; listen to it with Gemini in source order."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory, NamedTemporaryFile

from src.chatbot_core.data_types import ChatThread, MediaAttachment
from src.chatbot_core.providers.gemini_provider import GeminiProvider
from src.util.axis_line import (
    UNKNOWN_SPEAKER, alignment_lines, dedup_consecutive_speaker_tags,
    format_axis_line, iter_with_speaker_inheritance,
)

PROMPT_FILE = Path(__file__).resolve().parents[2] / "prompts/transcription/gemini_roleplay_transcribe.txt"
SUMMARY, FULL, STATELESS = "summary", "full", "stateless"
MAX_SECONDS = 300
# Conservative request envelope for configured proxies, including base64 expansion.
MAX_INLINE_REQUEST_BYTES = 100_000_000
TASK_KEY = "llm-transcription"
_CLOCK = re.compile(
    r"^(?:\[\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d+)?\]"
    r"|\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d+)?(?:\s*-->\s*\d{1,3}:\d{2}(?::\d{2})?(?:[.,]\d+)?)?(?=\s|$))"
    r"\s*"
)
_STAGE = re.compile(r"^(?:（[^（）]+）|\([^()]+\)|\[[^\[\]]+\]|【[^【】]+】)$")
_BLOCK = re.compile(r"<transcript>\s*(.*?)\s*</transcript>", re.I | re.S)
_HANDOFF = re.compile(r"<handoff>\s*(.*?)\s*</handoff>", re.I | re.S)
_BATCH_BLOCK = re.compile(
    r"""<transcript\s+part\s*=\s*(?:"\s*([0-9]+)\s*"|'\s*([0-9]+)\s*'|([0-9]+))\s*>"""
    r"(.*?)</transcript\s*>|<handoff\s*>(.*?)</handoff\s*>", re.I | re.S,
)
_ENVELOPE_TAG = re.compile(r"</?\s*(?:transcript|handoff)\b", re.I)


class TranscriptionStopped(Exception):
    pass


@dataclass(frozen=True)
class AudioSlice:
    index: int
    start: float
    duration: float

    @classmethod
    def from_display(cls, index: int, display_start: float, display_duration: float, actual_start: float):
        # Moving the start handle changes the actual length but not the right edge.
        if not all(map(math.isfinite, (display_start, display_duration, actual_start))):
            return cls(index, actual_start, math.nan)
        duration = Decimal(str(display_start)) + Decimal(str(display_duration)) - Decimal(str(actual_start))
        return cls(index, actual_start, float(duration))

    def stem(self, prefix: str) -> str:
        return f"{prefix}-{self.index + 1:02}-ss{_time_arg(self.start)}-t{_time_arg(self.duration)}"


def _time_arg(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def invalid_slices(slices):
    return [
        item for item in slices if not (
            math.isfinite(item.start) and item.start >= 0
            and math.isfinite(item.duration) and 0 < item.duration < MAX_SECONDS
            and 0 < float(_time_arg(item.duration)) < MAX_SECONDS
        )
    ]


def ordered(slices):
    return sorted(slices, key=lambda item: (item.start, item.index))


def overlaps(slices):
    conflicts = []
    latest = None
    for item in ordered(slices):
        if latest and item.start < latest.start + latest.duration - 1e-6:
            conflicts.append((latest.index, item.index))
        if latest is None or item.start + item.duration > latest.start + latest.duration:
            latest = item
    return conflicts


def _atomic_text(path: Path, text: str):
    with NamedTemporaryFile(
        dir=path.parent, prefix=".write-", delete=False, mode="w", encoding="utf-8", newline="\n"
    ) as handle:
        tmp = Path(handle.name)
        try:
            handle.write(text)
            handle.close()
            tmp.replace(path)
        finally:
            handle.close()
            tmp.unlink(missing_ok=True)


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clean_candidate(line):
    line = line.strip()
    while (clean := _CLOCK.sub("", line)) != line:
        line = clean
    return line


def parse_response(response: str, initial_speaker: str | None = None):
    """Return clean text and bounded handoff state. Reject malformed envelopes."""
    transcript = _BLOCK.search(response)
    handoff = _HANDOFF.search(response)
    if transcript:
        if len(_BLOCK.findall(response)) != 1:
            raise ValueError("Response has multiple transcript blocks")
        body = transcript[1]
    else:
        body = _HANDOFF.sub("", response)
        if re.search(r"</?(?:transcript|handoff)\b", body, re.I):
            raise ValueError("Response has an incomplete transcript or handoff block")
    raw_lines = []
    candidates = body.splitlines()
    for index, raw in enumerate(candidates):
        line = _clean_candidate(raw)
        srt_index = line.isdecimal() and index + 1 < len(candidates) and (
            "-->" in candidates[index + 1] and _CLOCK.match(candidates[index + 1].strip())
        )
        if line and not line.startswith("```") and not srt_index:
            if re.match(r"^(?:#|[-*] |\s*(?:Transcript|Handoff)\s*:|</?\w)", line, re.I) and (
                line.lower() != "<no-speech/>"
            ):
                if not transcript:
                    raise ValueError("Ambiguous unwrapped transcript; inspect the raw response")
                if line.startswith("<"):
                    raise ValueError("Unexpected markup in transcript")
            raw_lines.append(line)
    silent = len(raw_lines) == 1 and raw_lines[0].lower() == "<no-speech/>"
    summary = handoff[1].strip()[:800] if handoff else ""
    if silent:
        return "", {"summary": summary, "ending_speaker": initial_speaker, "tail_lines": [],
                    "speakers": [], "silent": True}

    spoken = [
        row for row in alignment_lines("\n".join(raw_lines))
        if not _STAGE.fullmatch(row.text)
    ]
    if not spoken or any(sum(tag.startswith("c-") for tag in row.tags) > 1 for row in spoken):
        raise ValueError("No usable transcript, or multiple speaker labels on one line")
    rows = list(iter_with_speaker_inheritance(
        (replace(row, start_token="", end_token="") for row in spoken),
        initial_speaker or UNKNOWN_SPEAKER,
    ))
    lines = [format_axis_line(row) for row in dedup_consecutive_speaker_tags(rows)]
    return "\n".join(lines) + "\n", {
        "summary": summary,
        "ending_speaker": rows[-1].active_speaker,
        "tail_lines": [format_axis_line(replace(row, tags=(
            ("c-" + row.active_speaker,) if row.active_speaker else ()
        ))) for row in rows[-10:]],
        "speakers": list(dict.fromkeys(row.active_speaker for row in rows if row.active_speaker)),
        "silent": False,
    }


def parse_batch_response(response: str, part_count: int, initial_speaker: str | None = None):
    """Validate the whole envelope before returning individual transcript checkpoints."""
    if part_count < 1:
        raise ValueError("Expected at least one transcript part")
    bodies = {}
    summary = None
    end = 0
    for block in _BATCH_BLOCK.finditer(response):
        body = block[4] if block[4] is not None else block[5]
        if response[end:block.start()].strip() or _ENVELOPE_TAG.search(body):
            raise ValueError("Malformed batch transcript envelope")
        end = block.end()
        if block[5] is not None:
            if summary is not None:
                raise ValueError("Batch response has multiple handoff blocks")
            summary = body.strip()[:800]
        else:
            number = int(block[1] or block[2] or block[3])
            if not 1 <= number <= part_count or number in bodies:
                raise ValueError(f"Duplicate or out-of-range transcript part: {number}")
            bodies[number] = body
    if response[end:].strip() or len(bodies) != part_count or summary is None:
        raise ValueError("Incomplete or malformed batch transcript envelope")

    parsed = []
    speaker = initial_speaker
    for number in range(1, part_count + 1):
        body = bodies[number]
        if "<no-speech/>" in body.lower() and body.strip().lower() != "<no-speech/>":
            raise ValueError(f"Transcript part {number} mixes silence and transcript text")
        text, state = parse_response(f"<transcript>{body}</transcript>", speaker)
        speaker = state["ending_speaker"]
        parsed.append((text, state))
    parsed[-1][1]["summary"] = summary
    return parsed


def prepare_mp3(source: Path, item: AudioSlice, target: Path, stopped):
    command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
        "-ss", _time_arg(item.start), "-i", str(source), "-t", _time_arg(item.duration),
        "-map", "0:a:0", "-vn", "-c:a", "libmp3lame", "-b:a", "160k", str(target),
    ]
    with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
        try:
            while True:
                if stopped():
                    raise TranscriptionStopped
                try:
                    _, err = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
        if process.returncode:
            raise ValueError(f"FFmpeg failed: {err.decode(errors='replace').strip()[-500:]}")
    check_clip(target)
    return target


def check_clip(path: Path):
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        check=True, capture_output=True, timeout=15,
    )
    duration = float(probe.stdout)
    if not 0 < duration < MAX_SECONDS:
        raise ValueError(f"Encoded clip is {duration:.3f}s; it must be below 300s")


class LLMAudioTranscriber:
    def __init__(
        self, config, source, result_dir, slices, prompt, notes="", thinking="auto",
        mode=SUMMARY, *, batch_size: int = 1, provider=None, prepare=prepare_mp3,
    ):
        self.config = config
        self.source = Path(source).resolve()
        self.result_dir = Path(result_dir).resolve()
        self.align_dir = self.result_dir / "aligning"
        self.raw_dir = self.result_dir / "llm_raw"
        self.slices = ordered(slices)
        self.prompt = prompt
        self.notes = notes
        self.thinking = thinking
        self.mode = mode
        self.batch_size = max(1, int(batch_size))
        self.provider = provider if provider is not None else GeminiProvider(config)
        self.prepare = prepare
        media = self.source.stat()
        key = json.dumps([
            str(self.source), media.st_size, media.st_mtime_ns, config.model_key,
            config.provider, config.api_name, config.endpoint, thinking, mode, prompt, notes,
            [(item.index, item.start, item.duration) for item in self.slices],
        ], ensure_ascii=False)
        self.prefix = "gem-" + _digest(key)[:12]
        self.manifest = self.align_dir / f"{self.prefix}.run.json"

    def _paths(self, item):
        stem = item.stem(self.prefix)
        return (
            self.align_dir / f"{stem}.mp3", self.align_dir / f"{stem}.txt",
            self.raw_dir / f"{stem}.raw.md", self.raw_dir / f"{stem}.ctx.json",
        )

    def _existing(self, item):
        clip, text, _, ctx = self._paths(item)
        try:
            state = json.loads(ctx.read_text(encoding="utf-8"))
            transcript = text.read_text(encoding="utf-8")
            if state["transcript_hash"] == _digest(transcript) and (
                state["silent"] or (clip.is_file() and clip.stat().st_size > 0)
            ):
                return state, transcript
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None

    def _context(self, position, known, *, resume_single=False, legacy_order=False):
        # History from a skipped or failed predecessor is not silently carried across a gap.
        prior = []
        cursor = position - 1
        while cursor >= 0 and self.slices[cursor].index in known:
            item = self.slices[cursor]
            following = self.slices[cursor + 1]
            # VAD may cut in silence; a missing slice is handled by the known map.
            if item.start >= following.start:
                break
            prior.append(known[item.index])
            cursor -= 1
        prior.reverse()
        if not prior or (self.mode == STATELESS and not resume_single):
            return "", None
        previous = prior[-1][0]
        current_speaker = previous["ending_speaker"]
        roster = list(dict.fromkeys(name for state, _ in prior for name in state["speakers"]))[-48:]
        import_text = "\n".join(text.rstrip() for _, text in prior if text) if self.mode == FULL else "\n".join(
            next((state["tail_lines"] for state, _ in reversed(prior) if state["tail_lines"]), [])
        )
        history = f"历史台词（仅参考）：\n{import_text}"
        metadata = (
            f"已知说话人：{', '.join(roster)}\n"
            f"末句身份：{current_speaker or '不明'}\n"
            f"上一段摘要：{previous['summary']}"
        )
        return (f"{metadata}\n{history}" if legacy_order else f"{history}\n{metadata}"), current_speaker

    def _user_prompt(self, context, count):
        user = f"本场备注：\n{self.notes or '无'}\n\n{context or '没有上一段上下文。'}\n\n请听写本次音频。"
        if count > 1:
            tags = "\n".join(f'<transcript part="{part}">...</transcript>' for part in range(1, count + 1))
            user += (
                f"\n\n本次有 {count} 段按顺序编号的音频。以下多段格式替代上面的单段输出格式；"
                "其他听写规则不变。不要合并音频或把台词移到其他段。"
                "按编号各输出一个 transcript 区块；无可听写的人声时该区块只写 <no-speech/>。"
                f"\n{tags}\n<handoff>只记录最后一段结尾的语境与角色线索。</handoff>"
            )
        return user

    @staticmethod
    def _part_label(number):
        return f"音频 part {number}："

    def _inline_request_size(self, context, count, audio_bytes):
        labels = [self._part_label(number) for number in range(1, count + 1)] if count > 1 else []
        text_size = len(json.dumps([self.prompt, self._user_prompt(context, count), *labels], ensure_ascii=True))
        # Allow for the JSON structure, MIME fields, and generation options.
        return audio_bytes + text_size + 4096 + (count - 1) * 128

    def _listen(self, batch, context, speaker, valid, known, stopped, on_token, *, keep_audio):
        count = len(batch)
        items = [self.slices[pos] for pos, _ in batch]
        first = items[0]
        # Keep the fixed prompt, notes, and append-only history at the front for implicit caching.
        thread = ChatThread()
        thread.add_system(self.prompt)
        thread.add_user(self._user_prompt(context, count), attachments=[
            MediaAttachment(str(clip), "audio/mpeg", self._part_label(number) if count > 1 else None)
            for number, (_, clip) in enumerate(batch, 1)
        ])
        for item in items[1:]:
            on_token(item.index, f"Batched with slice #{first.index + 1}; see its tab for the live response.\n")
        thought, pieces = [], []
        response = None
        stream = self.provider.chat_stream(thread, request_options={
            "task_key": TASK_KEY, "thinking_level": self.thinking,
            "include_thoughts": bool((self.config.raw_model_config or {}).get("thinking-level-scheme")),
            "timeout_ms": min(600_000, 180_000 * count), "on_thought": thought.append,
        })
        try:
            while True:
                if stopped():
                    raise TranscriptionStopped
                try:
                    part = next(stream)
                except StopIteration as done:
                    response = done.value
                    break
                pieces.append(part)
                on_token(first.index, part)
        finally:
            try:
                stream.close()
            finally:
                answer = response.content if response else "".join(pieces)
                thinking = response.thought_text if response else "".join(thought)
                metadata = {
                    "model": self.config.api_name, "provider": self.config.provider,
                    "finish_reason": response.finish_reason if response else None,
                    "usage": response.usage if response else {},
                }
                if count > 1:
                    metadata["batch_slice_indices"] = [item.index for item in items]
                raw = (f"{answer}\n\n---\n{json.dumps(metadata, ensure_ascii=False)}"
                       + (f"\n\n## 思考摘要\n{thinking}" if thinking else "") + "\n")
                for item in items:
                    _atomic_text(self._paths(item)[2], raw)
        if stopped():
            raise TranscriptionStopped
        if not response or str(response.finish_reason).rsplit(".", 1)[-1].upper() != "STOP":
            raise ValueError(f"Gemini did not finish normally ({metadata['finish_reason']}); raw response retained")

        parsed = [parse_response(answer, speaker)] if count == 1 else parse_batch_response(answer, count, speaker)
        for (pos, clip), item, (text, state) in zip(batch, items, parsed):
            if stopped():
                raise TranscriptionStopped
            slice_context, _ = self._context(pos, valid)
            self._persist(item, clip, text, state, slice_context, keep_audio=keep_audio)
            valid[item.index] = known[item.index] = (state, text)

    def _persist(self, item, clip, text, state, context, *, keep_audio):
        audio_dst, text_dst, _, ctx_dst = self._paths(item)
        state["transcript_hash"] = _digest(text)
        state["context_hash"] = _digest(context)
        old = self._existing(item)
        if not old or old[1] != text:
            for suffix in (".srt", ".lrc"):
                audio_dst.with_suffix(suffix).unlink(missing_ok=True)
        if keep_audio:
            shutil.copyfile(clip, self.result_dir / "audio-clips" / clip.name)
        if state["silent"]:
            audio_dst.unlink(missing_ok=True)
        else:
            clip.replace(audio_dst)
        _atomic_text(text_dst, text)
        _atomic_text(ctx_dst, json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    def _write_summary(self, known):
        rows = []
        for item in self.slices:
            entry = known.get(item.index)
            if entry:
                rows.extend(alignment_lines(entry[1]))
        _atomic_text(self.result_dir / "分段听写汇总.txt", "".join(
            format_axis_line(row) + "\n" for row in dedup_consecutive_speaker_tags(rows)
        ))

    def _valid_checkpoints(self, known):
        if self.mode == STATELESS:
            return known
        valid = {}
        for pos, item in enumerate(self.slices):
            entry = known.get(item.index)
            if self._can_reuse(pos, valid, entry):
                valid[item.index] = entry
        return valid

    def _can_reuse(self, pos, valid, entry):
        if entry is None:
            return False
        if self.mode == STATELESS:
            return True
        context, _ = self._context(pos, valid)
        context_hash = entry[0]["context_hash"]
        if context_hash == _digest(context):
            return True
        # Checkpoints written before the cache-friendly order still describe the same context.
        legacy_context, _ = self._context(pos, valid, legacy_order=True)
        return context_hash == _digest(legacy_context)

    def _write_manifest(self, expected, known):
        state = {"expected": sorted(expected), "spoken": [], "pending": []}
        valid = self._valid_checkpoints(known)
        for item in self.slices:
            if item.index not in expected:
                continue
            entry = valid.get(item.index)
            if not entry:
                state["pending"].append(str(item.index + 1))
            elif not entry[0]["silent"]:
                state["spoken"].append(item.stem(self.prefix))
        _atomic_text(self.manifest, json.dumps(state, ensure_ascii=False, indent=2) + "\n")
        return valid

    def run(
        self, indices, *, stopped=lambda: False, status=lambda *_: None, on_token=lambda *_: None,
        dry_run=False, keep_audio=False, force=False,
    ):
        wanted = set(indices)
        positions = [pos for pos, item in enumerate(self.slices) if item.index in wanted]
        if not wanted or len(positions) != len(wanted):
            raise ValueError("No valid slices selected")
        invalid = invalid_slices(self.slices[pos] for pos in positions)
        if invalid:
            raise ValueError(f"Slices must be below 300s: {[item.index + 1 for item in invalid]}")
        if stopped():
            raise TranscriptionStopped
        self.align_dir.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        clips_dir = self.result_dir / "audio-clips"
        if dry_run or keep_audio:
            clips_dir.mkdir(exist_ok=True)
        known = {
            item.index: entry for item in self.slices if (entry := self._existing(item))
        }
        expected = wanted
        if not dry_run:
            if self.manifest.exists():
                expected = wanted | set(json.loads(self.manifest.read_text(encoding="utf-8"))["expected"])
            # The aligner must not assemble a set while any of its inputs are in flight.
            _atomic_text(self.manifest, json.dumps({
                "expected": sorted(expected), "spoken": [], "pending": ["running"],
            }) + "\n")
        cancelled = False

        def should_stop():
            return cancelled or stopped()

        with (
            TemporaryDirectory(prefix="gem-", dir=self.result_dir) as tmp,
            ThreadPoolExecutor(max_workers=2) as prepare_pool,
        ):
            queued = {}

            def enqueue(pos):
                if pos not in queued:
                    item = self.slices[pos]
                    target = Path(tmp) / (item.stem(self.prefix) + ".mp3")
                    status(item.index, "transcoding")
                    queued[pos] = prepare_pool.submit(self.prepare, self.source, item, target, should_stop)

            active = []
            valid = {}
            checked_through = -1
            step = 0
            try:
                while step < len(positions):
                    pos = positions[step]
                    item = self.slices[pos]
                    active = [item.index]
                    if should_stop():
                        raise TranscriptionStopped
                    # Check unselected predecessors too, without carrying context across missing slices.
                    for previous in range(checked_through + 1, pos):
                        idx = self.slices[previous].index
                        entry = known.get(idx)
                        if self._can_reuse(previous, valid, entry):
                            valid[idx] = entry
                    old = known.get(item.index)
                    if not (dry_run or force) and self._can_reuse(pos, valid, old):
                        valid[item.index] = old
                        status(item.index, "done")
                        step += 1
                        checked_through = pos
                        continue

                    count_limit = 1 if dry_run else self.batch_size
                    enqueue(pos)
                    for upcoming in positions[step + 1:step + count_limit + max(2, self.batch_size)]:
                        if dry_run or force or self.slices[upcoming].index not in known:
                            enqueue(upcoming)

                    if dry_run:
                        clip = queued.pop(pos).result()
                        if should_stop():
                            raise TranscriptionStopped
                        clip.replace(clips_dir / clip.name)
                        status(item.index, "done")
                        step += 1
                        checked_through = pos
                        continue

                    context, speaker = self._context(pos, valid, resume_single=len(positions) == 1)
                    batch = []
                    audio_bytes = 0
                    for candidate in positions[step:step + count_limit]:
                        next_item = self.slices[candidate]
                        if batch:
                            previous = batch[-1][0]
                            if candidate != previous + 1 or self.slices[previous].start >= next_item.start:
                                break
                            if not force and self._can_reuse(candidate, valid, known.get(next_item.index)):
                                break
                            active.append(next_item.index)
                        enqueue(candidate)
                        clip = queued[candidate].result()
                        if should_stop():
                            raise TranscriptionStopped
                        next_bytes = audio_bytes + 4 * ((clip.stat().st_size + 2) // 3)
                        if self._inline_request_size(context, len(batch) + 1, next_bytes) > MAX_INLINE_REQUEST_BYTES:
                            if not batch:
                                raise ValueError("Gemini inline request is too large; use Summary + Tail or shorter slices")
                            active.pop()
                            break
                        audio_bytes = next_bytes
                        batch.append((candidate, clip))
                        del queued[candidate]

                    for idx in active:
                        status(idx, "transcribing")
                    self._listen(
                        batch, context, speaker, valid, known, should_stop, on_token, keep_audio=keep_audio
                    )
                    for idx in active:
                        status(idx, "done")
                    step += len(batch)
                    checked_through = batch[-1][0]
            except Exception:
                if not should_stop():
                    for idx in active:
                        status(idx, "failure")
                raise
            finally:
                cancelled = True
                if not dry_run:
                    # Check disk, not stale in-memory checkpoints after a failed write.
                    known = {item.index: entry for item in self.slices if (entry := self._existing(item))}
                    self._write_summary(self._write_manifest(expected, known))
        return str(self.result_dir)
