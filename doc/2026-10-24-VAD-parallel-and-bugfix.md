parallelize VAD and VAD tab bugfix.
======

# parallelize VAD
现状： 检查VAD的 auto slicing 是不是串行的，如果是的话，按以下方法改并行：
对典型的现状10min ASR slice，改为brute force 计算每(10-1-1=)8 min的区间，在配置文件给定的VAD并行度内（可能需要添加 自动VAD并行度 参数），直接（排队并）发射vad slice request。

# VAD tab bugfix
倒序检查最近1年的 transcription_result目录，直接发起tree(可能没有这个命令毕竟powershell)，看每个工程第一级目录的文件名里面的 总结、todo、bugfound类文件（文件名可能不精确），查看他们有没有写相关的VAD问题。

例如已知的一个，是： 在manual slicing 模式下，点击新增（or+删除)一个cutpoint时，auto slicing 会短暂激活 for 1 next slicing point; 在auto slicing模式下，长媒体最后的2分钟会被产生多个超短slice.


---

Gemini 4 Argon:

根据 `@doc/draft/2026-10-24-VAD-parallel-and-bugfix.md` 的要求，我已经完成了对现有 VAD 代码链路的核查以及对过去一年 `transcription_result/` 下所有工程目录的倒序盘点。以下是完整的诊断与实施规划：

---

### 一、 `transcription_result` 近一年工程目录盘点结果

倒序遍历 `transcription_result/` 近一年的工程一级目录，包含总结/todo/问题记录的文件共有以下几处提及 VAD 或切片相关问题：

1. **`[2026-09-06] 【誕生日3Dライブ】今年も！ハッピーなお誕生日会、開催_c695aff2/problems-found.md`**
   - **记录内容**：*“VAD检测完成前如果触发手动切片会中断VAD切片 导致拿不到后续VAD块。”*
2. **`[2026-06-08] 70000人のぽチーズさんありがとう!!!【ころねぽち_570508d3/feature-request`**
   - **记录内容 1（Line 6）**：*“抑制vad自动分片的1-3s尾段”*
   - **记录内容 2（Line 8）**：*“vad approve提供‘仅向后处理10分钟’选项”*
   - **记录内容 3（Lines 38-40）**：*“3. 自动VAD切片功能BUG：长视频如果点击了总bar上的approve按钮，则‘延时3秒-自动切片’功能就变成了默认开启，就算使用人工模式添加了切分点，也会触发倒计时，并跳转至下一个分片处。要改为：1. ‘全局approve vad按钮’：不触发VAD自动切片。只有 slice tool -> auto slice 按钮才能触发自动切片功能。2. manual slice 模式下，退出‘自动切片-倒计时’循环”*
3. **`transcription_result/` 各工程切片产物的实证现象**
   - 在近几个月的多个长视频工程中（如 `2026-10-14 🔴知識ないけど...`、`2026-10-14 【雑談】大阪の事とか...`、`2026-09-06 【#ななひら誕生日】...`、`2026-08-28 ネタバレが激しすぎるRPG...`、`2026-08-04 【ほの暮しの庭】...`、`2026-07-19 第2回【#シキブの知らない世界】...`、`2026-07-04 【参加型】めっちゃカメレオンになる...`、`2026-05-21 【ゆんゆん電波シンドローム】＃2...`），普遍出现了末尾连切 1~3 个 `-t1_cut_result.json` / `-t2_cut_result.json` 的超短尾段（例如 `_ss5415-t430` 后紧跟 `_ss5845-t1`、`_ss5846-t1`）。
4. *其余目录中的记录文件（如 `2026-08-04 issues-found.md`、`2026-03-16 技术todo`、`2025-10-24 todolist` 等）主要涉及并行转码 gate、dry-run、词轴拼句、AV1 压制等非 VAD 议题。*

---

### 二、 现状核查与 Bug 根因分析

