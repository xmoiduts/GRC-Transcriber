import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.util.open_in_tools import (
    OpenInTool,
    OpenInUsageStore,
    build_launch_spec,
    expand_args,
    load_open_in_tools,
    probe_open_in_tools,
    resolve_executable,
)


class TestLoadOpenInTools(unittest.TestCase):
    def test_omitted_or_empty_returns_empty_list(self):
        self.assertEqual(load_open_in_tools(None), [])
        self.assertEqual(load_open_in_tools({}), [])
        self.assertEqual(load_open_in_tools({"open_in": []}), [])
        self.assertEqual(load_open_in_tools({"open-in": []}), [])

    def test_parses_open_in_and_kebab_alias(self):
        cfg = {
            "open_in": [
                {"name": "Open in VSCode", "command": "code", "args": ["{dir}"]},
                {"name": "Open in Codex", "command": "codex", "terminal": True},
            ]
        }
        tools = load_open_in_tools(cfg)
        self.assertEqual(len(tools), 2)
        self.assertEqual(tools[0].name, "Open in VSCode")
        self.assertEqual(tools[0].args, ["{dir}"])
        self.assertFalse(tools[0].terminal)

        # terminal=True defaults args to [] (cwd already sets working dir)
        self.assertEqual(tools[1].name, "Open in Codex")
        self.assertEqual(tools[1].args, [])
        self.assertTrue(tools[1].terminal)

        kebab_cfg = {
            "open-in": [
                {"display-name": "Cursor IDE", "command": "cursor"},
            ]
        }
        kebab_tools = load_open_in_tools(kebab_cfg)
        self.assertEqual(len(kebab_tools), 1)
        self.assertEqual(kebab_tools[0].name, "Cursor IDE")
        # terminal=False defaults args to ["."]
        self.assertEqual(kebab_tools[0].args, ["."])

    def test_parses_string_args_suffix_and_preserves_windows_paths(self):
        cfg = {
            "open_in": [
                {
                    "name": "Cursor IDE",
                    "command": "cursor",
                    "args": '--classic "{dir}" --user-data-dir "C:\\Users\\test\\data"',
                }
            ]
        }
        tools = load_open_in_tools(cfg)
        self.assertEqual(len(tools), 1)
        self.assertEqual(
            tools[0].args,
            ["--classic", "{dir}", "--user-data-dir", r"C:\Users\test\data"],
        )

    def test_skips_malformed_entries(self):
        cfg = {
            "open_in": [
                "not-a-dict",
                {"name": "Missing command"},
                {"command": "code"},
                {"name": "   ", "command": "code"},
                {"name": "Valid", "command": "code", "check": "  code-insiders  "},
            ]
        }
        tools = load_open_in_tools(cfg)
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0].name, "Valid")
        self.assertEqual(tools[0].check, "code-insiders")


class TestExpandArgs(unittest.TestCase):
    def test_expands_dir_and_workspace_with_spaces_and_cjk(self):
        target = r"C:\Users\40105\字幕 工程\花降 {v1}"
        expanded = expand_args(["--classic", "{dir}", "--root={workspace}"], target)
        self.assertEqual(
            expanded,
            ["--classic", target, f"--root={target}"],
        )


class TestProbeOpenInTools(unittest.TestCase):
    def test_partitions_available_and_undetected_with_check_override(self):
        tools = [
            OpenInTool(name="VSCode", command="code", args=["{dir}"]),
            OpenInTool(name="Missing", command="does_not_exist_xyz", args=["{dir}"]),
            OpenInTool(name="WT Codex", command="wt", args=["-d", "{dir}", "codex"], check="codex"),
        ]

        def fake_which(name):
            mapping = {
                "code": r"C:\VSCode\bin\code.cmd",
                "wt": r"C:\Windows\System32\wt.exe",
            }
            return mapping.get(name)

        with mock.patch("src.util.open_in_tools.shutil.which", side_effect=fake_which):
            available, undetected = probe_open_in_tools(tools)

        self.assertEqual([t.name for t in available], ["VSCode"])
        self.assertTrue(available[0].available)
        self.assertEqual(available[0].resolved_path, r"C:\VSCode\bin\code.cmd")

        # WT Codex has wt installed, but check="codex" is missing -> undetected
        self.assertEqual([t.name for t in undetected], ["Missing", "WT Codex"])
        self.assertFalse(undetected[1].available)

    def test_resolve_explicit_file_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "mytool.exe"
            fake_exe.write_text("stub", encoding="utf-8")
            resolved = resolve_executable(str(fake_exe))
            self.assertEqual(resolved, os.path.abspath(str(fake_exe)))


