---
name: cdgz-aligner
description: >-
  Entry point for re-timing a sentence axis (句轴原文.txt) with the external
  cdgz / Huhu forced-alignment API: slice media on sentence boundaries, align
  each chunk, assemble 句轴原文_aligned.txt. Use when the user mentions aligner,
  aligning, 打轴, forced alignment, cdgz, Huhu, huhu_align, alignment_slicer, or
  assemble_aligned_axis. Not the in-app src/sentence_aligner GUI.
---

# cdgz aligner

All paths are relative to the git root. Read the linked docs only when the step needs them.

> CDGZ is a person, Huhu is his bot instance's name, containes multiple cross-language and multi-modal tools. Here the huhu aligner is used to align the sentence axis with the audio.

## Files

| File | Read when |
| --- | --- |
| `src/cdgz_aligner_integration/README.md` | Overview, config key `api.providers.cdgz` |
| `src/cdgz_aligner_integration/notes-from-runs.md` | Slicing policy, failure/split strategy, past runs |
| `src/cdgz_aligner_integration/api.md` | HTTP contract, error codes (524, `PROVIDER_ERROR`) |
| `src/scripts/alignment_slicer.py` | Slice step (`plan` / `cut` subcommands) |
| `src/cdgz_aligner_integration/huhu_align.py` | Align step (serial submit → poll → download `.srt`) |
| `src/scripts/assemble_aligned_axis.py` | Assemble step |

## Pipeline

Work inside `<transcription_result>/<title>/aligning/`. Pass CJK paths as `FileInfo.FullName`.

```text
python src/scripts/alignment_slicer.py cut -i <句轴原文.txt> --audio <source media> --outdir <aligning> --prefix <title> --execute
python src/cdgz_aligner_integration/huhu_align.py --indir <aligning> --language ja
python src/scripts/assemble_aligned_axis.py --indir <aligning>
```

For Gemini transcription, use the existing MP3/TXT pairs in `aligning/`.
Skip `alignment_slicer.py`; they have no input sentence timestamps. Use the
slice-set prefix reported by the application on both commands:

```text
python src/cdgz_aligner_integration/huhu_align.py --indir <aligning> --prefix <prefix> --language ja
python src/scripts/assemble_aligned_axis.py --indir <aligning> --prefix <prefix>
```

Only align the intended completed slice set. `{c-…}` and other leading tags
are removed before submission and restored after cue/text correspondence is
verified. See [sentence-axis format](../../../doc/sentence-axis-format.md).

## Slicing

Start with the slicer's ~10min defaults. Re-slice only chunks that fail with a length-class error (HTTP 524 on submit, or `PROVIDER_ERROR` dying near ~82%). Step-down flags and the re-slice procedure are under "Slicing policy" in `notes-from-runs.md`.
