#!/usr/bin/env python3
"""Thin Huhu/cdgz alignment client. Token comes from project-root config.yaml only."""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

import requests
import yaml

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.util.axis_line import alignment_lines
from src.util.alignment_slice_set import gemini_spoken_stems, select_slice_prefix
from src.scripts.assemble_aligned_axis import cue_texts_match, parse_srt_cues

SLICE_RE = re.compile(r"^(?P<stem>.+)-ss(?P<ss>\d+(?:\.\d+)?)-t(?P<t>\d+(?:\.\d+)?)$")


def find_config_yaml(start: Optional[Path] = None) -> Path:
    here = (start or Path(__file__)).resolve()
    for parent in [here, *here.parents]:
        candidate = parent / "config.yaml"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("config.yaml not found walking parents")


def load_cdgz(config_path: Path) -> tuple[str, str]:
    cfg = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    block = ((cfg.get("api") or {}).get("providers") or {}).get("cdgz") or {}
    endpoint = str(block.get("endpoint") or "").rstrip("/")
    token = str(block.get("token") or "")
    if not endpoint or not token:
        raise RuntimeError("api.providers.cdgz.endpoint/token missing in config.yaml")
    return endpoint, token


def discover_slices(indir: Path, prefix: str = "") -> list[tuple[Path, Path]]:
    pairs: list[tuple[Path, Path]] = []
    for mp3 in sorted(indir.glob("*.mp3")):
        m = SLICE_RE.match(mp3.stem)
        if not m or (prefix and not mp3.name.startswith(prefix + "-")):
            continue
        txt = mp3.with_suffix(".txt")
        if not txt.is_file():
            print(f"# warn: no txt for {mp3.name}", file=sys.stderr)
            continue
        pairs.append((mp3, txt))
    pairs.sort(key=lambda p: float(SLICE_RE.fullmatch(p[0].stem)["ss"]))
    return pairs


def lyrics_payload(txt_path: Path) -> str:
    """Only spoken lines are sent; timestamps and metadata stay local."""
    lines = [line.text for line in alignment_lines(txt_path.read_text(encoding="utf-8"))]
    return "\n".join(lines) + ("\n" if lines else "")


def job_status(job: dict[str, Any]) -> str:
    return str(job.get("status") or "")


def submit(
    session: requests.Session,
    endpoint: str,
    mp3: Path,
    lyrics: str,
    language: str,
) -> dict[str, Any]:
    with mp3.open("rb") as fh:
        resp = session.post(
            f"{endpoint}/alignment",
            files={"audio": (mp3.name, fh, "audio/mpeg")},
            data={"lyrics": lyrics, "language": language},
            timeout=180,
        )
    if resp.status_code not in {200, 202}:
        raise RuntimeError(f"submit HTTP {resp.status_code}: {resp.text[:500]}")
    body = resp.json()
    job = body.get("job") or body
    job_id = job.get("id")
    if not job_id:
        raise RuntimeError(f"submit missing job id: {body}")
    return job


def poll(session: requests.Session, endpoint: str, job_id: str, interval: float) -> dict[str, Any]:
    while True:
        resp = session.get(f"{endpoint}/jobs/{job_id}", timeout=60)
        resp.raise_for_status()
        job = resp.json().get("job") or resp.json()
        status = job_status(job)
        progress = ((job.get("output") or {}).get("progress") or {})
        percent = progress.get("percent")
        phase = progress.get("phase") or status
        print(f"    {job_id[:8]}… {status} {phase} {percent}%", flush=True)
        if status in {"completed", "failed"}:
            return job
        time.sleep(interval)


def download(session: requests.Session, endpoint: str, job_id: str, kind: str, dest: Path) -> None:
    resp = session.get(f"{endpoint}/jobs/{job_id}/{kind}", timeout=60)
    resp.raise_for_status()
    dest.write_bytes(resp.content)


