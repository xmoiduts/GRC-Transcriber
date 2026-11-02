# cdgz / Huhu Forced Aligner Integration

> 集成*重叠广州* ( github @CDGZ-ofc ) 的对齐服务API.  
> Integrates *CDGZ* (github @CDGZ-ofc) forced alignment service API.

External **forced-alignment** provider (`api.providers.cdgz` in project-root
`config.yaml`). Upload audio + lyrics → job → download SRT/LRC/TTML.

This is **not** the in-app `src/sentence_aligner` but another standalone aligner that is verified to be working.

| Package | Role |
| --- | --- |
| `cdgz_aligner_integration` (this folder) | Call Huhu/cdgz API; produce/refine sentence-axis timestamps |
| `sentence_aligner` | Load existing `句轴原文.txt` / `句轴译文.txt` for GUI preview, but aligning logic not yet implemented and will be experimental. |

Do **not** fold a future GUI tab into `SentenceAlignerTab`. Prefer a separate
tab that writes artifacts consumed by the rest of the pipeline.

## Related scripts (already in repo)

- `src/scripts/alignment_slicer.py` — cut media on sentence-axis boundaries; emit `*-ss<N:int>-t<M:int>.mp3` + matching `.txt`
  - `ss` and `t` definitions per ffmpeg CLI args
  - Use the ~10min defaults first; re-slice only chunks that fail on length (524 / ~82% `PROVIDER_ERROR`). See "Slicing policy" in [`notes-from-runs.md`](notes-from-runs.md).
- `src/scripts/assemble_aligned_axis.py` — merge existing `*-ss<N:int>-t<M:int>.srt` → `句轴原文_aligned.txt` (`global = local + ss`)
- Ad-hoc client used in field runs: `aligning/huhu_align.py` under a transcription result (loads token from `config.yaml`; not a full product module)

## Docs in this folder

- [`api.md`](api.md) — HTTP contract (auth, paths, multipart fields, errors)
- [`notes-from-runs.md`](notes-from-runs.md) — throughput, failures, split strategy (2026-08-03 and 2026-09-24 field runs)

## Config

```yaml
# config.yaml
api:
  providers:
    cdgz:
      endpoint: https://hostname.domain.tld/api/v1   # API base (includes /api/v1)
      token: <Bearer key>                     # never hardcode in scripts/docs
```

Credentials stay in `config.yaml` only.
