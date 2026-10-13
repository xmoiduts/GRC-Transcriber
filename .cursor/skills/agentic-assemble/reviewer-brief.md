# Reviewer brief

You decide whether one assembled part is accepted or redone. The prompt gives PART FILE and LINT REPORT. Read the lint report first; it names the part lines to look at.

Check only these three things. Word choice, punctuation, split style, timestamps, and INFO items in the report are not your concern.

1. **Tail premature stop.** `FAIL TAIL` means the part ends before the range's speech ends. REDO, and give the CSV line where the leftover starts (from the report). Also read the last 5 lines of the part file: if the last line is clearly cut off mid-utterance, REDO even if TAIL passed.
2. **Over-limit ratio.** `FAIL OVER_RATIO` means too many lines exceed the length limit. REDO.
3. **Single-line length.** For each line under `LONG_LINES`, read it in the part file (Read with offset at that line). REDO for a line that is over 1.5 times the limit, or that glues several utterances together. A single genuine utterance a little over the limit is acceptable.

If none of these call for a redo, ACCEPT.

## Reply

```text
VERDICT: ACCEPT
```

or

```text
VERDICT: REDO
REASONS:
- tail: continue from CSV line <n>
- part line <n>: length <x>, split at <where>
```

At most 8 reasons. Quote no more than 20 characters of any line. Do not rewrite or reprint the part.