#### 1. Auto Slicing 现状：确实是纯串行的
在 `src/gui/vad_exp_tab.py` 中，Auto Slicing 通过单步递归驱动：

```408:431:src/gui/vad_exp_tab.py
    def _request_slice_probe(self, row, base_sec: float, auto_continue: bool):
        if not self.current_file_path or row.method_spec.method_key != SILERO_ENGINE_KEY:
            if auto_continue:
                row.set_auto_running(False)
            return

        preset_label = self.row_slice_presets.get(row.method_spec.method_key, "~10min")
        preset = get_slice_length_preset(preset_label)
        probe_range = build_probe_range(base_sec, self.current_duration or 1.0, preset)
        self.request_analysis_range(
            start_sec=probe_range.start_sec,
            end_sec=probe_range.end_sec,
            include_amplitude=True,
            include_vad=True,
            auto_started=True,
            keep_approval_visible=self.pending_approval,
            request_context={
                "purpose": "slice_probe",
                "row": row,
                "base_sec": float(base_sec),
                "preset_label": preset_label,
                "auto_continue": bool(auto_continue),
            },
        )
```

- 每次只探测一个 `[target - 60s, target + 60s]`（2 分钟）窗口。
- 因为单窗口时长 `120s < parallel_min_duration_seconds (900s)`，`ChunkedVadCoordinator.should_use_parallel()` 返回 `False`，退化为单线程跑 `VadApplicationService.request_analysis`。
- 探测完成后还要等待 3 秒倒计时（`_schedule_countdown_jump`），再以 `snapped_cut` 作为下一个 `base_sec` 发起下一轮单线程请求。

#### 2. Bug 1 根因：Manual Slice 模式下点击切点会激活 1 次 Auto Slice 并中断后台 VAD
看 `src/gui/vad_exp_tab.py` 的 `_on_row_manual_cut_created` 与 `_handle_slice_probe_success`：

```392:396:src/gui/vad_exp_tab.py
    def _on_row_manual_cut_created(self, row, cut_sec: int):
        self._schedule_countdown_jump(float(cut_sec))
        if row.method_spec.method_key == SILERO_ENGINE_KEY:
            self._request_slice_probe(row, float(cut_sec), auto_continue=False)
```

```447:459:src/gui/vad_exp_tab.py
        cut_sec = choose_auto_cut_point(
            base_sec=request_context.get("base_sec", 0.0),
            duration_sec=self.current_duration or 1.0,
            preset=preset,
            speech_segments=speech_segments,
            strength_patch=analysis_output.amplitude_patch,
        )
        snapped_cut = row.add_confirmed_cut(cut_sec)
        self.timeline_panel.controller.center_on_time(float(snapped_cut))

        if not request_context.get("auto_continue"):
            return
```

1. 用户在手动模式下左键点击添加切点 `cut_sec` 时，触发了 `_on_row_manual_cut_created`。
2. 它首先启动了 3s 倒计时跳转，随后调用 `_request_slice_probe(..., auto_continue=False)`。
3. `_request_slice_probe` 内部调用 `request_analysis_range` -> `self._stop_parse_thread()`，**直接杀死了后台正在运行的全量/局部 VAD 分析线程**（对应 `2026-09-06 problems-found.md` 的问题）。
4. 当这次 probe 完成进入 `_handle_slice_probe_success` 时，代码在检查 `if not request_context.get("auto_continue"): return` **之前**，就已经执行了 `choose_auto_cut_point` 和 `row.add_confirmed_cut(cut_sec)` 并跳转视角！导致手动切一刀后，程序自动在 +10min 处又帮用户多切了一刀。

#### 3. Bug 2 根因：Auto Slice 在长媒体最后 2 分钟产生多个 1~2s 超短切片
看 `src/vad/auto_slicer.py` 的 `build_probe_range` 与 `src/gui/vad_exp_tab.py` 的停止条件：

