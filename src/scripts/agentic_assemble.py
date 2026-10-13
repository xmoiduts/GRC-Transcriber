#!/usr/bin/env python3
"""
agentic_assemble.py - Bookkeeping for the agentic-assemble skill.

Agents write sentence parts; this script plans the parts, lints them, records
review verdicts, and merges accepted parts into ``句轴原文.txt``. No sentence
text passes through the orchestrating agent.

Subcommands::

    init    Plan parts from cutpoints and write assemble_parts/manifest.json
    lint    Check line length, over-limit ratio, and tail coverage of parts
    mark    Record a review verdict (accepted / redo / failed)
    status  Print the manifest as one line per part
    merge   Concatenate parts in order and atomically write 句轴原文.txt

Usage::

    python src/scripts/agentic_assemble.py init --csv merged_word_timestamps.csv --cutpoints 3003 5991
    python src/scripts/agentic_assemble.py lint --manifest assemble_parts/manifest.json --all
    python src/scripts/agentic_assemble.py mark --manifest assemble_parts/manifest.json --index 2 --status redo --note "tail"
    python src/scripts/agentic_assemble.py merge --manifest assemble_parts/manifest.json
"""

from __future__ import annotations

import argparse
import bisect
import json
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

src_path = Path(__file__).parent.parent
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

from scripts.rangetime import parse_line
from sentence_builder.assemble_output import (
    AXIS_ORIGINAL_FILENAME,
    AssemblePart,
    build_merged_text,
    strip_trailing_punctuation,
    write_axis_original_atomic,
)
from util.text_metrics import calc_length

MANIFEST_NAME = "manifest.json"
DEFAULT_WORKDIR = "assemble_parts"
STATUSES = ("pending", "accepted", "redo", "failed")

PART_LINE_RE = re.compile(r"^\{(\d+(?:\.\d+)?)\}\s+\{(\d+(?:\.\d+)?)\}\s*(.*)$")

# Leftover speech after a part's last end time is ignored below this size,
# so a trailing "うん" does not force a redo.
DEFAULT_TAIL_WORDS = 3
TIME_EPS = 0.01


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

