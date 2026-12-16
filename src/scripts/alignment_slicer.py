#!/usr/bin/env python3
"""
alignment_slicer.py - Sentence-axis driven audio slicer (for re-alignment work).

Unrelated to src/vad/auto_slicer.py (that one is VAD driven). This tool cuts a
long recording into chunks whose boundaries always fall *between* sentences of
an existing sentence-axis file, so every chunk can be fed back to an ASR /
alignment API together with the exact sentences it is supposed to contain.

Input sentence-axis format (one sentence per line)::

    {99.16} {100.62} あ、 あ、 あ、

Plan CSV format - timestamps are copied verbatim from the sentence-axis file so
that a row can always be traced back to a concrete line::

    start,end
    99.16,551.76

A row means: the chunk begins at the line whose *start* is 99.16 and ends at the
line whose *end* is 551.76. ffmpeg arguments are derived from the row:

    ss = floor(max(0, start - pad))
    t  = ceil(end + pad) - ss

Cutting writes a matching pair per chunk, so the alignment request never has to
recover the text by matching timestamps back to the source file::

    悠然生活之庭-1-ss94-t522.mp3    the audio slice
    悠然生活之庭-1-ss94-t522.txt    exactly the sentences that slice contains
    悠然生活之庭-manifest.csv        one row per chunk, incl. source line numbers

Usage::

    # 1. produce / review the plan
    python src/scripts/alignment_slicer.py plan -i 句轴原文.txt -o slice_plan.csv

    # 2. cut (dry run by default, add --execute to actually write files)
    python src/scripts/alignment_slicer.py cut -i 句轴原文.txt --plan slice_plan.csv \
        --audio input.opus --outdir aligning --prefix 悠然生活之庭 --execute
"""

import argparse
import csv
import math
import os
import subprocess
import sys
from dataclasses import dataclass, replace

_SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from util.text_metrics import calc_length  # noqa: E402
from util.axis_line import AxisLine, format_axis_line, parse_axis_line, with_speaker  # noqa: E402

# A sentence longer than this is treated as a corrupted end timestamp and is
# clamped to the next sentence's start for all time arithmetic.
MAX_SENTENCE_SEC = 60.0

@dataclass(frozen=True)
class SentenceLine:
    """One line of the sentence-axis file."""

    lineno: int
    start_str: str
    end_str: str
    start: float
    end: float
    text: str
    defect: str = ""
    tags: tuple[str, ...] = ()
    active_speaker: str | None = None

    @property
    def reliable(self) -> bool:
        """Whether the timestamps are sane enough to cut on."""
        return not self.defect


@dataclass(frozen=True)
class Segment:
    """A planned chunk covering sentence lines [first, last] inclusive."""

    first: int
    last: int


@dataclass(frozen=True)
class CutSpec:
    """ffmpeg arguments derived from a segment."""

    ss: int
    t: int

    @property
    def end(self) -> int:
        return self.ss + self.t


@dataclass(frozen=True)
class Chunk:
    """A cut chunk: the audio slice plus the sentences it is meant to contain."""

    index: int
    segment: Segment
    spec: CutSpec
    audio_path: str
    text_path: str


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------


def parse_sentence_axis(path: str) -> list[SentenceLine]:
    """Read a sentence-axis file. Timestamp strings are kept verbatim."""
    lines: list[SentenceLine] = []
    speaker = None

    with open(path, "r", encoding="utf-8") as f:
        for lineno, raw in enumerate(f, 1):
            row = parse_axis_line(raw.lstrip("\ufeff"))
            if row.start is None or row.end is None:
                continue
            speaker = row.speaker or speaker
            lines.append(
                SentenceLine(
                    lineno=lineno,
                    start_str=row.start_token[1:-1],
                    end_str=row.end_token[1:-1],
                    start=row.start,
                    end=row.end,
                    text=row.text,
                    tags=row.tags,
                    active_speaker=speaker,
                )
            )

    return _flag_defects(lines)


def defect_warnings(lines: list[SentenceLine]) -> list[str]:
    """Human-readable notes for every line excluded from being a cut boundary."""
    return [
        f"line {ln.lineno}: {ln.defect} - [{ln.text[:20]}], not used as a cut boundary"
        for ln in lines
        if ln.defect
    ]


