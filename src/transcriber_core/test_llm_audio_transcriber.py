import hashlib
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

from src.chatbot_core.data_types import ChatThread, MediaAttachment
from src.chatbot_core.model_resolver import ResolvedModelConfig
from src.chatbot_core.providers.base import ChatResponse
from src.chatbot_core.providers.gemini_provider import GeminiProvider
from src.cdgz_aligner_integration.huhu_align import main as align_main
from src.scripts.assemble_aligned_axis import main as assemble_main
from src.transcriber_core.llm_audio_transcriber import (
    AudioSlice, FULL, LLMAudioTranscriber, STATELESS, TranscriptionStopped,
    invalid_slices, overlaps, parse_batch_response, parse_response, prepare_mp3,
)
from src.util.alignment_slice_set import gemini_spoken_stems, select_slice_prefix


def _config():
    return ResolvedModelConfig(
        "test", "Test", "Gemini", "google-gemini", "gemini-test", "mock", "https://example.invalid", "fake",
    )


def _reply(lines, summary=""):
    return f"<transcript>\n{lines}\n</transcript>\n<handoff>{summary}</handoff>"


def _batch_reply(*parts, summary=""):
    return "\n".join(
        [f'<transcript part="{idx}">\n{lines}\n</transcript>' for idx, lines in enumerate(parts, 1)]
        + [f"<handoff>{summary}</handoff>"]
    )


class FakeProvider:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.inputs = []
        self.options = []

    def chat_stream(self, thread, request_options):
        message = thread.messages[-1]
        self.inputs.append(message)
        self.options.append(request_options)
        output = next(self.responses)
        if isinstance(output, Exception):
            yield "partial"
            raise output
        finish = "STOP"
        if isinstance(output, tuple):
            output, finish = output
        yield output
        return ChatResponse(output, "test", "mock", finish_reason=finish)


def _prepare(_source, _item, target, _stopped):
    target.write_bytes(b"fake audio")
    return target