def align_one(
    session: requests.Session,
    endpoint: str,
    mp3: Path,
    txt: Path,
    language: str,
    interval: float,
    retries: int,
) -> bool:
    lyrics = lyrics_payload(txt)
    if not lyrics.strip():
        print(f"# skip empty lyrics: {txt.name}", file=sys.stderr)
        return False
    srt_out = mp3.with_suffix(".srt")
    lrc_out = mp3.with_suffix(".lrc")
    if srt_out.is_file() and srt_out.stat().st_size > 0:
        if not mp3.name.startswith("gem-") or cue_texts_match(
            parse_srt_cues(srt_out.read_text(encoding="utf-8")), lyrics.splitlines()
        ):
            print(f"# skip existing {srt_out.name}", flush=True)
            return True
        print(f"# realign changed transcript: {txt.name}", flush=True)

    last_error = ""
    for attempt in range(1, retries + 2):
        print(f"# submit {mp3.name} attempt {attempt} lines={lyrics.count(chr(10))}", flush=True)
        try:
            job = submit(session, endpoint, mp3, lyrics, language)
        except (RuntimeError, requests.RequestException) as exc:
            last_error = str(exc)
            print(f"# submit error {mp3.name} {last_error[:400]}", file=sys.stderr)
            if attempt <= retries:
                time.sleep(30)
            continue
        job_id = job["id"]
        print(f"    job={job_id} status={job_status(job)}", flush=True)
        job = poll(session, endpoint, job_id, interval)
        status = job_status(job)
        if status == "completed":
            download(session, endpoint, job_id, "srt", srt_out)
            try:
                download(session, endpoint, job_id, "lrc", lrc_out)
            except Exception as exc:
                print(f"# warn: lrc download failed: {exc}", file=sys.stderr)
            print(f"# wrote {srt_out.name}", flush=True)
            return True
        last_error = str(job.get("error_code") or status)
        detail = ((job.get("output") or {}).get("detail") or "")
        print(f"# failed {mp3.name} {last_error} {detail}", file=sys.stderr)
        if attempt <= retries:
            time.sleep(10)
    return False


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Align sliced mp3+txt pairs via Huhu/cdgz.")
    parser.add_argument("--indir", type=Path, required=True, help="directory of *-ssN-tM.mp3/.txt")
    parser.add_argument("--language", default="ja", choices=("ja", "en", "ja-en", "mixed"))
    parser.add_argument("--prefix", default="", help="Only align this slice set")
    parser.add_argument("--interval", type=float, default=5.0, help="poll seconds")
    parser.add_argument("--rest", type=float, default=30.0, help="pause between chunks")
    parser.add_argument("--retries", type=int, default=1, help="retries after PROVIDER_ERROR")
    args = parser.parse_args(argv)

    indir = args.indir.resolve()
    if not indir.is_dir():
        print(f"Error: not a directory: {indir}", file=sys.stderr)
        return 1

    try:
        prefix = select_slice_prefix(indir, args.prefix)
        expected = gemini_spoken_stems(indir, prefix)
    except (ValueError, KeyError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    pairs = discover_slices(indir, prefix)
    if expected is not None:
        pairs = [(mp3, txt) for mp3, txt in pairs if mp3.stem in expected]
        if not expected:
            print(f"# {prefix}: no spoken lines to align")
            return 0
        if {mp3.stem for mp3, _ in pairs} != expected:
            print(f"Error: incomplete Gemini audio/text pairs for {prefix}", file=sys.stderr)
            return 1
    if not pairs:
        print(f"Error: no *-ss*-t*.mp3+.txt under {indir}", file=sys.stderr)
        return 1

    endpoint, token = load_cdgz(find_config_yaml())
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})

    ok = 0
    failed: list[str] = []
    for i, (mp3, txt) in enumerate(pairs):
        already = mp3.with_suffix(".srt")
        if i and not (already.is_file() and already.stat().st_size > 0):
            time.sleep(args.rest)
        language = "ja-en" if args.language == "mixed" else args.language
        if align_one(session, endpoint, mp3, txt, language, args.interval, args.retries):
            ok += 1
        else:
            failed.append(mp3.name)

    print(f"# done ok={ok}/{len(pairs)} failed={len(failed)}", flush=True)
    for name in failed:
        print(f"# failed: {name}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
