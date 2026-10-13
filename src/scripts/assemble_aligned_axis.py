#!/usr/bin/env python3
"""
assemble_aligned_axis.py - Rebuild a sentence-axis file from per-chunk aligned SRTs.

Scans an aligning directory for ``*-ssN-tM.srt``, sorts by ``ss`` (ffmpeg cut
offset embedded in the filename), shifts each cue by that offset, and writes
``句轴原文_aligned.txt`` in the same ``{start} {end} text`` scheme as the
source sentence axis.

Missing / failed chunks simply have no ``.srt`` on disk and are skipped.

Usage::

    python src/scripts/assemble_aligned_axis.py --indir aligning
    python src/scripts/assemble_aligned_axis.py --indir aligning -o 句轴原文_aligned.txt
    python src/scripts/assemble_aligned_axis.py --indir aligning --dry-run
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

SRT_NAME_RE = re.compile(
    r"^(?P<stem>.+)-ss(?P<ss>\d+)-t(?P<t>\d+)\.srt$",
    re.IGNORECASE,
)
TIME_RE = re.compile(
    r"(?P<h>\d+):(?P<m>\d+):(?P<s>\d+)[,.](?P<ms>\d+)"
    r"\s*-->\s*"
    r"(?P<h2>\d+):(?P<m2>\d+):(?P<s2>\d+)[,.](?P<ms2>\d+)"
)


@dataclass(frozen=True)
class SrtChunk:
    path: Path
    ss: int
    t: int
    stem: str


@dataclass(frozen=True)
class AxisCue:
    start: float
    end: float
    text: str
    source_ss: int
    source_name: str


def discover_srt_chunks(indir: Path) -> List[SrtChunk]:
    chunks: List[SrtChunk] = []
    for path in sorted(indir.iterdir()):
        if not path.is_file() or path.suffix.lower() != ".srt":
            continue
        m = SRT_NAME_RE.match(path.name)
        if not m:
            continue
        chunks.append(
            SrtChunk(
                path=path,
                ss=int(m.group("ss")),
                t=int(m.group("t")),
                stem=m.group("stem"),
            )
        )
    chunks.sort(key=lambda c: (c.ss, c.path.name))
    return chunks


def warn_missing_srt_siblings(indir: Path, chunks: Sequence[SrtChunk]) -> None:
    """Warn when a slice has .mp3/.txt but no matching .srt."""
    have_srt = {c.path.stem for c in chunks}
    stems_with_media: set[str] = set()
    for path in indir.iterdir():
        if not path.is_file():
            continue
        if path.suffix.lower() not in {".mp3", ".txt", ".m4a", ".wav", ".opus"}:
            continue
        # only names that look like slices
        m = re.match(r"^(.+)-ss(\d+)-t(\d+)$", path.stem)
        if m:
            stems_with_media.add(path.stem)
    missing = sorted(stems_with_media - have_srt)
    for stem in missing:
        print(f"# warn: no srt for {stem} (skipped)", file=sys.stderr)


def _ts_to_seconds(h: str, m: str, s: str, ms: str) -> float:
    ms_part = int(ms.ljust(3, "0")[:3])
    return int(h) * 3600 + int(m) * 60 + int(s) + ms_part / 1000.0


def parse_srt_cues(text: str) -> List[Tuple[float, float, str]]:
    """Return list of (start_sec, end_sec, text) from SRT body."""
    # Normalize newlines; split on blank lines between cues.
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n").strip())
    cues: List[Tuple[float, float, str]] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip() != ""]
        if not lines:
            continue
        # Optional leading index line
        idx = 0
        if lines[0].isdigit():
            idx = 1
        if idx >= len(lines):
            continue
        tm = TIME_RE.search(lines[idx])
        if not tm:
            continue
        start = _ts_to_seconds(tm.group("h"), tm.group("m"), tm.group("s"), tm.group("ms"))
        end = _ts_to_seconds(tm.group("h2"), tm.group("m2"), tm.group("s2"), tm.group("ms2"))
        body_lines = lines[idx + 1 :]
        if not body_lines:
            continue
        body = " ".join(body_lines).strip()
        if not body:
            continue
        cues.append((start, end, body))
    return cues


def format_axis_time(seconds: float) -> str:
    """Format like 句轴原文: trim trailing zeros, keep at least one decimal if needed."""
    # Round to ms to avoid float noise, then strip.
    rounded = round(seconds + 1e-9, 3)
    text = f"{rounded:.3f}".rstrip("0").rstrip(".")
    if "." not in text:
        text += ".0"
    # Prefer at least 2 decimal places when we had sub-second precision originally
    # Matching common axis style: 99.16 / 100.62 — keep 2 if exactly .x0 from 2-dp source
    if re.fullmatch(r"-?\d+\.\d", text):
        text += "0"
    return text


def chunk_to_axis_cues(chunk: SrtChunk) -> List[AxisCue]:
    raw = chunk.path.read_text(encoding="utf-8")
    local = parse_srt_cues(raw)
    out: List[AxisCue] = []
    for start, end, text in local:
        out.append(
            AxisCue(
                start=start + chunk.ss,
                end=end + chunk.ss,
                text=text,
                source_ss=chunk.ss,
                source_name=chunk.path.name,
            )
        )
    return out


def assemble(chunks: Sequence[SrtChunk]) -> List[AxisCue]:
    cues: List[AxisCue] = []
    for chunk in chunks:
        cues.extend(chunk_to_axis_cues(chunk))
    # Stable sort by global start (then end, then source ss) for crossed blocks.
    cues.sort(key=lambda c: (c.start, c.end, c.source_ss, c.source_name))
    return cues


def write_axis(path: Path, cues: Iterable[AxisCue]) -> int:
    lines = [
        f"{{{format_axis_time(c.start)}}} {{{format_axis_time(c.end)}}} {c.text}"
        for c in cues
    ]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return len(lines)


def default_out_path(indir: Path) -> Path:
    return indir.parent / "句轴原文_aligned.txt"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Assemble per-chunk aligned SRTs into 句轴原文_aligned.txt"
    )
    parser.add_argument(
        "--indir",
        type=Path,
        required=True,
        help="aligning directory containing *-ssN-tM.srt files",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="output path (default: <indir>/../句轴原文_aligned.txt)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list chunks and cue counts only; do not write",
    )
    args = parser.parse_args(argv)

    indir = args.indir.resolve()
    if not indir.is_dir():
        print(f"Error: not a directory: {indir}", file=sys.stderr)
        return 1

    chunks = discover_srt_chunks(indir)
    warn_missing_srt_siblings(indir, chunks)

    if not chunks:
        print(f"Error: no *-ss*-t*.srt under {indir}", file=sys.stderr)
        return 1

    total_cues = 0
    for ch in chunks:
        n = len(parse_srt_cues(ch.path.read_text(encoding="utf-8")))
        total_cues += n
        print(f"  ss={ch.ss:>5} t={ch.t:<4} cues={n:<4} {ch.path.name}", flush=True)

    out = (args.output or default_out_path(indir)).resolve()
    print(f"# files={len(chunks)} cues={total_cues} out={out}", flush=True)

    if args.dry_run:
        print("# dry-run: not writing", flush=True)
        return 0

    cues = assemble(chunks)
    n = write_axis(out, cues)
    print(f"# wrote {n} lines -> {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