def _flag_defects(lines: list[SentenceLine]) -> list[SentenceLine]:
    """Mark lines whose timestamps cannot be trusted as a cut boundary."""
    flagged: list[SentenceLine] = []

    for i, ln in enumerate(lines):
        defect = ""
        if ln.end < ln.start:
            defect = f"end {ln.end_str} precedes start {ln.start_str}"
        elif i + 1 < len(lines) and ln.end > lines[i + 1].start and (ln.end - ln.start) > MAX_SENTENCE_SEC:
            defect = f"end {ln.end_str} overruns the next sentence"
        elif i > 0 and ln.start < lines[i - 1].start:
            defect = f"start {ln.start_str} goes backwards (previous {lines[i - 1].start_str})"
        flagged.append(replace(ln, defect=defect))

    return flagged


def effective_end(lines: list[SentenceLine], i: int) -> float:
    """End time of line *i* usable for arithmetic.

    A defective line still sits inside some chunk, so its timestamps must not
    poison duration maths: fall back to the span between its own start and the
    next sentence.
    """
    ln = lines[i]
    if ln.reliable:
        return ln.end
    ceiling = lines[i + 1].start if i + 1 < len(lines) else ln.end
    return min(max(ln.end, ln.start), max(ceiling, ln.start))


# --------------------------------------------------------------------------
# planning
# --------------------------------------------------------------------------


def _gap_after(lines: list[SentenceLine], i: int) -> float:
    """Silence between line *i* and the next line; large value at EOF."""
    if i + 1 >= len(lines):
        return 99.0
    return max(0.0, lines[i + 1].start - effective_end(lines, i))


def _can_cut_after(lines: list[SentenceLine], i: int) -> bool:
    """Whether a chunk may end at line *i*.

    Both sides of the seam must be trustworthy: line *i* supplies the end of one
    chunk and line *i+1* the start of the next.
    """
    if not lines[i].reliable:
        return False
    return i + 1 >= len(lines) or lines[i + 1].reliable


def _last_valid_cut(lines: list[SentenceLine], upper: int, lower: int) -> int | None:
    """Walk back from *upper* to *lower* for the first usable boundary."""
    for j in range(upper, lower - 1, -1):
        if _can_cut_after(lines, j):
            return j
    return None


def _boundary_score(
    lines: list[SentenceLine],
    i: int,
    duration: float,
    target_t: float,
    min_boundary_len: float,
) -> float:
    """Rate cutting right after line *i*.

    Short lines are penalised: their timestamps carry the largest error relative
    to the audio, so a cut next to them risks clipping speech.
    """
    len_before = calc_length(lines[i].text)
    len_after = calc_length(lines[i + 1].text) if i + 1 < len(lines) else 99.0

    score = 0.0
    score += min(_gap_after(lines, i), 6.0) * 12.0
    score += min(len_before, 25.0) * 1.5
    score += min(len_after, 25.0) * 1.5
    score -= abs(duration - target_t) * 0.5
    if len_before < min_boundary_len:
        score -= 60.0
    if len_after < min_boundary_len:
        score -= 60.0
    return score


def plan_segments(
    lines: list[SentenceLine],
    pad: float = 5.0,
    max_t: float = 600.0,
    target_t: float = 500.0,
    min_t: float = 380.0,
    min_boundary_len: float = 8.0,
    max_silence: float = 30.0,
    min_chunk: float = 60.0,
) -> list[Segment]:
    """Greedily group sentences into chunks of at most *max_t* seconds."""
    segments: list[Segment] = []
    i = 0
    n = len(lines)

    while i < n:
        ss = max(0.0, lines[i].start - pad)

        furthest = i
        while furthest + 1 < n and (effective_end(lines, furthest + 1) + pad) - ss <= max_t:
            furthest += 1

        # A long silence is never worth encoding into a chunk, so it always wins
        # over the duration preferences.
        forced = next(
            (j for j in range(i, furthest + 1) if _gap_after(lines, j) > max_silence),
            None,
        )
        if forced is not None and forced < n - 1:
            usable = _last_valid_cut(lines, forced, i)
            if usable is not None:
                segments.append(Segment(i, usable))
                i = usable + 1
                continue

        if furthest >= n - 1:
            segments.append(Segment(i, n - 1))
            break

        best, best_score = None, -math.inf
        for j in range(i, furthest + 1):
            if not _can_cut_after(lines, j):
                continue
            duration = (effective_end(lines, j) + pad) - ss
            if duration < min_t:
                continue
            score = _boundary_score(lines, j, duration, target_t, min_boundary_len)
            if score > best_score:
                best, best_score = j, score
        if best is None:
            fallback = _last_valid_cut(lines, furthest, i)
            best = furthest if fallback is None else fallback

        segments.append(Segment(i, best))
        i = best + 1

    return _merge_undersized(lines, segments, pad, max_t, min_chunk)


