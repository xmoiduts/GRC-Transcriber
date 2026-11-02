# Field notes — 2026-08-03（ほの暮しの庭 / 悠然生活之庭）

Notes from the first sustained cdgz/Huhu alignment pass on a ~2.5h stream,
using sliced `aligning/悠然生活之庭-*-ss*-t*.{mp3,txt}` chunks.

## Pipeline used

1. **Slice** — `alignment_slicer.py` on `句轴原文.txt` + source `.opus`  
   → `*-ssN-tM.mp3` + plain-text `.txt` + manifests.
2. **Align** — serial `POST /alignment` per chunk, poll, download `.srt` only  
   (LRC optional). ~30s rest between chunks in later batches.
3. **Assemble** — `assemble_aligned_axis.py --indir aligning`  
   → parent-dir `句轴原文_aligned.txt` (`global = local_srt + ss`).
4. **Concat plan** (manual CSV, not executed by API) — leaf SRTs in time order;
   `status=missing` rows left for failed leaves; overlaps kept (e.g. 15 / 15b).

Failed chunks: **no `.srt` on disk** → assemble skips them automatically.

## Throughput (wall clock includes upload + poll + download)

Rough **audio_duration / wall_time ≈ 5×–7×** realtime for ~8–9MB / ~500s chunks.

| Chunk | Audio | Wall | Ratio | Result |
| --- | ---: | ---: | ---: | --- |
| 1 | ~522s | ~74s | ~7× | ok |
| 2 | 540s | 89.6s | 6.03× | ok |
| 3 (whole) | 489s | — | — | **PROVIDER_ERROR** (×3 retries, ~82%) |
| 4 | 508s | 82.1s | 6.19× | ok |
| 5–8 | 510–537s | 73–95s | 5.5–7.0× | all ok |
| 9–13 | 484–553s | 72–96s | 5.7–7.0× | all ok |
| 14–18 | 203–590s | 34–86s | 4.9–6.9× | all ok |
| 15b (gap fill) | 444s | ~97s | ~4.6× | ok |

Submit alone often **~10s** for ~8MB mp3; download SRT **≪1s**.

## Failure / split strategy (segment 3)

Whole `3-ss1151-t489` and parent `3-1-ss1151-t200` failed upstream.

Successful decomposition:

```text
3
├── 3-1  (failed as a whole)
│   ├── 3-1-1  ok
│   ├── 3-1-2  FAILED (PROVIDER_ERROR)
│   └── 3-1-3  ok
├── 3-2  ok
└── 3-3  ok
```

**3-1-2** (~70s, axis ~1196–1255) still failed after split. Lyric quality issues
suspected (forced align is brittle when text ≠ audio):

- `诉讼` repeated — almost certainly mishearing of **`素性`**
- garbled `…な人申します`
- odd `七日ね` (maybe `んだよね` / similar)

If treating as 素性, CN gloss used in discussion:

- `あの…ナナヒは自分の素性とか` → 那个……Nanahi 对自己的来历什么的……
- `素性とか` → 来历什么的

> comment: debug shows the single-line `...` subtitle text line crashes the aligner, CDGZ will fix this.

## Gap segment 15b

Original slice plan jumped ~7682 → ~8122 (no speech lines in old axis).  
After axis fill: cut `15b-ss7677-t444`, align ok, inserted into concat plan
between 15 and 16. Slight media/text overlap with end of 15 — assemble keeps both.

## Operational habits that worked

- Serial jobs; short rest between chunks (30s) when batching.
- Prefer **leaf** SRTs after splits; do not re-submit failed parents once leaves exist.
- Language always `ja` for this title.
- Keep secrets only in `config.yaml`; clients walk parents to find it.
- Progress UI often sticks at 22% then jumps — not a local hang by itself.

## Open / follow-ups

- Productize client under this package or keep thin scripts in `src/scripts/`.
- Separate GUI tab (not inside Sentence Aligner) if/when needed.
- Retry or re-slice **3-1-2** after lyric fix; then re-run assemble.
- Optional: wire concat CSV as assemble input (`--from-concat`) — not implemented.

# Limitation:
hard limit <600s media length, exceeding = crash on 82% progress.

# Slicing policy (current)

