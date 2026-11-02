---
name: fast-sentence-cutpoint
description: >-
  Picks the nearest sentence-ending line around each planned ASR cutpoint.
  Use when the user asks for cutpoint, cutpoints, 句子切点, or CUTPOINT_LINE on
  word-level timestamps such as merged_word_timestamps.csv, before a later
  sentence-assembly step.
---

# Fast sentence cutpoint

A later model assembles sentences. This step only needs a real sentence end close to each planned line. It does not need the best break in the window.

## Find the line

1. Planned lines are every `lines_per_segment` (default 3000): 3000, 6000, 9000, and so on, while the line is below the file length.
2. Read ±50 lines around each planned line, matching the program window. Do not read the whole context window.
3. Do not write a script that splits on spaces or punctuation. Read the words.
4. The planned line is usually mid-word. Scan backward and forward for the nearest finished sentence. Take the closer one.
5. The cutpoint line is the last word of that sentence. The following `" "` pause line is not the cutpoint.

A finished sentence is a complete utterance (。！？, or ね / よ / て / んで / かな closing a command or remark) whose next content word starts a new utterance. Do not rank pauses, topic shifts, or speaker changes.

## Reply

For each planned line:

- CUTPOINT_LINE: [line]
- REASON: [one clause: which word, and why it is nearer]
- CONFIDENCE: high

Keep the thinking summary to a few lines.