def _span(lines: list[SentenceLine], first: int, last: int, pad: float) -> float:
    """Padded duration of a candidate chunk."""
    return (effective_end(lines, last) + pad) - max(0.0, lines[first].start - pad)


def _merge_undersized(
    lines: list[SentenceLine],
    segments: list[Segment],
    pad: float,
    max_t: float,
    min_chunk: float,
) -> list[Segment]:
    """Fold chunks too small to deserve their own API round-trip into a neighbour.

    Silence-forced breaks can leave a stray tail of a few sentences; absorbing
    the silence is cheaper than an extra request.
    """
    merged: list[Segment] = []
    pending = list(segments)

    while pending:
        seg = pending.pop(0)
        if _span(lines, seg.first, seg.last, pad) >= min_chunk:
            merged.append(seg)
            continue

        prev = merged[-1] if merged else None
        nxt = pending[0] if pending else None
        prev_fits = prev is not None and _span(lines, prev.first, seg.last, pad) <= max_t
        next_fits = nxt is not None and _span(lines, seg.first, nxt.last, pad) <= max_t

        if prev_fits:
            merged[-1] = Segment(prev.first, seg.last)
        elif next_fits:
            pending[0] = Segment(seg.first, nxt.last)
        else:
            merged.append(seg)

    return merged


def to_cut_spec(
    lines: list[SentenceLine], segment: Segment, pad: float = 5.0
) -> CutSpec:
    """Derive integer ffmpeg ``-ss`` / ``-t`` from a segment.

    ss floors and the end ceils, so the padded range is always fully covered and
    the numbers in the filename are exactly the ffmpeg arguments used.
    """
    ss = int(math.floor(max(0.0, lines[segment.first].start - pad)))
    end = int(math.ceil(effective_end(lines, segment.last) + pad))
    return CutSpec(ss=ss, t=end - ss)


# --------------------------------------------------------------------------
# plan CSV
# --------------------------------------------------------------------------