Start with the ~10min plan: `alignment_slicer.py` defaults (`--max-t 600 --target-t 500 --min-t 380`). Do not pre-slice to 3min.

Split further only for chunks that fail with a length-class error:

- `POST /alignment` returns HTTP 524 (no 202 / `job.id` within Cloudflare's 120s), or another size/length rejection such as 413.
- Job `failed` with `PROVIDER_ERROR` dying around ~82% after a long `aligning` plateau, still failing after the client's retry.

Only the failed chunk is re-sliced; finished `.srt` stay. Step down one rung at a time:

| Rung | Flags |
| --- | --- |
| 1 (default) | `--max-t 600 --target-t 500 --min-t 380` |
| 2 | `--max-t 300 --target-t 240 --min-t 150` |
| 3 | `--max-t 180 --target-t 140 --min-t 90` |

To re-slice one chunk, either split its row in the plan CSV (`start,end` sentence timestamps) into rows on sentence boundaries and `cut --plan`, or run the slicer with the next rung's flags into a scratch dir and copy in only the leaves covering the failed range. Move the failed parent `.mp3`/`.txt` out of `aligning/` so the client does not resubmit it. A leaf that still fails at rung 3 is usually lyric ≠ audio, not length (see 3-1-2 above).

# Field notes — 2026-09-24（花降る日々、 / 花降るラジオ）

~2130s source mp3, axis `花降-句轴原文.txt` (869 sentences). Same three-step pipeline as 2026-08-03. Client is `src/cdgz_aligner_integration/huhu_align.py`. Token stays in project-root `config.yaml` (`api.providers.cdgz`); Bearer only, no Cookie or CSRF.

## What finished

On this run every ~500s slice hit 524, so the whole axis was re-sliced to 3min. Under the current policy above this is rung 3, applied only to chunks that fail. Flags that cleared Cloudflare and the aligner here:

```text
--max-t 180 --target-t 140 --min-t 90
```

16 chunks, about 1.5–2.7MB and 95–178s each. `huhu_align.py --language ja --interval 5 --rest 30 --retries 1` → `ok=16/16`. Assemble wrote parent-dir `句轴原文_aligned.txt`, 869 lines.

`language=ja` is still correct for this title. The live contract's mixed code is `ja-en`. The client's `mixed` choice is stale.

## 202 never arrives (Cloudflare 524)

`POST /alignment` must return 202 and `job.id` within Cloudflare's 120s proxy read timeout. The poll and the SRT download are separate short GETs. They were not the timeout.

| Slice | Size | Audio | Time to 202 | Job row |
| --- | ---: | ---: | --- | --- |
| early attempts | ~8MB | ~500s | none (HTTP 524) | absent |
| working set | ~2MB | 95–178s | ~40s | created, then `aligning` |

Uplink measured at 16 Mbps is about 2 MB/s, so an 8MB file is ~4s of transfer. The missing time is on the origin before it writes the job. It grows with audio duration, not with byte size. Backend noted as a single DGX Spark. In the 2026-08-03 run, submit of ~8MB often returned in ~10s and alignment ran afterward. On this run the accept path itself was already ~40s for a 2MB slice, and a 500s slice did not return before 120s.

A 524 therefore leaves nothing to poll, download, or cancel. `POST /jobs/{id}/cancel` only applies after a `job.id` exists.

`huhu_align.py` still submits one chunk, polls until `completed` / `failed`, downloads, rests 30s, then submits the next. The API allows submitting every chunk first and downloading later, but each POST still has to return 202 inside 120s.

Vendor API doc (updated in `api.md`) has no resumable or `Content-Range` upload. `source_url` keeps the POST small, but these slices are local files with no public URL, and skipping the upload does not remove the Spark work that happens before 202.

Progress stuck at `aligning 22%` then jumping to completed is normal, same as 2026-08-03.

## Other habits confirmed

- Existing non-empty `.srt` is skipped, so a re-run continues.
- A line whose text is only `.`, `..`, `...`, or `…` crashes the aligner. The client drops those lines. A stray markdown fence in the axis is not a sentence and is ignored by the slicer.
- Lyric ≠ audio still fails upstream. Split to leaf slices; do not resubmit a failed parent once leaves exist.
- On Windows, pass CJK paths as `FileInfo.FullName`. Do not `cd` into those directories.