```34:41:src/vad/auto_slicer.py
def build_probe_range(base_sec: float, duration_sec: float, preset: SliceLengthPreset) -> VadTimeRange:
    base_sec = max(float(base_sec), 0.0)
    duration_sec = max(float(duration_sec), 1.0)
    target_sec = min(base_sec + preset.seconds, duration_sec)
    start_sec = max(base_sec, target_sec - preset.lookbehind_seconds)
    end_sec = min(duration_sec, target_sec + preset.lookahead_seconds)
```

以 `duration_sec = 5846.8s`、倒数第一刀在 `base_sec = 5415s`（剩余 `431.8s < 600s`）为例：
1. 此时剩余时长 `431.8s` 已经不足一个 10min 分片，本应直接作为最后一段直到片尾，无需再切。
2. 但原逻辑未提前终止，而是把 `target_sec = min(5415 + 600, 5846.8)` 夹紧到了片尾 `5846.8`，探测窗口变成了片尾最后 1 分钟 `[5786.8, 5846.8]`。
3. 直播结尾通常有静音，`_candidate_from_gap` 选出接近片尾的静音点（如 `5845s`）。
4. 回到 `VADExpTab._handle_slice_probe_success`：
   - 检查 `snapped_cut (5845) >= duration (5846.8) - 1.0` 为 `False`，未触发终止！
   - 于是以 `base_sec = 5845` 再次探测，`choose_auto_cut_point` 被 `_clamp(..., base_sec + 1.0, duration_sec)` 推到 `5846`。
   - 随后在 `MethodTimelineTrackWidget.get_slices()` 中，`end = math.ceil(5846.8) = 5847`，边界数组变成 `[..., 5415, 5845, 5846, 5847]`，最终生成了 `(5415, 430)`、`(5845, 1)`、`(5846, 1)` 两个 1 秒尾段！

---

### 三、 详细规划与改造方案

根据刚才确认的四个设计决策，我们将按以下四个模块推进改造：

#### 1. Auto Slicing 并行化（中心步长 10min：跳过 8min + 探测 2min 窗口，并发排队发射）

- **配置项扩展（`config.example.yaml`、`config.yaml`、`src/configuration_manager/configuration_manager.py`）**：
  - 在 `tasks.vad` 下新增 `auto_slice_parallel_workers: 4`（默认回退读取 `parallel_workers`），专门控制自动切片探测窗口的并发度。
- **探测网格规划器（`src/vad/auto_slicer.py`）**：
  - 新增函数 `build_auto_slice_probe_plan(base_sec: float, duration_sec: float, preset: SliceLengthPreset) -> list[AutoSliceProbeTask]`：
    - 从起始点 `base_sec`（`max(0.0, latest_cut_sec)`）出发，按固定步长 $k \times \text{preset.seconds}$（$k = 1, 2, 3, \dots$）计算名义目标切点 `target_sec = base_sec + k * preset.seconds`。
    - **尾段终止条件**：仅当 `target_sec < duration_sec`（且距离片尾满足最小余量，即当 `base_sec` 或名义切点后的剩余时长不足 1 个标准切片 `target_sec >= duration_sec` 时停止生成后续探测点），从根源上杜绝在片尾探测。
    - 对每个 `target_sec`，构造探测区间 `[max(prev_end, target_sec - lookbehind), min(duration_sec, target_sec + lookahead)]`（对典型 `~10min` 档位，即跳过中间 `10 - 1 - 1 = 8 min` 空白区，生成 `[9..11]`, `[19..21]`, `[29..31]`... 的一系列 2 分钟探测窗口）。
