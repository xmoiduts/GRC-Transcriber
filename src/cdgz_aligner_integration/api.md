# Huhu / cdgz Alignment API

Base URL = `config.yaml` → `api.providers.cdgz.endpoint`  
(typically `https://huhu.cdgz.top/api/v1`).

Contract below matches the Huhu AI API doc supplied 2026-09-24. Field observations from this repo (202 response body, progress phases, Cloudflare 524) are marked as such; the vendor doc does not describe them.

## Auth

Server scripts use Bearer token only. Do not also send a browser Cookie or CSRF token.

```http
Authorization: Bearer <token>
Accept: application/json
```

## Pagination

List endpoints use `page` + `page_size` (max **30** per page).  
Response shape: `{ "items": [...], "pagination": { page, page_size, total, total_pages } }`.

## Endpoints

Alignment is the path this package uses. Other features are listed so the contract stays complete.

| Method | Path | Permission | Purpose |
| --- | --- | --- | --- |
| GET | `/capabilities/{feature_code}` | valid API key | Permission and quota; does not create a job |
| GET | `/jobs` | that job's capability | List own jobs |
| GET | `/jobs/{job_id}` | that job's capability | Poll one job |
| POST | `/alignment` | `alignment` | Submit audio file or direct URL plus lyrics |
| POST | `/jobs/{job_id}/cancel` | alignment / image | Cancel an in-progress job |
| GET | `/jobs/{job_id}/lrc` | `alignment` | Download LRC |
| GET | `/jobs/{job_id}/srt` | `alignment` | Download SRT |
| GET | `/jobs/{job_id}/ttml` | that job's capability | Download alignment or furigana TTML |
| GET | `/ttml-furigana/engines` | `ttml_furigana` | OpenJTalk engine status |
| POST | `/ttml-furigana` | `ttml_furigana` | Japanese furigana TTML |
| POST | `/tts` | tts + model | Synthesize WAV (`application/json`) |
| GET | `/jobs/{job_id}/audio` | tts + model | Download own WAV |
| POST | `/images` | image + model | Text-to-image or image-to-image |
| GET | `/jobs/{job_id}/image` | `image` | Download own PNG |
| GET | `/conversations` | chat + model | List own conversations |

There is no resumable, chunked, or `Content-Range` upload in this contract. Alignment audio is one `multipart/form-data` request, or a `source_url` instead of a file.

## Capability and quota

`GET /capabilities/{feature_code}` only reads status. It does not create a job or spend quota. Example: `/capabilities/alignment`.

Read `permission.available` first.

- `true`: this credential may call the feature.
- `false`: use `permission.reason`.

Known feature codes return `200` whether or not the feature is available. An unknown `feature_code` returns `404`. An API key that does not include the feature returns reason `api_key_scope_denied` and `quota: null`.

| reason | Meaning |
| --- | --- |
| `account_inactive` | Account disabled |
| `api_key_scope_denied` | API key does not include this feature |
| `membership_inactive` | Membership inactive or expired |
| `capability_disabled` | Platform has disabled the feature |
| `not_granted` | Account was not granted the feature |
| `maintenance` | Feature is in maintenance |

`quota.periods.cycle` is the current rolling seven-day window. `quota.periods.lifetime` is the lifetime window. `limited=false` means that window is uncapped.

| Field | Meaning |
| --- | --- |
| `used` | Settled usage |
| `pending` | Valid reservation not yet settled |
| `limit` | Cap for this window |
| `remaining` | Available after used and pending |

`limit` or `remaining` equal to `null` means that metric is uncapped. The vendor example meters alignment in `requests`.

## Submit alignment

`Content-Type: multipart/form-data`.

Provide exactly one of `audio` or `source_url`. `lyrics` and `language` are the same in both modes.

| Field | Required | Notes |
| --- | --- | --- |
| `audio` | one of audio / source_url | file upload |
| `source_url` | one of audio / source_url | public HTTP(S) audio URL, or a NetEase song page / mobile share page / `163cn.tv/<token>` short link |
| `lyrics` | yes | plain lyric lines |
| `language` | no | see below; default `ja`. **No `auto`.** |

`language` values:

| Value | Meaning |
| --- | --- |
| `ja` | Japanese (default) |
| `en` | English |
| `ja-en` | Japanese–English mix |
| `zh-hans-cn` | Chinese |
| `zh-hans-cn-en` | Chinese–English mix |
| `ko` | Korean |
| `ko-en` | Korean–English mix |

`language=en` rejects lyrics that contain CJK and returns `422`. Use a matching language, or remove the CJK.

NetEase page paths accepted on `source_url`: `/song?id=`, `/m/song?id=`, `/#/song?id=`, `/#/m/song?id=`, `/#/wiki/song?songId=`.