class TestTranscriptParsing(unittest.TestCase):
    def test_strip_model_timing_and_keep_speaker_changes(self):
        transcript, state = parse_response(_reply(
            "[00:01.20] えっと\n"
            "{1.40} {2.30} {c-A} はい\n"
            "{c-B} そうです // [叠音: 参考]\n"
            "（笑）\n...\n次です\n2026", "ctx",
        ), initial_speaker="A")
        self.assertEqual(transcript, "{c-A} えっと\nはい\n{c-B} そうです\n次です\n2026\n")
        self.assertEqual(state["ending_speaker"], "B")
        self.assertEqual(state["summary"], "ctx")
        self.assertEqual(state["speakers"], ["A", "B"])

    def test_plain_fallback_silence_and_truncation(self):
        self.assertEqual(parse_response("```text\n{c-A} テスト\n```")[0], "{c-A} テスト\n")
        self.assertTrue(parse_response(_reply("<no-speech/>"))[1]["silent"])
        for invalid in ("<transcript>\n一言だけ", _reply("..."), _reply("{c-A} {c-B} いいえ")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_response(invalid)

    def test_batch_parsing_cleans_parts_and_carries_speaker_across_silence(self):
        response = (
            "<Transcript PART = ' 1 ' >\n1\n00:01.000 --> 00:02.000\nはい\n（拍手）\n</Transcript>\n"
            "<transcript part=2><NO-SPEECH/></transcript>\n"
            '<transcript part="3">\n続き\n{c-B} 終わり\n</transcript>\n<HANDOFF>最後に B</HANDOFF>'
        )
        first, silent, last = parse_batch_response(response, 3, initial_speaker="A")
        self.assertEqual(first[0], "{c-A} はい\n")
        self.assertEqual(first[1]["summary"], "")
        self.assertEqual(silent[0], "")
        self.assertEqual(silent[1]["ending_speaker"], "A")
        self.assertEqual(silent[1]["summary"], "")
        self.assertEqual(last[0], "{c-A} 続き\n{c-B} 終わり\n")
        self.assertEqual(last[1]["summary"], "最後に B")

    def test_batch_parsing_rejects_bad_envelopes(self):
        reply = _batch_reply("一", "二")
        for invalid in (
            _batch_reply("一"),
            reply.replace('part="2"', 'part="1"'),
            reply.replace('part="2"', 'part="3"'),
            reply.replace('part="2"', 'part="2\''),
            reply.replace("</transcript>", "", 1),
            reply.replace("</handoff>", ""),
            reply.replace("二", "<handoff>nested"),
            reply + "<handoff>duplicate</handoff>",
            _batch_reply("一", "{c-A} {c-B} 二"),
            _batch_reply("一", "<no-speech/>\n二"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_batch_response(invalid, 2)

    def test_effective_clip_limits_and_overlap(self):
        shortened = AudioSlice.from_display(0, 0, 305, 10.25)
        self.assertEqual(shortened.duration, 294.75)
        at_cap = AudioSlice.from_display(1, 200, 305, 205)
        self.assertEqual(invalid_slices([shortened, at_cap]), [at_cap])
        self.assertEqual(overlaps([shortened, at_cap]), [(0, 1)])


class TestSequentialTranscription(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source.webm"
        self.source.touch()
        self.slices = [AudioSlice(0, 0.25, 30), AudioSlice(1, 32, 30), AudioSlice(2, 62, 30)]

    def core(self, responses, **kwargs):
        provider = FakeProvider(responses)
        kwargs.setdefault("prepare", _prepare)
        return LLMAudioTranscriber(
            _config(), self.source, self.root / "out", self.slices, "prompt", "notes",
            provider=provider, **kwargs,
        )

    def test_prefetch_does_not_change_api_order_or_replay_audio(self):
        ready = Event()

        def fake_prepare(source, item, target, stopped):
            if item.index == 0:
                self.assertTrue(ready.wait(3))
            if item.index == 1:
                ready.set()
            return _prepare(source, item, target, stopped)

        core = self.core(
            [_reply("{c-A} 第一段", "角色刚出场"), _reply("第二段"), _reply("{c-B} 第三段")],
            prepare=fake_prepare,
        )
        core.run([2, 1, 0])
        requests = core.provider.inputs
        self.assertEqual(len(requests), 3)
        self.assertTrue(all(len(request.attachments) == 1 for request in requests))
        self.assertIn("-01-ss0.25-", requests[0].attachments[0].path)
        self.assertIn("角色刚出场", requests[1].content)
        self.assertIn("{c-A} 第一段", requests[1].content)
        self.assertEqual(core._paths(self.slices[1])[1].read_text(encoding="utf-8"), "{c-A} 第二段\n")
        self.assertEqual(select_slice_prefix(core.align_dir), core.prefix)
        self.assertEqual(
            (core.result_dir / "分段听写汇总.txt").read_text(encoding="utf-8"),
            "{c-A} 第一段\n第二段\n{c-B} 第三段\n",
        )
        core.run([0, 1, 2])
        self.assertEqual(len(requests), 3)

    def test_full_history_and_stateless_single_slice_resume(self):
        for mode in (FULL, STATELESS):
            with self.subTest(mode=mode):
                core = self.core([_reply("{c-A} 首句"), _reply("第二句"), _reply("第三句")], mode=mode)
                core.run([0, 1])
                core.run([2])
                request = core.provider.inputs[-1].content
                self.assertIn("第二句", request)
                if mode == FULL:
                    self.assertIn("首句", request)
                else:
                    self.assertNotIn("首句", core.provider.inputs[1].content)

    def test_full_history_extends_an_exact_user_text_prefix(self):
        self.slices.extend([AudioSlice(3, 92, 30), AudioSlice(4, 122, 30)])
        lines = [f"第{number}句" for number in range(5)]
        core = self.core(
            [_reply(f"{{c-speaker{number}}} {line}", f"摘要{number}") for number, line in enumerate(lines)],
            mode=FULL,
        )
        core.run(range(5))
        requests = [message.content for message in core.provider.inputs]
        for k in range(2, len(requests)):
            previous = requests[k - 1]
            marker = lines[k - 2]
            end = previous.index(marker) + len(marker)
            self.assertTrue(requests[k].startswith(previous[:end]))
            self.assertLess(previous.index("历史台词"), previous.index("上一段摘要"))

    def test_legacy_context_order_checkpoints_are_reused(self):
        core = self.core([_reply("{c-A} 一"), _reply("二")], mode=FULL)
        core.run([0, 1])
        first, second = self.slices[:2]
        context, _ = core._context(1, {0: core._existing(first)}, legacy_order=True)
        path = core._paths(second)[3]
        state = json.loads(path.read_text(encoding="utf-8"))
        state["context_hash"] = hashlib.sha256(context.encode("utf-8")).hexdigest()
        path.write_text(json.dumps(state), encoding="utf-8")
        retry = self.core([], mode=FULL)
        retry.run([0, 1])
        self.assertEqual(retry.provider.inputs, [])

    def test_incremental_batch_size_switch_and_checkpoint_validation(self):
        self.slices.extend([AudioSlice(3, 92, 30), AudioSlice(4, 122, 30)])
        single = self.core([_reply("{c-A} 一"), _reply("二", "先前")], mode=FULL, batch_size=0)
        single.run([0, 1])
        self.assertEqual(single.batch_size, 1)
        core = self.core([_batch_reply("三", "<no-speech/>", "五", summary="最后")], batch_size=3, mode=FULL)
        self.assertEqual(single.prefix, core.prefix)
        events, logs = [], []
        core.run([0, 1, 2, 3, 4], status=lambda *event: events.append(event),
                 on_token=lambda *line: logs.append(line))
        self.assertEqual(len(core.provider.inputs), 1)
        request = core.provider.inputs[0]
        self.assertIn("先前", request.content)
        self.assertEqual([attachment.label for attachment in request.attachments],
                         ["音频 part 1：", "音频 part 2：", "音频 part 3："])
        self.assertIn('<transcript part="3">', request.content)
        self.assertEqual(core.provider.options[0]["timeout_ms"], 540_000)
        self.assertEqual([idx for idx, state in events if state == "transcribing"], [2, 3, 4])
        self.assertEqual([idx for idx, state in events if state == "done"], list(range(5)))
        self.assertEqual([idx for idx, _ in logs], [3, 4, 2])
        for idx, transcript in [(2, "{c-A} 三\n"), (3, ""), (4, "{c-A} 五\n")]:
            audio, text, raw, context = core._paths(self.slices[idx])
            self.assertEqual(audio.exists(), bool(transcript))
            self.assertEqual(text.read_text(encoding="utf-8"), transcript)
            self.assertIn('"batch_slice_indices": [2, 3, 4]', raw.read_text(encoding="utf-8"))
            state = json.loads(context.read_text(encoding="utf-8"))
            self.assertEqual(state["summary"], "最后" if idx == 4 else "")
        self.assertEqual(json.loads(core.manifest.read_text(encoding="utf-8"))["pending"], [])
        single.run([2, 3, 4])
        self.assertEqual(len(single.provider.inputs), 2)
        changed = self.core([_reply("{c-B} 改")], batch_size=3, mode=FULL)
        changed.run([0], force=True)
        self.assertEqual(json.loads(changed.manifest.read_text(encoding="utf-8"))["pending"], ["2", "3", "4", "5"])

    def test_batches_do_not_cross_selection_checkpoint_or_equal_start_gaps(self):
        for case in ("selection", "checkpoint", "equal start"):
            with self.subTest(case=case):
                if case == "checkpoint":
                    existing = self.core([_reply("先")], mode=STATELESS)
                    existing.run([1])
                if case == "equal start":
                    self.slices[1] = AudioSlice(1, self.slices[0].start, 30)
                    indices = [0, 1]
                else:
                    indices = [0, 2] if case == "selection" else [0, 1, 2]
                core = self.core([_reply("一"), _reply("二")], batch_size=3,
                                 mode=STATELESS if case == "checkpoint" else FULL)
                core.run(indices)
                self.assertEqual([len(request.attachments) for request in core.provider.inputs], [1, 1])

    def test_batches_split_before_exceeding_combined_inline_limit(self):
        def bigger_clip(_source, _item, target, _stopped):
            target.write_bytes(b"x" * 3000)
            return target

        core = self.core([_batch_reply("一", "二"), _reply("三")], batch_size=3, prepare=bigger_clip)
        limit = core._inline_request_size("", 2, 8000)
        with patch("src.transcriber_core.llm_audio_transcriber.MAX_INLINE_REQUEST_BYTES", limit):
            core.run([0, 1, 2])
        self.assertEqual([len(request.attachments) for request in core.provider.inputs], [2, 1])
        self.assertIsNone(core.provider.inputs[1].attachments[0].label)

    def test_malformed_batch_retains_raw_and_fails_all_its_slices(self):
        core = self.core([_batch_reply("一")], batch_size=2)
        events = []
        with self.assertRaisesRegex(ValueError, "batch transcript envelope"):
            core.run([0, 1], status=lambda *event: events.append(event))
        self.assertEqual([idx for idx, state in events if state == "failure"], [0, 1])
        for item in self.slices[:2]:
            audio, text, raw, context = core._paths(item)
            self.assertTrue(raw.exists())
            self.assertFalse(any(path.exists() for path in (audio, text, context)))

    def test_failure_retains_raw_marks_incomplete_and_resumes(self):
        fail = self.core([_reply("{c-A} 先"), (_reply("中断"), "MAX_TOKENS")])
        with self.assertRaisesRegex(ValueError, "MAX_TOKENS"):
            fail.run([0, 1])
        audio, text, raw, context = fail._paths(self.slices[1])
        self.assertIn("中断", raw.read_text(encoding="utf-8"))
        self.assertFalse(any(path.exists() for path in (audio, text, context)))
        with self.assertRaisesRegex(ValueError, "still need transcription"):
            gemini_spoken_stems(fail.align_dir, fail.prefix)
        retry = self.core([_reply("再")])
        retry.run([0, 1])
        self.assertEqual(len(retry.provider.inputs), 1)
        self.assertEqual(text.read_text(encoding="utf-8"), "{c-A} 再\n")
        self.assertEqual(select_slice_prefix(retry.align_dir, retry.prefix), retry.prefix)

    def test_retranscribing_predecessor_invalidates_later_context(self):
        core = self.core([_reply("{c-A} 一"), _reply("二"), _reply("{c-B} やり直し"), _reply("新しい二")])
        core.run([0, 1])
        core.run([0], force=True)
        with self.assertRaisesRegex(ValueError, r"transcription: 2"):
            gemini_spoken_stems(core.align_dir, core.prefix)
        core.run([1])
        self.assertEqual(core._paths(self.slices[1])[1].read_text(encoding="utf-8"), "{c-B} 新しい二\n")

    def test_dry_run_cap_and_cancellation(self):
        dry = self.core([])
        dry.run([0], dry_run=True)
        self.assertFalse(dry.manifest.exists())
        self.assertEqual(len(list((dry.result_dir / "audio-clips").glob("*.mp3"))), 1)
        self.slices[0] = AudioSlice(0, 0, 300)
        with self.assertRaisesRegex(ValueError, "below 300s"):
            self.core([]).run([0])
        self.slices[0] = AudioSlice(0, 0, 40)
        cancelled = Event()
        core = self.core([_reply("まだ")])
        with self.assertRaises(TranscriptionStopped):
            core.run([0, 1], stopped=cancelled.is_set, on_token=lambda *_: cancelled.set())
        self.assertEqual(len(core.provider.inputs), 1)
        self.assertEqual(list(core.align_dir.glob("*.txt")), [])
        self.assertIn("まだ", core._paths(self.slices[0])[2].read_text(encoding="utf-8"))
        self.assertEqual(json.loads(core.manifest.read_text(encoding="utf-8"))["pending"], ["1", "2"])

    def test_silence_slice_creates_no_alignment_job(self):
        core = self.core([_reply("<no-speech/>")])
        core.run([0])
        args = ["--indir", str(core.align_dir), "--prefix", core.prefix]
        self.assertEqual(align_main(args), 0)
        self.assertEqual(assemble_main(args), 0)
        self.assertEqual((core.result_dir / "句轴原文_aligned.txt").read_text(encoding="utf-8"), "")

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg needed")
    def test_real_fractional_mp3_export(self):
        path = self.root / "日本語.wav"
        with wave.open(str(path), "wb") as file:
            file.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            file.writeframes(b"\x00\x00" * 16000)
        item = AudioSlice(0, 0.25, 0.75)
        target = self.root / (item.stem("demo") + ".mp3")
        prepare_mp3(path, item, target, lambda: False)
        self.assertTrue(target.is_file())
        self.assertIn("-ss0.25-t0.75", target.name)
        with patch("src.transcriber_core.llm_audio_transcriber.subprocess.run", return_value=
                   subprocess.CompletedProcess(args=[], returncode=0, stdout=b"300.000000\n")):
            with self.assertRaisesRegex(ValueError, "Encoded clip"):
                prepare_mp3(path, item, target, lambda: False)


class TestGeminiAudioProvider(unittest.TestCase):
    def test_wire_payload_with_real_sdk_and_mock_http(self):
        try:
            import httpx
            from google import genai
        except ImportError:
            self.skipTest("Google SDK not installed")
        requests_seen = []

        def responder(request):
            requests_seen.append(json.loads(request.content))
            return httpx.Response(200, json={"candidates": [{
                "content": {"role": "model", "parts": [{"text": "spoken text"}]},
                "finishReason": "STOP",
            }]})

        with TemporaryDirectory() as temp, httpx.Client(transport=httpx.MockTransport(responder)) as client:
            path = Path(temp) / "clip.mp3"
            path.write_bytes(b"abc")
            provider = GeminiProvider(_config())
            provider._client = genai.Client(api_key="mock", http_options={
                "base_url": "https://example.invalid", "httpx_client": client,
            })
            thread = ChatThread()
            thread.add_system("Rules")
            other = path.with_name("second.mp3")
            other.write_bytes(b"def")
            thread.add_user("Previous text", attachments=[
                MediaAttachment(str(path), "audio/mpeg", "part 1"),
                MediaAttachment(str(other), "audio/mpeg", "part 2"),
            ])
            thread = ChatThread.from_dict(thread.to_dict())
            response = provider.chat(thread)
        self.assertEqual(response.content, "spoken text")
        self.assertEqual(requests_seen[0]["contents"][0]["parts"], [
            {"text": "Previous text"}, {"text": "part 1"},
            {"inlineData": {"data": "YWJj", "mimeType": "audio/mpeg"}}, {"text": "part 2"},
            {"inlineData": {"data": "ZGVm", "mimeType": "audio/mpeg"}},
        ])

    def test_sdk_audio_and_thoughts(self):
        try:
            from google.genai import types
        except ImportError:
            self.skipTest("Google SDK not installed")
        with TemporaryDirectory() as temp:
            clip = Path(temp) / "clip.mp3"
            clip.write_bytes(b"test bytes")
            thread = ChatThread()
            thread.add_system("instructions")
            thread.add_user("context", attachments=[MediaAttachment(str(clip), "audio/mpeg")])
            self.assertNotIn("label", thread.to_dict()["messages"][1]["attachments"][0])
            thread = ChatThread.from_dict(thread.to_dict())
            provider = GeminiProvider(_config())

            def fake_generate(**request):
                parts = request["contents"][0]["parts"]
                self.assertEqual(parts[0], {"text": "context"})
                part = parts[1]
                self.assertIsInstance(part, types.Part)
                self.assertEqual(part.inline_data.mime_type, "audio/mpeg")
                self.assertEqual(part.inline_data.data, b"test bytes")
                self.assertEqual(request["config"]["system_instruction"], "instructions")
                self.assertTrue(request["config"]["thinking_config"]["include_thoughts"])
                self.assertEqual(request["config"]["http_options"], {"timeout": 5000})
                yield SimpleNamespace(
                    usage_metadata=None, candidates=[SimpleNamespace(
                        content=SimpleNamespace(parts=[
                            SimpleNamespace(text="thought", thought=True),
                            SimpleNamespace(text="answer", thought=False),
                        ]), finish_reason="STOP",
                    )],
                )

            provider._client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=fake_generate))
            stream = provider.chat_stream(thread, request_options={"include_thoughts": True, "timeout_ms": 5000})
            self.assertEqual(next(stream), "answer")
            with self.assertRaises(StopIteration) as done:
                next(stream)
            self.assertEqual(done.exception.value.thought_text, "thought")
            self.assertEqual(done.exception.value.content, "answer")