- **并发执行与增量回写（`src/vad/coordinator.py` & `src/gui/vad_exp/audio_parse_thread.py` & `src/gui/vad_exp_tab.py`）**：
  - 新增 `ParallelAutoSliceCoordinator`（或在 `AudioParseThread` 中支持批量 probe plan 模式）：
    - 使用 `ThreadPoolExecutor(max_workers=config.auto_slice_parallel_workers)` 将所有待探测的 2 分钟窗口排队发射。
    - 每个 worker 内部拥有独立的 `engine = engine_factory()` 实例，执行该 2 分钟窗口的 `{extract_audio_strength_range_series + engine.analyze_range}`，并在完成该窗口时立刻计算该窗口的最佳切点 `choose_auto_cut_point(...)`。
    - 每完成一个窗口，通过线程安全锁更新 `InMemoryVadResultStore`、`active_ranges`、`processed_ranges`，并 emit `partial_update`（附带新算出的 `confirmed_cut`），使时间轴 UI 实时显示正在并发处理的蓝色高亮块、已完成的波形/VAD 块以及跳出的切分线。
    - 全部窗口完成后，解除 Auto Slice 按钮的运行态并恢复相关按钮可用状态。

#### 2. Manual Slice 模式 Bug 修复（纯手动切点，不误触发 Auto Slice、不打断后台 VAD）

- **修改 `src/gui/vad_exp_tab.py`**：
  - 移除 `_on_row_manual_cut_created` 中的 `_schedule_countdown_jump` 与 `_request_slice_probe(row, float(cut_sec), auto_continue=False)`。
  - 手动刀片模式下点击新增切点（以及 `Shift+左键` 删除切点）仅修改 `row.track_widget.confirmed_cuts` 并重绘时间线，**不再启动任何后台探测线程，也不再调用 `_stop_parse_thread()` 打断正在进行的 VAD 分析任务**。
  - 同时，若当前处于 Auto Slice 运行中而用户切换/停止，确保状态互斥干净。

#### 3. 尾段超短切片（1~2s）彻底抑制

- **双层防护**：
  1. **探测前停止（主防线）**：无论是并行规划 `build_auto_slice_probe_plan` 还是单步探测，只要 `base_sec + preset.seconds >= duration_sec`（剩余时长已 $\le 1$ 个标准切片长度），直接结束，不再产生新的切点，尾段自然延伸至媒体结尾。
  2. **落刀与导出切片防护（兜底防线）**：
     - `choose_auto_cut_point` 选出的切点若距离 `duration_sec` 小于最小尾段阈值（例如 `< max(preset.lookahead_seconds, 10.0)` 秒），不落刀。
     - 在 `MethodTimelineTrackWidget.get_slices(duration)` 中，修正末尾 `math.ceil(duration)` 与最后一个切点相差 1~2 秒时的尾段合并逻辑（若存在因手动或精度导致的 `<= 3s` 极短尾片，将其并入前一个分片或忽略末尾冗余切点）。

#### 4. Approve Gate 增强：提供“仅向后处理 10 分钟”选项

- **修改 `src/gui/vad_exp_tab.py`**：
  - 在长媒体的 `vadApprovalGate` 区域，除了现有的全量 `Approve`（可明确文案为 `Approve All` 或保留 `Approve`）外，旁增一个按钮 **`Approve +10 min`**（仅向后处理 10 分钟）。
  - 记录当前已处理到的前向游标（初始为已预览的 `0.0` 或首个未覆盖区间起点，如从 `0.0` / 当前已处理连续前缀末尾开始，向后推进 `600s`）：
    - 点击 `Approve +10 min` 时，发起 `[next_start_sec, min(next_start_sec + 600.0, current_duration)]` 的 `{include_amplitude=True, include_vad=True}` 分析请求。
    - 若还未覆盖到媒体末尾，完成后保持 `Approve` 和 `Approve +10 min` 按钮可用，方便用户继续按 10 分钟步进向后分析，或随时点全量 `Approve`。

---

如果以上规划细节均符合预期，我们即可直接开始编码实现并补充对应的单元测试（`src/vad/test_auto_slicer.py` 与 `src/vad/test_coordinator.py`）。