The local client still advertises `mixed`. This contract uses `ja-en` instead.

### File upload

```bash
curl -X POST "$BASE/alignment" \
  -H "Authorization: Bearer $TOKEN" \
  -F "audio=@chunk.mp3" \
  -F "lyrics=<chunk.txt" \
  -F "language=ja"
```

### Direct URL

```bash
curl -X POST "$BASE/alignment" \
  -H "Authorization: Bearer $TOKEN" \
  -F "source_url=https://example.invalid/audio.mp3" \
  -F "lyrics=<chunk.txt" \
  -F "language=ja"
```

### Accept response (field observation)

The vendor doc does not print this body. Runs against this API returned HTTP **202**:

```json
{
  "job": {
    "id": "JOB_UUID",
    "feature_code": "alignment",
    "status": "queued",
    "input": {
      "audio_filename": "...mp3",
      "language": "ja",
      "lyric_line_count": 146,
      "source_type": "upload"
    },
    "output": { "progress": { "percent": 0, "phase": "queued" } }
  },
  "status_url": "/api/v1/jobs/JOB_UUID"
}
```

`job.id` is the handle for poll, cancel, and download. The submit connection does not have to stay open until alignment finishes.

### Poll until terminal

`GET $BASE/jobs/{job_id}` → read `status` / `output.progress`.

Observed phases: `queued` → `transcoding` → `aligning` → `completed` | `failed`. Progress often sits at 22% during `aligning`, then jumps.

On success, `output` includes relative URLs:

- `lrc_url`, `srt_url`, `ttml_url`
- `alignment_mode` example: `japanese-dual-ctc-viterbi`

### Download

```bash
curl "$BASE/jobs/$JOB_ID/srt" \
  -H "Authorization: Bearer $TOKEN" \
  -o chunk.srt
```

LRC and TTML use the same pattern with `/lrc` and `/ttml`.

### Cancel

`POST /jobs/{job_id}/cancel` cancels an in-progress alignment (or image) job owned by this API key. Cancelling again returns the current `cancelled` status. A completed or failed job returns `409`. Cancel releases that job's unsettled quota reservation.

## Other features (not used by the aligner client)

- **Images.** `multipart/form-data`. `mode` is `txt2img` or `img2img`. Image-to-image adds an `image` file (PNG, JPEG, or WebP, max 10 MiB). `width` and `height` are the same value: 512, 768, or 1024. Optional `prompt_mode` (`natural`, `raw`), `seed`; image-to-image also `denoise` (0.2–0.85) and `fit` (`contain`, `cover`).
- **TTS.** `application/json`: `speaker`, `text`, optional `top_k`, `temperature`, optional `model_id` (otherwise the first authorized TTS model).
- **Furigana.** `GET /ttml-furigana/engines`, then `POST /ttml-furigana` with `ttml` (TTML or XML, max 16 MiB) and `engine=openjtalk`. Success is the TTML body; `X-Job-Id` is the job id. Missing components return `503` with `detail.code` = `TTML_FURIGANA_DEPENDENCY_MISSING`.

## Errors

```json
{ "detail": "Authentication is required" }
```

Field-run provider failure (job body):

```json
{
  "status": "failed",
  "error_code": "PROVIDER_ERROR",
  "output": {
    "detail": "打轴服务处理请求时发生错误。",
    "stage": "provider",
    "progress": { "percent": 100, "phase": "failed" }
  }
}
```

Often dies around progress **~82%** after a long `aligning` plateau. Splitting the chunk or fixing lyrics may help. Audio longer than 600 seconds has failed this way.

Cloudflare **524** on `POST /alignment` means the origin did not finish that HTTP response within the 120-second proxy read timeout. When that happens, `GET /jobs` has shown no new job, so there is no id to poll or cancel. Short uploads (about 2MB) have returned 202 in well under 120 seconds. A `source_url` submit sends no audio bytes on the POST; that is the only documented way to keep the submit request small without slicing the file first. Resumable upload is not part of this contract.

## Client sketch

`src/cdgz_aligner_integration/huhu_align.py`:

1. Load `endpoint` + `token` from project-root `config.yaml` (`api.providers.cdgz`).
2. `POST /alignment` with mp3 + txt + `language=ja`, and wait for 202 on that same call.
3. Poll `GET /jobs/{id}` every ~5s until `completed` / `failed`.
4. `GET /jobs/{id}/srt` → write next to the chunk as `*-ssN-tM.srt`.
5. Only then submit the next chunk (~30s rest).

The API allows submitting every chunk first and downloading later, as long as each POST returns a `job.id` before Cloudflare's 120-second cutoff. The current client does not do that.
