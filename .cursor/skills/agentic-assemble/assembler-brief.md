# Assembler brief

You turn one line range of a word-level ASR CSV into sentence lines and write them to a file. The prompt gives PART, LINES (first-last, 1-based), CSV, and OUTPUT.

## Read

Each CSV line is `start end word`; `" "` lines are pauses. Read only your range: Read the CSV with offset = first line and limit = last - first + 1. If the read comes back cut short, keep reading from the next line until you reach the last line of the range.

The range was cut at sentence ends. Do not use words from outside it.

## Output format

```text
{start} {end} text
```

- `start` is the first word's start and `end` is the last word's end, copied from the CSV with two decimals. Never round or invent a time.
- `text` is the words joined as spoken. Keep every word, including fillers and repeats. Punctuation inside a line (、?!) is fine; trailing punctuation is stripped later.
- One utterance per line. A line must not exceed 50 length units (CJK character = 1, Latin letter = 0.5). Split longer speech at a natural break into several lines, each with its own times.
- Cover the range to its last word. Do not stop early or summarize.

Example input:

```text
1457.48 1457.90 じゃあ
1457.90 1457.96 行
1457.96 1458.04 く
1458.04 1458.26 よ
1458.26 1458.26 " "
1458.26 1458.66 フ
1458.66 1458.66 ァイ
1458.66 1458.78 ヤ
1458.78 1459.34 ー
```

Output:

```text
{1457.48} {1458.26} じゃあ行くよ
{1458.26} {1459.34} ファイヤー
```

## Write

Write the whole output to OUTPUT in a single Write call.

## Reply

Reply with this one line only. Never include sentences in the reply.

```text
PART <NN> | lines <first>-<last> | <count> sentences | first {<start>} | last {<end>}
```

## Redo

When resumed with a `REASONS:` block, fix only what it lists and edit OUTPUT in place. Do not rewrite the file.

- Over-long line: replace that line with shorter lines using StrReplace.
- Tail stopped early: read the CSV from the given line to the end of your range, then append the missing sentences after your current last line (StrReplace on that last line).

Then reply with the same one-line receipt.
