#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Convert paired .ja.lrc / .zh.lrc files into bilingual SRT (Chinese above Japanese)."""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

TIMESTAMP_RE = re.compile(
    r"\[(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[.:](\d{2,3})\]"
)
OFFSET_RE = re.compile(r"^\[offset:([+-]?\d+)\]\s*$", re.IGNORECASE)
DEFAULT_LAST_DURATION = 4.0
MATCH_TOLERANCE = 0.12
MIN_DURATION = 0.4


@dataclass(frozen=True)
class LrcEvent:
    start: float
    text: str


def sec_to_srt(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    ms_total = int(round(seconds * 1000.0))
    h, rem = divmod(ms_total, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _frac_to_seconds(frac: str) -> float:
    if len(frac) == 2:
        return int(frac) / 100.0
    return int(frac) / 1000.0


def timestamp_to_seconds(match: re.Match[str]) -> float:
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    return hours * 3600 + minutes * 60 + seconds + _frac_to_seconds(match.group(4))


def parse_lrc(text: str) -> list[LrcEvent]:
    offset = 0.0
    events: list[LrcEvent] = []
    for raw in text.splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("{"):
            continue
        offset_match = OFFSET_RE.match(line)
        if offset_match:
            offset = int(offset_match.group(1)) / 1000.0
            continue
        times: list[float] = []
        pos = 0
        while True:
            match = TIMESTAMP_RE.match(line, pos)
            if not match:
                break
            times.append(timestamp_to_seconds(match) + offset)
            pos = match.end()
        if not times:
            continue
        payload = line[pos:].strip()
        for start in times:
            events.append(LrcEvent(start=start, text=payload))
    events.sort(key=lambda event: (event.start, event.text == ""))
    return events


def _end_time(events: list[LrcEvent], index: int, last_duration: float) -> float:
    start = events[index].start
    for later in events[index + 1 :]:
        if later.start > start:
            return later.start
    return start + last_duration


def _nearest_zh(ja_start: float, zh_events: list[LrcEvent]) -> str:
    best_text = ""
    best_dist = MATCH_TOLERANCE + 1.0
    for event in zh_events:
        if not event.text:
            continue
        dist = abs(event.start - ja_start)
        if dist <= MATCH_TOLERANCE and dist < best_dist:
            best_dist = dist
            best_text = event.text
    return best_text


def build_cues(
    ja_events: list[LrcEvent],
    zh_events: list[LrcEvent],
    last_duration: float = DEFAULT_LAST_DURATION,
) -> list[tuple[float, float, str, str]]:
    cues: list[tuple[float, float, str, str]] = []
    for index, event in enumerate(ja_events):
        if not event.text:
            continue
        end = max(event.start + MIN_DURATION, _end_time(ja_events, index, last_duration))
        zh = _nearest_zh(event.start, zh_events)
        cues.append((event.start, end, zh, event.text))
    return cues


def cues_to_srt(cues: list[tuple[float, float, str, str]]) -> str:
    blocks: list[str] = []
    for index, (start, end, zh, ja) in enumerate(cues, 1):
        body = f"{zh}\n{ja}" if zh else ja
        blocks.append(
            f"{index}\n{sec_to_srt(start)} --> {sec_to_srt(end)}\n{body}\n"
        )
    return "\n".join(blocks) + ("\n" if blocks else "")


def convert_pair(
    ja_path: Path,
    zh_path: Path,
    out_path: Path,
    last_duration: float = DEFAULT_LAST_DURATION,
) -> dict:
    ja_events = parse_lrc(ja_path.read_text(encoding="utf-8"))
    zh_events = parse_lrc(zh_path.read_text(encoding="utf-8"))
    cues = build_cues(ja_events, zh_events, last_duration=last_duration)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(cues_to_srt(cues), encoding="utf-8")
    missing_zh = sum(1 for _start, _end, zh, _ja in cues if not zh)
    return {
        "output": str(out_path),
        "cues": len(cues),
        "ja_events": len(ja_events),
        "zh_events": len(zh_events),
        "missing_zh": missing_zh,
    }


def discover_pairs(input_path: Path) -> list[tuple[Path, Path]]:
    if input_path.is_file():
        name = input_path.name
        if name.endswith(".ja.lrc"):
            zh_path = input_path.with_name(name[: -len(".ja.lrc")] + ".zh.lrc")
            return [(input_path, zh_path)]
        if name.endswith(".zh.lrc"):
            ja_path = input_path.with_name(name[: -len(".zh.lrc")] + ".ja.lrc")
            return [(ja_path, input_path)]
        raise ValueError(f"expected a .ja.lrc or .zh.lrc file, got {input_path.name}")

    pairs: list[tuple[Path, Path]] = []
    for ja_path in sorted(input_path.glob("*.ja.lrc")):
        zh_path = ja_path.with_name(ja_path.name[: -len(".ja.lrc")] + ".zh.lrc")
        pairs.append((ja_path, zh_path))
    return pairs


def output_path_for(ja_path: Path, out_dir: Path | None) -> Path:
    stem = ja_path.name[: -len(".ja.lrc")]
    directory = out_dir if out_dir is not None else ja_path.parent
    return directory / f"{stem}.srt"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert paired Japanese/Chinese LRC lyrics into bilingual SRT."
    )
    parser.add_argument(
        "input",
        nargs="?",
        default=".",
        help="lyrics directory, or a single .ja.lrc / .zh.lrc file",
    )
    parser.add_argument(
        "-o",
        "--out-dir",
        default=None,
        help="output directory (default: same folder as each .ja.lrc)",
    )
    parser.add_argument(
        "--last-duration",
        type=float,
        default=DEFAULT_LAST_DURATION,
        help="seconds to hold the last cue when LRC has no end stamp",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    input_path = Path(args.input)
    if not input_path.exists():
        print(f"input not found: {input_path}", file=sys.stderr)
        return 1
    out_dir = Path(args.out_dir) if args.out_dir else None
    pairs = discover_pairs(input_path)
    if not pairs:
        print(f"no *.ja.lrc files in {input_path}", file=sys.stderr)
        return 1

    failed = 0
    for ja_path, zh_path in pairs:
        if not ja_path.is_file():
            print(f"skip, missing Japanese LRC: {ja_path}", file=sys.stderr)
            failed += 1
            continue
        if not zh_path.is_file():
            print(f"skip, missing Chinese LRC: {zh_path}", file=sys.stderr)
            failed += 1
            continue
        result = convert_pair(
            ja_path,
            zh_path,
            output_path_for(ja_path, out_dir),
            last_duration=args.last_duration,
        )
        print(
            f"{Path(result['output']).name}: {result['cues']} cues "
            f"(zh missing {result['missing_zh']})"
        )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