def load_manifest(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def save_manifest(path: Path, manifest: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    tmp.replace(path)


def part_file(manifest_path: Path, part: dict) -> Path:
    return manifest_path.parent / part["file"]


def lint_file(manifest_path: Path, part: dict) -> Path:
    return manifest_path.parent / f"lint_{part['index']:02d}.txt"


def get_part(manifest: dict, index: int) -> dict:
    for part in manifest["parts"]:
        if part["index"] == index:
            return part
    raise SystemExit(f"Error: no part with index {index}")


def status_line(manifest_path: Path, part: dict) -> str:
    path = part_file(manifest_path, part)
    count = "-"
    if path.exists():
        count = str(sum(1 for ln in path.read_text(encoding="utf-8").split("\n") if ln.strip()))
    note = f" | {part['note']}" if part.get("note") else ""
    return (
        f"PART {part['index']:02d} | lines {part['start']}-{part['end']} | "
        f"{count} sentences | {part['status']} | attempts {part['attempts']}{note}"
    )


# ---------------------------------------------------------------------------
# Source CSV
# ---------------------------------------------------------------------------

def count_lines(csv_path: Path) -> int:
    with open(csv_path, "r", encoding="utf-8") as handle:
        return sum(1 for _ in handle)


def read_range(csv_path: Path, start_line: int, end_line: int) -> List[Tuple[int, float, float, str]]:
    """Return (line_num, start, end, text) for content words in the 1-based line range."""
    words = []
    with open(csv_path, "r", encoding="utf-8") as handle:
        for line_num, line in enumerate(handle, 1):
            if line_num < start_line:
                continue
            if line_num > end_line:
                break
            parsed = parse_line(line)
            if parsed is None:
                continue
            start, end, text = parsed
            if text.strip() == "":
                continue
            words.append((line_num, start, end, text.strip()))
    return words


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------

def cmd_init(args: argparse.Namespace) -> int:
    csv_path = Path(args.csv).resolve()
    if not csv_path.exists():
        print(f"Error: CSV not found: {csv_path}", file=sys.stderr)
        return 1

    total = count_lines(csv_path)
    cutpoints = list(args.cutpoints)
    if any(b <= a for a, b in zip(cutpoints, cutpoints[1:])):
        print("Error: cutpoints must be strictly increasing", file=sys.stderr)
        return 1
    if cutpoints and (cutpoints[0] < 1 or cutpoints[-1] >= total):
        print(f"Error: cutpoints must be within 1..{total - 1}", file=sys.stderr)
        return 1

    workdir = Path(args.workdir).resolve() if args.workdir else csv_path.parent / DEFAULT_WORKDIR
    manifest_path = workdir / MANIFEST_NAME
    if manifest_path.exists() and not args.force:
        print(f"Error: manifest exists: {manifest_path} (use --force to replan)", file=sys.stderr)
        return 2
    workdir.mkdir(parents=True, exist_ok=True)

    bounds = [0] + cutpoints + [total]
    parts = []
    for idx, (prev, cur) in enumerate(zip(bounds, bounds[1:]), 1):
        start, end = prev + 1, cur
        parts.append({
            "index": idx,
            "start": start,
            "end": end,
            "file": f"part_{idx:02d}_{start}-{end}.txt",
            "status": "pending",
            "attempts": 0,
            "note": "",
        })

    manifest = {
        "csv": str(csv_path),
        "result_dir": str(csv_path.parent),
        "total_lines": total,
        "max_line_length": args.max_line_length,
        "max_over_limit_pct": args.max_over_pct,
        "tail_words": args.tail_words,
        "parts": parts,
    }
    save_manifest(manifest_path, manifest)

    print(f"MANIFEST {manifest_path}")
    for part in parts:
        print(f"PART {part['index']:02d} | lines {part['start']}-{part['end']} | {part_file(manifest_path, part)}")
    return 0


# ---------------------------------------------------------------------------
# lint
# ---------------------------------------------------------------------------

def parse_part(path: Path) -> Tuple[List[Tuple[int, float, float, str]], List[int]]:
    """Return ((part_line_num, start, end, body) rows, malformed part line numbers)."""
    rows, malformed = [], []
    text = path.read_text(encoding="utf-8")
    for line_num, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        match = PART_LINE_RE.match(line.strip())
        if not match:
            malformed.append(line_num)
            continue
        rows.append((line_num, float(match.group(1)), float(match.group(2)), match.group(3)))
    return rows, malformed


def count_uncovered(words: list, rows: list) -> Tuple[int, int, Optional[int]]:
    """Content words whose midpoint lies in no sentence interval: (total, longest run, run start line)."""
    intervals = sorted((s, e) for _, s, e, _ in rows)
    starts = [s for s, _ in intervals]
    # Running max of interval ends lets one bisect answer "is t covered?".
    max_end, reach = [], float("-inf")
    for _, e in intervals:
        reach = max(reach, e)
        max_end.append(reach)

    total = run = best = 0
    run_start = best_start = None
    for line_num, s, e, _ in words:
        mid = (s + e) / 2
        pos = bisect.bisect_right(starts, mid + TIME_EPS) - 1
        covered = pos >= 0 and max_end[pos] >= mid - TIME_EPS
        if covered:
            run = 0
            continue
        total += 1
        if run == 0:
            run_start = line_num
        run += 1
        if run > best:
            best, best_start = run, run_start
    return total, best, best_start


def lint_part(manifest: dict, manifest_path: Path, part: dict) -> Tuple[bool, str, str]:
    """Return (passed, one-line summary, full report)."""
    idx = part["index"]
    path = part_file(manifest_path, part)
    max_len = float(manifest["max_line_length"])
    max_pct = float(manifest["max_over_limit_pct"])
    tail_words_limit = int(manifest.get("tail_words", DEFAULT_TAIL_WORDS))

    header = f"PART {idx:02d} lines {part['start']}-{part['end']} file {path.name}"
    if not path.exists():
        return False, f"LINT {idx:02d} FAIL missing file", f"{header}\nFAIL MISSING: part file not written\n"

    rows, malformed = parse_part(path)
    if not rows:
        return False, f"LINT {idx:02d} FAIL empty", f"{header}\nFAIL EMPTY: no parsable sentence lines\n"

    words = read_range(Path(manifest["csv"]), part["start"], part["end"])

    lengths = [(ln, calc_length(body), body) for ln, _, _, body in rows]
    long_lines = [(ln, length, body) for ln, length, body in lengths if length > max_len]
    over_pct = len(long_lines) / len(rows) * 100.0
    over_fail = over_pct > max_pct

    part_last_end = max(e for _, _, e, _ in rows)
    leftover = [w for w in words if w[1] > part_last_end + TIME_EPS]
    src_last_end = words[-1][2] if words else part_last_end
    tail_fail = len(leftover) > tail_words_limit

    uncovered, longest_run, run_line = count_uncovered(words, rows)

    report = [header, f"sentences {len(rows)} | source content words {len(words)}", ""]

    report.append(
        f"{'FAIL' if tail_fail else 'PASS'} TAIL: part ends {{{part_last_end:.2f}}}, "
        f"source speech ends {{{src_last_end:.2f}}}, {len(leftover)} content words after "
        f"(limit {tail_words_limit})"
    )
    if leftover:
        preview = "".join(w[3] for w in leftover[:40])
        report.append(f"  leftover starts at CSV line {leftover[0][0]}: {preview[:60]}")

    report.append(
        f"{'FAIL' if over_fail else 'PASS'} OVER_RATIO: {len(long_lines)}/{len(rows)} lines "
        f"({over_pct:.1f}%) over {max_len:g} (limit {max_pct:g}%)"
    )

    report.append(f"{'CHECK' if long_lines else 'PASS'} LONG_LINES: {len(long_lines)} lines over {max_len:g}")
    for ln, length, body in sorted(long_lines, key=lambda item: -item[1])[:20]:
        report.append(f"  part line {ln}: length {length:g}: {body[:60]}")
    if len(long_lines) > 20:
        report.append(f"  ... {len(long_lines) - 20} more")

    report.append("")
    report.append(f"INFO MALFORMED: {len(malformed)} lines" + (f" (first at part line {malformed[0]})" if malformed else ""))
    report.append(
        f"INFO UNCOVERED: {uncovered} content words outside every sentence span"
        + (f", longest run {longest_run} from CSV line {run_line}" if longest_run else "")
    )

    passed = not (tail_fail or over_fail)
    summary = (
        f"LINT {idx:02d} {'PASS' if passed else 'FAIL'} | sentences {len(rows)} | "
        f"tail {len(leftover)} words | over {len(long_lines)}/{len(rows)} ({over_pct:.1f}%) | "
        f"malformed {len(malformed)} | uncovered {uncovered}"
    )
    return passed, summary, "\n".join(report) + "\n"


def cmd_lint(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    manifest = load_manifest(manifest_path)
    if args.all:
        parts = [p for p in manifest["parts"] if p["status"] in ("pending", "redo")]
    else:
        parts = [get_part(manifest, i) for i in args.index]

    for part in parts:
        _, summary, report = lint_part(manifest, manifest_path, part)
        lint_file(manifest_path, part).write_text(report, encoding="utf-8", newline="\n")
        print(f"{summary} | report {lint_file(manifest_path, part)}")
    return 0


# ---------------------------------------------------------------------------
# mark / status
# ---------------------------------------------------------------------------

def cmd_mark(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    manifest = load_manifest(manifest_path)
    part = get_part(manifest, args.index)
    part["status"] = args.status
    if args.status == "redo":
        part["attempts"] += 1
    part["note"] = args.note or ""
    save_manifest(manifest_path, manifest)
    print(status_line(manifest_path, part))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    manifest = load_manifest(manifest_path)
    for part in manifest["parts"]:
        print(status_line(manifest_path, part))
    return 0


# ---------------------------------------------------------------------------
# merge
# ---------------------------------------------------------------------------

def cmd_merge(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).resolve()
    manifest = load_manifest(manifest_path)

    open_parts = [p["index"] for p in manifest["parts"] if p["status"] in ("pending", "redo")]
    if open_parts and not args.allow_open:
        print(f"Error: parts not reviewed yet: {open_parts} (use --allow-open to placeholder them)", file=sys.stderr)
        return 2

    result_dir = Path(manifest["result_dir"])
    target = result_dir / AXIS_ORIGINAL_FILENAME
    if target.exists() and not args.force:
        print(f"Error: {target} exists (use --force to overwrite)", file=sys.stderr)
        return 2

    assemble_parts = []
    for part in manifest["parts"]:
        path = part_file(manifest_path, part)
        mergeable = part["status"] == "accepted" and path.exists()
        text = path.read_text(encoding="utf-8") if mergeable else ""
        if mergeable and not args.keep_punct:
            text = strip_trailing_punctuation(text)
        assemble_parts.append(AssemblePart(
            task_index=part["index"],
            line_range=(part["start"], part["end"]),
            text=text,
            mergeable=mergeable,
        ))
        label = "merged" if mergeable else "placeholder"
        print(f"PART {part['index']:02d} | lines {part['start']}-{part['end']} | {label}")

    content = build_merged_text(assemble_parts)
    written = write_axis_original_atomic(result_dir, content)
    line_count = sum(1 for ln in content.split("\n") if ln.strip())
    placeholders = sum(1 for p in assemble_parts if not p.mergeable)
    print(f"WROTE {written} | {line_count} lines | {placeholders} placeholders")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Plan, lint, review-track, and merge agentic assemble parts.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Plan parts from cutpoints")
    p_init.add_argument("--csv", required=True, help="merged_word_timestamps.csv")
    p_init.add_argument("--cutpoints", type=int, nargs="*", default=[],
                        help="1-based last line of each part except the final one")
    p_init.add_argument("--workdir", help=f"Default: <csv dir>/{DEFAULT_WORKDIR}")
    p_init.add_argument("--max-line-length", type=float, default=50.0)
    p_init.add_argument("--max-over-pct", type=float, default=12.5)
    p_init.add_argument("--tail-words", type=int, default=DEFAULT_TAIL_WORDS)
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing manifest")
    p_init.set_defaults(func=cmd_init)

    p_lint = sub.add_parser("lint", help="Lint parts and write lint_NN.txt reports")
    p_lint.add_argument("--manifest", required=True)
    group = p_lint.add_mutually_exclusive_group(required=True)
    group.add_argument("--index", type=int, nargs="+")
    group.add_argument("--all", action="store_true", help="All pending and redo parts")
    p_lint.set_defaults(func=cmd_lint)

    p_mark = sub.add_parser("mark", help="Record a review verdict")
    p_mark.add_argument("--manifest", required=True)
    p_mark.add_argument("--index", type=int, required=True)
    p_mark.add_argument("--status", choices=STATUSES, required=True)
    p_mark.add_argument("--note", default="")
    p_mark.set_defaults(func=cmd_mark)

    p_status = sub.add_parser("status", help="Show all parts")
    p_status.add_argument("--manifest", required=True)
    p_status.set_defaults(func=cmd_status)

    p_merge = sub.add_parser("merge", help=f"Write {AXIS_ORIGINAL_FILENAME}")
    p_merge.add_argument("--manifest", required=True)
    p_merge.add_argument("--keep-punct", action="store_true", help="Keep trailing punctuation")
    p_merge.add_argument("--allow-open", action="store_true", help="Placeholder unreviewed parts")
    p_merge.add_argument("--force", action="store_true", help="Overwrite existing output")
    p_merge.set_defaults(func=cmd_merge)

    return parser


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
