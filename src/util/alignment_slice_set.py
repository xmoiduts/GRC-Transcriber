"""Select one Gemini slice set without mixing it with legacy alignment leaves."""

import json
from pathlib import Path


def select_slice_prefix(directory: Path, prefix: str = "") -> str:
    manifests = list(directory.glob("gem-*.run.json"))
    if not prefix and manifests:
        if len(manifests) != 1:
            raise ValueError("Multiple Gemini slice sets; choose the --prefix shown by Transcription New")
        prefix = manifests[0].name.removesuffix(".run.json")
        if any(not clip.name.startswith(prefix + "-") for clip in directory.glob("*.mp3")):
            raise ValueError("Gemini and other slice sets coexist; specify --prefix to choose one")
    if prefix and any(ch in prefix for ch in "/\\"):
        raise ValueError("Slice prefix must be a filename prefix")
    return prefix


def gemini_spoken_stems(directory: Path, prefix: str) -> set[str] | None:
    manifest = directory / f"{prefix}.run.json"
    if prefix.startswith("gem-") and manifest.is_file():
        state = json.loads(manifest.read_text(encoding="utf-8"))
        if state["pending"]:
            raise ValueError(f"{prefix}: slices still need transcription: {', '.join(state['pending'])}")
        stems = set(state["spoken"])
        for stem in stems:
            if not stem.startswith(prefix + "-") or Path(stem).name != stem:
                raise ValueError(f"{prefix}: invalid slice-set entry")
            for suffix in (".mp3", ".txt"):
                artifact = directory / (stem + suffix)
                if not artifact.is_file() or not artifact.stat().st_size:
                    raise ValueError(f"{prefix}: missing {artifact.name}")
        return stems
    return None