class TestBuildLaunchSpec(unittest.TestCase):
    def test_windows_cmd_shim_uses_create_no_window(self):
        tool = OpenInTool(name="VSCode", command="code", args=["{dir}"], terminal=False)
        with mock.patch(
            "src.util.open_in_tools.resolve_executable",
            return_value=r"C:\VSCode\bin\code.cmd",
        ):
            spec = build_launch_spec(tool, r"D:\字幕\proj", platform="win32")

        self.assertEqual(spec.argv, [r"C:\VSCode\bin\code.cmd", r"D:\字幕\proj"])
        self.assertEqual(spec.cwd, r"D:\字幕\proj")
        expected_flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        self.assertEqual(spec.creationflags, expected_flag)

    def test_windows_terminal_tool_uses_create_new_console_and_cwd(self):
        tool = OpenInTool(name="Codex", command="codex", args=[], terminal=True)
        with mock.patch(
            "src.util.open_in_tools.resolve_executable",
            return_value=r"C:\npm\codex.cmd",
        ):
            spec = build_launch_spec(tool, r"D:\字幕\proj", platform="win32")

        self.assertEqual(spec.argv, [r"C:\npm\codex.cmd"])
        self.assertEqual(spec.cwd, r"D:\字幕\proj")
        expected_flag = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        self.assertEqual(spec.creationflags, expected_flag)

    def test_relative_result_dir_is_normalized_to_abspath(self):
        tool = OpenInTool(name="VSCode", command="code", args=["{dir}"], terminal=False)
        rel_dir = os.path.join("transcription_result", "subtitle_proj")
        expected_abs = os.path.abspath(rel_dir)
        with mock.patch(
            "src.util.open_in_tools.resolve_executable",
            return_value=r"C:\VSCode\bin\code.cmd",
        ):
            spec = build_launch_spec(tool, rel_dir, platform="win32")

        self.assertEqual(spec.cwd, expected_abs)
        self.assertEqual(spec.argv, [r"C:\VSCode\bin\code.cmd", expected_abs])

    def test_missing_executable_raises_file_not_found(self):
        tool = OpenInTool(name="Missing", command="missing_bin_123")
        with mock.patch("src.util.open_in_tools.resolve_executable", return_value=None):
            with self.assertRaises(FileNotFoundError):
                build_launch_spec(tool, r"D:\proj", platform="win32")


class TestOpenInUsageStore(unittest.TestCase):
    def test_persists_counts_and_ranks_top_3_with_config_order_tiebreak(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "gui-state" / "transcription" / "open-in-usage.yaml"
            store = OpenInUsageStore(storage_path=store_path)

            tools = [
                OpenInTool(name="Tool A", command="a"),
                OpenInTool(name="Tool B", command="b"),
                OpenInTool(name="Tool C", command="c"),
                OpenInTool(name="Tool D", command="d"),
                OpenInTool(name="Tool E", command="e"),
            ]

            # Initial order follows config order when all counts are 0
            direct, overflow = store.partition_available_tools(tools, max_direct=3)
            self.assertEqual([t.name for t in direct], ["Tool A", "Tool B", "Tool C"])
            self.assertEqual([t.name for t in overflow], ["Tool D", "Tool E"])

            # Use Tool D twice, Tool E once, Tool B once
            store.record_use("Tool D")
            store.record_use("Tool D")
            store.record_use("Tool E")
            store.record_use("Tool B")

            # Reload from disk to verify persistence
            reloaded = OpenInUsageStore(storage_path=store_path)
            self.assertEqual(reloaded.get_count("Tool D"), 2)
            self.assertEqual(reloaded.get_count("Tool B"), 1)
            self.assertEqual(reloaded.get_count("Tool E"), 1)

            # D (2), then B (1, config idx 1) before E (1, config idx 4)
            direct2, overflow2 = reloaded.partition_available_tools(tools, max_direct=3)
            self.assertEqual([t.name for t in direct2], ["Tool D", "Tool B", "Tool E"])
            self.assertEqual([t.name for t in overflow2], ["Tool A", "Tool C"])


if __name__ == "__main__":
    unittest.main()