def write_plan_csv(path: str, lines: list[SentenceLine], segments: list[Segment]) -> None:
    """Write the plan; timestamps are copied verbatim from the sentence file."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["start", "end"])
        for seg in segments:
            writer.writerow([lines[seg.first].start_str, lines[seg.last].end_str])


def read_plan_csv(path: str, lines: list[SentenceLine]) -> list[Segment]:
    """Read a plan CSV and resolve each row back to sentence line indices.

    Rows are matched in order, so duplicated timestamps resolve to the earliest
    line at or after the previous row.
    """
    segments: list[Segment] = []
    cursor = 0

    with open(path, "r", encoding="utf-8", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            start_str, end_str = row[0].strip(), row[1].strip()
            if not _is_number(start_str) or not _is_number(end_str):
                continue  # header

            first = _find_line(lines, start_str, cursor, at_end=False)
            last = _find_line(lines, end_str, first, at_end=True)
            segments.append(Segment(first, last))
            cursor = last + 1

    return segments


def _is_number(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def _find_line(lines: list[SentenceLine], stamp: str, since: int, at_end: bool) -> int:
    """Locate the line whose start (or end, when *at_end*) equals *stamp*.

    The literal string is tried first so a hand-written plan matches exactly;
    the numeric comparison only covers reformatted timestamps.
    """
    for i in range(since, len(lines)):
        if (lines[i].end_str if at_end else lines[i].start_str) == stamp:
            return i
    for i in range(since, len(lines)):
        if abs((lines[i].end if at_end else lines[i].start) - float(stamp)) < 1e-3:
            return i

    field = "end" if at_end else "start"
    raise ValueError(f"plan CSV: no sentence line with {field}={stamp} at or after line index {since}")


# --------------------------------------------------------------------------
# cutting
# --------------------------------------------------------------------------


def build_ffmpeg_command(
    audio: str, spec: CutSpec, out_path: str, bitrate: str, channels: int
) -> list[str]:
    """ffmpeg command for one chunk (input seek, re-encode to mp3)."""
    return [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-y",
        "-ss", str(spec.ss),
        "-i", audio,
        "-t", str(spec.t),
        "-vn",
        "-ac", str(channels),
        "-b:a", bitrate,
        out_path,
    ]


def output_stem(prefix: str, index: int, spec: CutSpec) -> str:
    return f"{prefix}-{index}-ss{spec.ss}-t{spec.t}"


def chunk_text(lines: list[SentenceLine], segment: Segment, stamped: bool = False) -> str:
    """The sentences a chunk contains, one per line, copied verbatim."""
    body = []
    for index, ln in enumerate(lines[segment.first : segment.last + 1]):
        row = AxisLine(ln.text, f"{{{ln.start_str}}}" if stamped else "",
                       f"{{{ln.end_str}}}" if stamped else "", ln.tags)
        if index == 0 and not row.speaker and ln.active_speaker:
            row = with_speaker(row, ln.active_speaker)
        body.append(format_axis_line(row))
    return "\n".join(body) + "\n"


def cut_segments(
    lines: list[SentenceLine],
    segments: list[Segment],
    audio: str,
    outdir: str,
    prefix: str,
    pad: float = 5.0,
    bitrate: str = "128k",
    channels: int = 1,
    stamped_text: bool = False,
    execute: bool = False,
) -> list[Chunk]:
    """Cut every segment, one at a time, so downstream work can start early.

    Each chunk yields an ``.mp3`` plus a ``.txt`` of the exact sentences it
    covers, which is what an alignment request needs. Without *execute* nothing
    is written and the ffmpeg commands are printed instead.
    """
    chunks: list[Chunk] = []

    if execute:
        os.makedirs(outdir, exist_ok=True)

    for index, seg in enumerate(segments, 1):
        spec = to_cut_spec(lines, seg, pad)
        stem = os.path.join(outdir, output_stem(prefix, index, spec))
        audio_path, text_path = f"{stem}.mp3", f"{stem}.txt"
        command = build_ffmpeg_command(audio, spec, audio_path, bitrate, channels)
        sentences = seg.last - seg.first + 1

        if execute:
            proc = subprocess.run(command, capture_output=True)
            if proc.returncode != 0:
                raise RuntimeError(
                    f"ffmpeg failed for chunk {index} (rc={proc.returncode}): "
                    f"{proc.stderr.decode(errors='replace')[-500:]}"
                )
            with open(text_path, "w", encoding="utf-8") as f:
                f.write(chunk_text(lines, seg, stamped_text))
            size_mb = os.path.getsize(audio_path) / (1024 * 1024)
            print(
                f"[{index:>2}] wrote {os.path.basename(audio_path)} "
                f"({size_mb:.1f} MB) + {sentences} sentences",
                file=sys.stderr,
            )
        else:
            print(f"[{index:>2}] DRY RUN {subprocess.list2cmdline(command)}", file=sys.stderr)
            print(
                f"[{index:>2}] DRY RUN would write {sentences} sentences to "
                f"{os.path.basename(text_path)}",
                file=sys.stderr,
            )

        chunks.append(Chunk(index, seg, spec, audio_path, text_path))

    return chunks


def write_manifest(path: str, chunks: list[Chunk], lines: list[SentenceLine]) -> None:
    """One row per chunk: everything the alignment step needs to pair up files."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            ["index", "start", "end", "first_line", "last_line", "sentences", "ss", "t", "audio", "text"]
        )
        for chunk in chunks:
            seg = chunk.segment
            writer.writerow([
                chunk.index,
                lines[seg.first].start_str,
                lines[seg.last].end_str,
                lines[seg.first].lineno,
                lines[seg.last].lineno,
                seg.last - seg.first + 1,
                chunk.spec.ss,
                chunk.spec.t,
                os.path.basename(chunk.audio_path),
                os.path.basename(chunk.text_path),
            ])


# --------------------------------------------------------------------------
# reporting
# --------------------------------------------------------------------------


def print_report(lines: list[SentenceLine], segments: list[Segment], pad: float) -> None:
    """Human-readable schedule, written to stderr."""
    header = (
        f"{'#':>3} {'ss':>6} {'t':>5} {'end':>6} {'lines':>12} {'gap':>6}  first / last sentence"
    )
    print(header, file=sys.stderr)
    for index, seg in enumerate(segments, 1):
        spec = to_cut_spec(lines, seg, pad)
        gap = _gap_after(lines, seg.last)
        print(
            f"{index:>3} {spec.ss:6d} {spec.t:5d} {spec.end:6d} "
            f"{lines[seg.first].lineno:>5}-{lines[seg.last].lineno:<6} {gap:6.2f}  "
            f"[{lines[seg.first].text[:16]}] / [{lines[seg.last].text[:16]}]",
            file=sys.stderr,
        )


def check_segments(lines: list[SentenceLine], segments: list[Segment]) -> list[str]:
    """Report chunk edges that landed on a defective line (hand-edited plans)."""
    problems: list[str] = []
    for index, seg in enumerate(segments, 1):
        for role, i in (("starts", seg.first), ("ends", seg.last)):
            if not lines[i].reliable:
                problems.append(
                    f"chunk {index} {role} on line {lines[i].lineno}: {lines[i].defect}"
                )
    return problems


