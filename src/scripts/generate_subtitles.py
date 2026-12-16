import os
import re
from typing import Optional

if __package__ in (None, ""):
    from pathlib import Path
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.util.axis_line import UNKNOWN_SPEAKER, original_axis_path, parse_axis_line


def sec_to_srt(seconds):
    """Convert seconds to SRT timestamp format HH:MM:SS,mmm"""
    seconds = float(seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms >= 1000:
        s += 1
        ms = 0
    if s >= 60:
        m += 1
        s = 0
    if m >= 60:
        h += 1
        m = 0
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def parse_line(line):
    """Parse a line to extract start time, end time (optional), and text.
    Returns dict {'start': float, 'end': float|None, 'text': str} or None.
    """
    row = parse_axis_line(line.lstrip("\ufeff"))
    if row.start is None:
        return None
    return {'start': row.start, 'end': row.end, 'text': row.text,
            'tags': row.tags, 'speaker': row.speaker}


def _read_entries(lines, *, require_end=False):
    speaker = None
    for line in lines:
        row = parse_line(line)
        if row is None or (require_end and row['end'] is None):
            continue
        speaker = row['speaker'] or speaker
        row['active_speaker'] = speaker
        yield row


def check_monotonicity(entries: list) -> list:
    """Check that timestamp entries have non-decreasing start times.

    Returns a list of violation dicts:
        {index, expected_min_start, actual_start, text}
    """
    violations = []
    for i in range(1, len(entries)):
        if entries[i]['start'] < entries[i - 1]['start']:
            violations.append({
                'index': i,
                'expected_min_start': entries[i - 1]['start'],
                'actual_start': entries[i]['start'],
                'text': entries[i]['text'],
            })
    return violations


def generate_subtitles(orig_path, trans_path, output_path) -> Optional[dict]:
    """Generate one bilingual SRT per speaker from original and translation files.

    Speaker tags are inherited by following lines and kept verbatim, so
    spelling variants get separate files (see `speaker_output_path`).
    Returns a result dict on success::

        {
            'num_entries': int,
            'outputs': dict[speaker | None, path],
            'monotonicity_warnings': list[dict],
            'orphan_merges': list[dict],
            'unmatched_originals': int,
        }

    Returns None when input files are missing.
    """
    if not os.path.exists(orig_path) or not os.path.exists(trans_path):
        print(f"Error: Input files not found. Expected {orig_path} and {trans_path}")
        return None

    with open(trans_path, 'r', encoding='utf-8') as f_trans, \
         open(orig_path, 'r', encoding='utf-8') as f_orig:
        lines_trans = f_trans.readlines()
        lines_orig = f_orig.readlines()

    trans_entries = list(_read_entries(lines_trans))
    orig_entries = list(_read_entries(lines_orig, require_end=True))

    monotonicity_warnings = check_monotonicity(trans_entries)

    # --- Matching loop with orphan-merge ---------------------------------
    # "宁可错位不要缺失": when a translation entry cannot find a matching
    # original, merge its text into the most recently matched subtitle
    # rather than discarding it.

    tolerance = 0.1  # seconds
    trans_idx = 0
    n_trans = len(trans_entries)

    # Each element: {'start', 'end', 'text_orig', 'text_trans'}
    subtitle_records: list[dict] = []
    orphan_merges: list[dict] = []
    unmatched_originals = 0
    # Orphan translations that arrive before any original record exists
    # are stashed here and prepended to the first record.
    deferred_orphan_texts: list[str] = []

    for orig in orig_entries:
        start = orig['start']
        end = orig['end']
        text_orig = orig['text']

        # Collect orphan translations whose start time is before this
        # original (outside tolerance).  Merge them upward into the
        # previous subtitle record instead of discarding.
        while trans_idx < n_trans and trans_entries[trans_idx]['start'] < start - tolerance:
            orphan = trans_entries[trans_idx]
            if subtitle_records:
                prev = subtitle_records[-1]
                prev['text_trans'] += " " + orphan['text']
                orphan_merges.append({
                    'trans_index': trans_idx,
                    'trans_start': orphan['start'],
                    'merged_into_orig_start': prev['start'],
                    'text': orphan['text'],
                })
            else:
                deferred_orphan_texts.append(orphan['text'])
                orphan_merges.append({
                    'trans_index': trans_idx,
                    'trans_start': orphan['start'],
                    'merged_into_orig_start': start,
                    'text': orphan['text'],
                })
            trans_idx += 1

        text_trans = ""
        speaker = orig['active_speaker']
        if trans_idx < n_trans:
            t_entry = trans_entries[trans_idx]
            if abs(t_entry['start'] - start) <= tolerance:
                text_trans = t_entry['text']
                speaker = speaker or t_entry['active_speaker']
                trans_idx += 1
            else:
                unmatched_originals += 1
        else:
            unmatched_originals += 1

        if deferred_orphan_texts:
            prefix = " ".join(deferred_orphan_texts)
            text_trans = (prefix + " " + text_trans) if text_trans else prefix
            deferred_orphan_texts.clear()

        if not text_trans:
            text_trans = "-"

        subtitle_records.append({
            'start': start,
            'end': end,
            'text_orig': text_orig,
            'text_trans': text_trans,
            'speaker': speaker,
        })

    # Remaining translation entries after the last original: merge upward
    while trans_idx < n_trans:
        orphan = trans_entries[trans_idx]
        if subtitle_records:
            prev = subtitle_records[-1]
            prev['text_trans'] += " " + orphan['text']
            orphan_merges.append({
                'trans_index': trans_idx,
                'trans_start': orphan['start'],
                'merged_into_orig_start': prev['start'],
                'text': orphan['text'],
            })
        trans_idx += 1

    # --- Build one SRT per speaker ----------------------------------------
    by_speaker: dict[str | None, list[dict]] = {}
    for rec in subtitle_records:
        by_speaker.setdefault(rec['speaker'], []).append(rec)
    if len(by_speaker) > 1 and None in by_speaker:
        by_speaker.setdefault(UNKNOWN_SPEAKER, []).extend(by_speaker.pop(None))
        by_speaker[UNKNOWN_SPEAKER].sort(key=lambda rec: rec['start'])

    outputs: dict[str | None, str] = {}
    for speaker, records in by_speaker.items():
        path = speaker_output_path(output_path, speaker)
        with open(path, 'w', encoding='utf-8') as f_out:
            f_out.writelines(
                f"{counter}\n{sec_to_srt(rec['start'])} --> {sec_to_srt(rec['end'])}\n"
                f"{rec['text_trans']}\n{rec['text_orig']}\n\n"
                for counter, rec in enumerate(records, 1)
            )
        outputs[speaker] = path
        print(f"Generated subtitles at: {path} with {len(records)} entries.")

    return {
        'num_entries': len(subtitle_records),
        'outputs': outputs,
        'monotonicity_warnings': monotonicity_warnings,
        'orphan_merges': orphan_merges,
        'unmatched_originals': unmatched_originals,
    }


def speaker_output_path(output_path, speaker: str | None) -> str:
    """`a.srt` -> `a.<speaker>.srt`; untagged legacy axes keep `a.srt`."""
    if speaker is None:
        return str(output_path)
    root, ext = os.path.splitext(str(output_path))
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", speaker).rstrip(". ")
    return f"{root}.{safe or '_'}{ext}"


if __name__ == "__main__":
    import sys
    directory = sys.argv[1] if len(sys.argv) > 1 else "."
    generate_subtitles(
        original_axis_path(directory),
        os.path.join(directory, "句轴译文.txt"),
        os.path.join(directory, "subtitles-bilang.srt"),
    )
