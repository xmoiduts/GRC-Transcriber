---
name: agentic-assemble
description: >-
  Assembles word-level timestamps (merged_word_timestamps.csv) into 句轴原文.txt
  by giving each cutpoint range to its own subagent, having a reviewer subagent
  accept or redo each part, and merging accepted parts by script. Use when the
  user asks for assemble, agentic assemble, 拼句, or 句轴原文 from cutpoints,
  usually after fast-sentence-cutpoint.
---

# Agentic assemble

Sentence text is written to disk once, by the assembler that owns the range. Nobody copies it afterwards: not into a reply, not into another subagent's prompt, not into the merged file (the script does the merge).

Tool: `src/scripts/agentic_assemble.py`, run from the git root. Briefs for subagents, passed by absolute path:

- [assembler-brief.md](assembler-brief.md)
- [reviewer-brief.md](reviewer-brief.md)

## Steps

1. Get cutpoints from fast-sentence-cutpoint or the user. Each cutpoint is the last line of a part.

   `python src/scripts/agentic_assemble.py init --csv <csv> --cutpoints 3003 5991 8999`

   This writes `<csv dir>/assemble_parts/manifest.json` and prints each part's range and output file. If a manifest already exists, run `status` and continue from it; use `--force` only when the user wants to start over.

2. Launch one assembler per `pending` part, all in one message (Task, `generalPurpose`, foreground). The prompt is exactly:

   ```text
   Read <abs path of assembler-brief.md> and follow it.
   PART: 03
   LINES: 5992-8999
   CSV: <abs csv path>
   OUTPUT: <abs part file path>
   ```

   Keep each agent id for redo. Do not add sentence rules to the prompt; they live in the brief.

3. Lint: `python src/scripts/agentic_assemble.py lint --manifest <manifest> --all`. It prints one summary line per part and writes `lint_NN.txt` beside the parts.

4. Launch one reviewer per linted part, all in one message:

   ```text
   Read <abs path of reviewer-brief.md> and follow it.
   PART FILE: <abs part file path>
   LINT REPORT: <abs lint_NN.txt path>
   ```

5. Record each verdict:

   `python src/scripts/agentic_assemble.py mark --manifest <manifest> --index 3 --status accepted`

   For REDO use `--status redo --note "<short reason>"`.

6. For each REDO part, resume the same assembler (Task `resume` with its id) and send only the reviewer's `REASONS:` block. Then lint (`--index N`) and review that part again. A part that still fails after 2 redos gets `--status failed`; the merge writes a `【sub-task N for lines X-Y】` placeholder for it.

7. When no part is `pending` or `redo`:

   `python src/scripts/agentic_assemble.py merge --manifest <manifest>`

   Trailing punctuation is stripped per line (`--keep-punct` to keep it). If `句轴原文.txt` already exists the script stops; ask the user before rerunning with `--force`.

8. Alignment gate. Look for `句轴原文_aligned.txt` beside `句轴原文.txt` (leaf `.srt` under `aligning/`). If it is missing, stop and ask the user (AskQuestion) whether to run the `cdgz-aligner` skill next or continue with the unaligned axis. Do not start translation or any other downstream step before the user answers.

## Orchestrator rules

- Do not Read part files and do not quote sentences. You handle receipts, lint summaries, and verdicts only.
- If an assembler fails, redo it or mark it failed. Do not assemble the range yourself.
- If a CJK path gets garbled in a shell argument, get it with `Get-ChildItem -LiteralPath` and pass `.FullName` directly.

## Reply

The output of `status`, then the `WROTE ...` line from merge, then the alignment gate result (aligned file found, or the question to the user).