def print_warnings(warnings: list[str]) -> None:
    for w in warnings:
        print(f"WARNING {w}", file=sys.stderr)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _add_tuning_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pad", type=float, default=5.0,
                        help="padding added on both sides, clamped at 0 (default: 5)")
    parser.add_argument("--max-t", type=float, default=600.0,
                        help="hard upper bound of chunk duration (default: 600)")
    parser.add_argument("--target-t", type=float, default=500.0,
                        help="preferred chunk duration (default: 500)")
    parser.add_argument("--min-t", type=float, default=380.0,
                        help="chunks shorter than this are avoided (default: 380)")
    parser.add_argument("--min-boundary-len", type=float, default=8.0,
                        help="weighted text length required at a cut boundary (default: 8)")
    parser.add_argument("--max-silence", type=float, default=30.0,
                        help="silence longer than this always forces a cut (default: 30)")
    parser.add_argument("--min-chunk", type=float, default=60.0,
                        help="chunks below this are merged into a neighbour (default: 60)")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Slice audio on sentence-axis boundaries for re-alignment.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="write the slice plan CSV")
    p_plan.add_argument("-i", "--input", required=True, help="sentence-axis file")
    p_plan.add_argument("-o", "--output", help="plan CSV path (default: stdout)")
    _add_tuning_args(p_plan)

    p_cut = sub.add_parser("cut", help="cut chunks from a plan (dry run by default)")
    p_cut.add_argument("-i", "--input", required=True, help="sentence-axis file")
    p_cut.add_argument("--audio", required=True, help="source media file")
    p_cut.add_argument("--plan", help="plan CSV; planned on the fly when omitted")
    p_cut.add_argument("--save-plan", help="write the on-the-fly plan to this CSV")
    p_cut.add_argument("--outdir", default=".", help="output directory (default: .)")
    p_cut.add_argument("--prefix", default="segment", help="output filename prefix")
    p_cut.add_argument("--bitrate", default="128k", help="mp3 bitrate (default: 128k)")
    p_cut.add_argument("--channels", type=int, default=1, help="output channels (default: 1)")
    p_cut.add_argument("--stamped-text", action="store_true",
                       help="keep the {start} {end} prefix in the per-chunk text")
    p_cut.add_argument("--manifest", help="manifest CSV path (default: <outdir>/<prefix>-manifest.csv)")
    p_cut.add_argument("--limit", type=int, help="only cut the first N chunks (smoke test)")
    p_cut.add_argument("--execute", action="store_true",
                       help="actually run ffmpeg; otherwise only print the commands")
    _add_tuning_args(p_cut)

    args = parser.parse_args()

    lines = parse_sentence_axis(args.input)
    if not lines:
        print(f"Error: no sentence lines parsed from {args.input}", file=sys.stderr)
        sys.exit(1)
    print_warnings(defect_warnings(lines))

    if args.command == "cut" and args.plan:
        segments = read_plan_csv(args.plan, lines)
    else:
        segments = plan_segments(
            lines,
            pad=args.pad,
            max_t=args.max_t,
            target_t=args.target_t,
            min_t=args.min_t,
            min_boundary_len=args.min_boundary_len,
            max_silence=args.max_silence,
            min_chunk=args.min_chunk,
        )

    print_report(lines, segments, args.pad)
    print_warnings(check_segments(lines, segments))
    print(f"# {len(segments)} chunks over {len(lines)} sentences", file=sys.stderr)

    if args.command == "plan":
        if args.output:
            write_plan_csv(args.output, lines, segments)
            print(f"# plan written to {args.output}", file=sys.stderr)
        else:
            print("start,end")
            for seg in segments:
                print(f"{lines[seg.first].start_str},{lines[seg.last].end_str}")
        return

    if args.save_plan:
        write_plan_csv(args.save_plan, lines, segments)
        print(f"# plan written to {args.save_plan}", file=sys.stderr)

    if args.limit:
        segments = segments[: args.limit]

    chunks = cut_segments(
        lines,
        segments,
        audio=args.audio,
        outdir=args.outdir,
        prefix=args.prefix,
        pad=args.pad,
        bitrate=args.bitrate,
        channels=args.channels,
        stamped_text=args.stamped_text,
        execute=args.execute,
    )

    if args.execute:
        manifest = args.manifest or os.path.join(args.outdir, f"{args.prefix}-manifest.csv")
        write_manifest(manifest, chunks, lines)
        print(f"# manifest written to {manifest}", file=sys.stderr)


if __name__ == "__main__":
    main()
