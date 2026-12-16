"""Shared syntax for sentence axes and untimed, speaker-tagged transcripts."""

from dataclasses import dataclass, replace
import re
from typing import Iterable, Iterator

NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?\Z")
TOKEN = re.compile(r"\{([^{}\r\n]+)\}\s*")
TAG = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:-[^{}\r\n]+)?\Z")
OVERLAP_NOTE = re.compile(r"\s+//\s*\[叠音[:：].*$")
UNKNOWN_SPEAKER = "不明"


def original_axis_path(directory):
    """Prefer the aligned original, falling back to the legacy rough axis."""
    from pathlib import Path

    directory = Path(directory)
    aligned = directory / "句轴原文_aligned.txt"
    return aligned if aligned.is_file() else directory / "句轴原文.txt"


@dataclass(frozen=True)
class AxisLine:
    text: str
    start_token: str = ""
    end_token: str = ""
    tags: tuple[str, ...] = ()
    active_speaker: str | None = None

    @property
    def start(self) -> float | None:
        return _seconds(self.start_token)

    @property
    def end(self) -> float | None:
        return _seconds(self.end_token)

    @property
    def speaker(self) -> str | None:
        return next((tag[2:] for tag in self.tags if tag.startswith("c-")), None)


def _seconds(token: str) -> float | None:
    import math

    body = token.removeprefix("{").removesuffix("}")
    if token.endswith("}") and NUMBER.fullmatch(body):
        value = float(body)
        if math.isfinite(value):
            return value
    return None


def parse_axis_line(raw: str, *, tolerant: bool = False) -> AxisLine:
    rest = raw.strip()
    times = []
    for _ in range(2):
        match = TOKEN.match(rest)
        if match and NUMBER.fullmatch(match[1]):
            times.append("{" + match[1] + "}")
            rest = rest[match.end():]
        elif tolerant and rest.startswith("{") and (
            not match or match[1][0].isdigit()
        ):
            if match:
                times.append("{" + match[1] + "}")
                rest = rest[match.end():]
            else:
                parts = rest.split(maxsplit=1)
                times.append(parts[0])
                rest = parts[1] if len(parts) == 2 else ""
        else:
            break
    tags = []
    while (match := TOKEN.match(rest)) and TAG.fullmatch(match[1]):
        tags.append(match[1])
        rest = rest[match.end():]
    return AxisLine(rest, *(times + [""] * (2 - len(times))), tuple(tags))


def format_axis_line(line: AxisLine) -> str:
    return " ".join(
        part for part in (line.start_token, line.end_token, *(
            "{" + tag + "}" for tag in line.tags
        ), line.text) if part
    )


def with_speaker(line: AxisLine, speaker: str | None) -> AxisLine:
    tags = tuple(tag for tag in line.tags if not tag.startswith("c-"))
    return replace(line, tags=(("c-" + speaker,) if speaker else ()) + tags)


def iter_with_speaker_inheritance(
    lines: Iterable[AxisLine], initial: str | None = None
) -> Iterator[AxisLine]:
    active = initial
    for line in lines:
        if line.speaker is not None:
            active = line.speaker
        yield replace(line, active_speaker=active)


def dedup_consecutive_speaker_tags(lines: Iterable[AxisLine]) -> Iterator[AxisLine]:
    previous = None
    for line in lines:
        speaker = line.active_speaker if line.active_speaker is not None else line.speaker
        # A gap in attribution must not incorrectly extend the previous speaker.
        if speaker is None and previous is not None:
            speaker = UNKNOWN_SPEAKER
        yield with_speaker(line, speaker if speaker != previous else None)
        previous = speaker


def alignment_lines(text: str) -> list[AxisLine]:
    """Exactly the rows submitted to alignment, with metadata retained locally."""
    parsed = (parse_axis_line(raw) for raw in text.lstrip("\ufeff").splitlines())
    return [
        replace(line, text=body)
        for line in iter_with_speaker_inheritance(parsed)
        if (body := OVERLAP_NOTE.sub("", line.text).strip())
        and any(ch.isalnum() for ch in body)
    ]
