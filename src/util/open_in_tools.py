"""Configurable 'Open In' external tool resolution, probing, usage tracking, and launching."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml


@dataclass
class OpenInTool:
    """Configuration and runtime probe state for a single 'Open In' tool."""

    name: str
    command: str
    args: List[str] = field(default_factory=list)
    terminal: bool = False
    check: Optional[str] = None
    available: bool = False
    resolved_path: Optional[str] = None

    @property
    def probe_target(self) -> str:
        return self.check or self.command


@dataclass(frozen=True)
class LaunchSpec:
    """Resolved subprocess invocation parameters for launching a tool."""

    argv: List[str]
    cwd: str
    creationflags: int = 0


def _tokenize_args_string(raw: str) -> List[str]:
    """Split a string argument suffix while preserving Windows backslashes."""
    stripped = raw.strip()
    if not stripped:
        return []
    tokens = shlex.split(stripped, posix=False)
    cleaned: List[str] = []
    for token in tokens:
        if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
            cleaned.append(token[1:-1])
        else:
            cleaned.append(token)
    return cleaned


def load_open_in_tools(config: Optional[Dict[str, Any]]) -> List[OpenInTool]:
    """Parse ``open_in`` (or ``open-in``) entries from a loaded config mapping.

    When the section is omitted or empty, returns an empty list because the
    built-in 'Open Result Dir' button already serves as the default opener.
    Malformed entries are skipped safely.
    """
    if not isinstance(config, dict):
        return []

    raw_entries = config.get("open_in")
    if raw_entries is None:
        raw_entries = config.get("open-in")
    if not isinstance(raw_entries, list):
        return []

    tools: List[OpenInTool] = []
    for item in raw_entries:
        if not isinstance(item, dict):
            continue

        raw_name = item.get("name") or item.get("display-name") or item.get("display_name")
        raw_command = item.get("command")
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue
        if not isinstance(raw_command, str) or not raw_command.strip():
            continue

        terminal = bool(item.get("terminal", False))

        raw_check = item.get("check")
        check = raw_check.strip() if isinstance(raw_check, str) and raw_check.strip() else None

        if "args" not in item or item.get("args") is None:
            # For terminal=True, cwd=result_dir sets the new console's working
            # directory directly, so passing '.' is unnecessary and can confuse
            # CLI agents (e.g. Codex / Claude Code) that treat positional args as prompts.
            args: List[str] = [] if terminal else ["."]
        else:
            raw_args = item.get("args")
            if isinstance(raw_args, (list, tuple)):
                args = [str(token) for token in raw_args]
            elif isinstance(raw_args, str):
                args = _tokenize_args_string(raw_args)
            else:
                args = [] if terminal else ["."]

        tools.append(
            OpenInTool(
                name=raw_name.strip(),
                command=raw_command.strip(),
                args=args,
                terminal=terminal,
                check=check,
            )
        )

    return tools


def resolve_executable(target: str) -> Optional[str]:
    """Resolve an executable name (via PATH) or explicit file path."""
    if not isinstance(target, str) or not target.strip():
        return None

    expanded = os.path.expanduser(os.path.expandvars(target.strip()))
    if not expanded:
        return None

    has_path_sep = (
        os.path.isabs(expanded)
        or os.sep in expanded
        or (os.altsep is not None and os.altsep in expanded)
    )
    if has_path_sep and os.path.isfile(expanded):
        return os.path.abspath(expanded)

    return shutil.which(expanded)


def probe_open_in_tools(
    tools: Sequence[OpenInTool],
) -> Tuple[List[OpenInTool], List[OpenInTool]]:
    """Probe each configured tool and partition into ``(available, undetected)``."""
    available: List[OpenInTool] = []
    undetected: List[OpenInTool] = []

    for tool in tools:
        resolved_cmd = resolve_executable(tool.command)
        if tool.check:
            resolved_check = resolve_executable(tool.check)
            is_available = bool(resolved_cmd and resolved_check)
        else:
            is_available = bool(resolved_cmd)

        tool.available = is_available
        tool.resolved_path = resolved_cmd

        if is_available:
            available.append(tool)
        else:
            undetected.append(tool)

    return available, undetected


def expand_args(args: Sequence[str], result_dir: str) -> List[str]:
    """Substitute ``{dir}`` and ``{workspace}`` templates per argument token."""
    return [
        token.replace("{dir}", result_dir).replace("{workspace}", result_dir)
        for token in args
    ]


def build_launch_spec(
    tool: OpenInTool,
    result_dir: str,
    platform: Optional[str] = None,
) -> LaunchSpec:
    """Build the subprocess command, working directory, and Windows creationflags."""
    exe = resolve_executable(tool.command)
    if not exe:
        raise FileNotFoundError(f"Executable not found in PATH: {tool.command}")

    # Normalize to an absolute path so relative paths (e.g. ./transcription_result/proj)
    # are never resolved a second time relative to cwd by the launched tool.
    abs_result_dir = os.path.abspath(result_dir)
    expanded_args = expand_args(tool.args, abs_result_dir)
    plat = platform or sys.platform

    if tool.terminal:
        if plat == "win32":
            # Passes Unicode/CJK cwd directly to CreateProcessW in a new console window.
            creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
            return LaunchSpec(
                argv=[exe, *expanded_args],
                cwd=abs_result_dir,
                creationflags=creationflags,
            )

        # NOTE: macOS / Linux terminal launch paths are unvalidated (dev environment is Windows-only).
        if plat == "darwin":
            shell_cmd = f"cd {shlex.quote(abs_result_dir)} && {shlex.join([exe, *expanded_args])}"
            escaped = shell_cmd.replace("\\", "\\\\").replace('"', '\\"')
            return LaunchSpec(
                argv=[
                    "osascript",
                    "-e",
                    f'tell application "Terminal" to do script "{escaped}"',
                    "-e",
                    'tell application "Terminal" to activate',
                ],
                cwd=abs_result_dir,
                creationflags=0,
            )

        # NOTE: macOS / Linux terminal launch paths are unvalidated (dev environment is Windows-only).
        for term_name, flag_builder in (
            ("x-terminal-emulator", lambda cmd: ["x-terminal-emulator", "-e", *cmd]),
            ("gnome-terminal", lambda cmd: ["gnome-terminal", "--working-directory", abs_result_dir, "--", *cmd]),
            ("konsole", lambda cmd: ["konsole", "--workdir", abs_result_dir, "-e", *cmd]),
            ("xterm", lambda cmd: ["xterm", "-e", *cmd]),
        ):
            term_path = shutil.which(term_name)
            if term_path:
                argv = flag_builder([exe, *expanded_args])
                argv[0] = term_path
                return LaunchSpec(argv=argv, cwd=abs_result_dir, creationflags=0)

        return LaunchSpec(argv=[exe, *expanded_args], cwd=abs_result_dir, creationflags=0)

    creationflags = 0
    if plat == "win32" and exe.lower().endswith((".cmd", ".bat")):
        # Avoid flashing a transient console window for .cmd/.bat shims like code.cmd.
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    return LaunchSpec(
        argv=[exe, *expanded_args],
        cwd=abs_result_dir,
        creationflags=creationflags,
    )


def launch_open_in_tool(tool: OpenInTool, result_dir: str) -> subprocess.Popen:
    """Launch a configured 'Open In' tool without blocking the GUI thread."""
    spec = build_launch_spec(tool, result_dir)
    popen_kwargs: Dict[str, Any] = {"cwd": spec.cwd}
    if sys.platform == "win32" and spec.creationflags:
        popen_kwargs["creationflags"] = spec.creationflags
    return subprocess.Popen(spec.argv, **popen_kwargs)


class OpenInUsageStore:
    """Persists per-tool launch counts for ranking direct toolbar buttons.

    Storage location: ``<project_root>/gui-state/transcription/open-in-usage.yaml``
    (following the same ``gui-state/`` layout as ``gui-state/vad-slicer/preferences.yaml``).
    """

    STORAGE_DIR = Path("gui-state") / "transcription"
    STORAGE_FILENAME = "open-in-usage.yaml"

    def __init__(self, storage_path: Optional[Path] = None):
        self._storage_path = (
            Path(storage_path)
            if storage_path is not None
            else self._project_root() / self.STORAGE_DIR / self.STORAGE_FILENAME
        )
        self._counts: Dict[str, int] = {}
        self._load()

    @property
    def storage_path(self) -> Path:
        return self._storage_path

    def _load(self) -> None:
        if not self._storage_path.exists():
            return
        try:
            with open(self._storage_path, "r", encoding="utf-8") as file:
                data = yaml.safe_load(file) or {}
            raw_counts = data.get("usage_counts", {})
            if isinstance(raw_counts, dict):
                self._counts = {
                    str(k): int(v)
                    for k, v in raw_counts.items()
                    if isinstance(k, str) and isinstance(v, (int, float)) and int(v) > 0
                }
        except Exception as exc:
            print(f"[OpenInUsageStore] Error loading usage state: {exc}")

    def _save(self) -> None:
        data = {
            "version": 1,
            "usage_counts": dict(self._counts),
        }
        try:
            self._storage_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self._storage_path, "w", encoding="utf-8") as file:
                yaml.safe_dump(data, file, allow_unicode=True, default_flow_style=False)
        except Exception as exc:
            print(f"[OpenInUsageStore] Error saving usage state: {exc}")

    def get_count(self, tool_name: str) -> int:
        return self._counts.get(tool_name, 0)

    def record_use(self, tool_name: str) -> int:
        new_count = self._counts.get(tool_name, 0) + 1
        self._counts[tool_name] = new_count
        self._save()
        return new_count

    def partition_available_tools(
        self,
        available_tools: Sequence[OpenInTool],
        max_direct: int = 3,
    ) -> Tuple[List[OpenInTool], List[OpenInTool]]:
        """Rank available tools by descending usage count (ties keep config order)
        and split into ``(direct_tools, overflow_tools)``."""
        indexed = list(enumerate(available_tools))
        indexed.sort(key=lambda pair: (-self.get_count(pair[1].name), pair[0]))
        ranked = [tool for _, tool in indexed]
        limit = max(0, int(max_direct))
        return ranked[:limit], ranked[limit:]

    @staticmethod
    def _project_root() -> Path:
        current = Path(__file__).resolve()
        for parent in current.parents:
            if (parent / "config.yaml").exists() or (parent / "config.example.yaml").exists():
                return parent
        return Path(".")
