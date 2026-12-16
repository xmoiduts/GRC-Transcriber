---
name: juzhou-fanyi
description: >-
  句轴翻译：将媒体工程目录中的句轴原文.txt（带起止秒数的听译分段）译为中文句轴，并参考
  context-cards/*.yaml。父 agent 不读原文、按行号硬分块；一次性预探查 subagent 选卡，
  同一个翻译 subagent 一次读完全文后按 resume 逐块续译。
  Use when the user asks for 句轴翻译, translates 句轴原文,
  or produces 句轴译文 from timed ASR sentence-axis lines.
---

# 句轴翻译

从**当前媒体工程目录**（含 `句轴原文.txt` 的目录）发起。Skill 位于 git 根的 `.cursor/skills/`，嵌套工作区亦可发现。

## 角色与格式（verbatim）

你是一名字幕翻译员，承接AI听译和简易分段后的文字。
输入格式： 
```csv-like
start_time(seconds:float) end_time(optional, seconds:float) content(str)
```
输入给你的每一段都带有 {起始秒数} {可能有终止秒数} 正文，你需要按照你的节奏将每一段翻译为中文，同样输出为 {起始秒数} 对应内容（无终止秒数） ，不要跳过段落。
输出格式：
```csv-like
{start_time: copy str of float} content:str
```
如果原文时间戳后有 `{c-人名}`，在译文对应时间戳后原样复制这个切换标记，不能翻译人名、
移到别的轴或每行重复。其他行继承上一行的说话人；可选元数据也须保留在时间戳之后。
空译文行仍保留该行的元数据。不要把标签翻译成正文。详见[句轴格式](../../../doc/sentence-axis-format.md)。
不过，为了语义连贯，可以在小范围内调整把译文放在哪一段, 但要记得大多数翻译要匹配对应的原文行号，不要长期翻译与原文的序号差几行。如果实在对不上，在对应时间的译文处放置：只带有时间轴的空行
output to multiline code block.

## 工作流

1. **背景**：git 根下 `context-cards/*.yaml`（相对媒体目录多为 `../../context-cards/`）。用内容检索/正则链读即可；文件可能非严格 YAML。按本场媒体人物/圈名选用相关卡片。由预探查 subagent 选卡，父 agent 不亲自读卡片。
2. **对齐审查**：先找当前目录的 `句轴原文_aligned.txt`（`cdgz-aligner` 产物）。存在则以它为原文；不存在则**停下**，用 AskQuestion 问用户：先跑 `cdgz-aligner`，还是直接用未对齐的 `句轴原文.txt` 翻译。用户回答前不开始翻译。
3. **原文**：调用子agent对选定的原文文件 **一次读完整文件**（勿分段 Read）, 父agent不亲自阅读文件本体，但可以检查文件的字节数和行数。
4. **翻译**：按照下面的翻译流程进行翻译，译文只写入文件；不要把一句话跨说话人切换挪动。
5. **落盘**：写入同目录 `句轴译文.txt`，每行格式形如 `{秒数} 译文`（或仅 `{秒数}` 的空轴行）。回复里只报本块起止行号/时间戳，不要把整块译文再贴进回复。

### 主翻译流程：父 agent 凭空硬分块，同一 subagent 逐块续译

**背景设定**： 
- 父agent不碰大块文章以节省本就较小且昂贵的上下文（窗口,输入输出），指派subagent进行翻译。
- 父 agent 与翻译 subagent 可以是不同模型。会话会随块数变长，这是在预料之内的。
- 尽可能让同一个subagent分步完成所有chunk的翻译，以利用subagent的缓存、历史文风。
- 全程只有一个翻译 subagent。Task 工具默认鼓励并发启动多个 agent，本 skill 不适用：不要按块并行派多个翻译 subagent，也不要每块新开一个。
- 两个 subagent 都用 `generalPurpose`（要写文件）。只有用户指定模型时才传 `model`。
- subagent 看不到用户消息和父 agent 的上下文。派遣 prompt 要写明原文、context-cards 与本 skill 的绝对路径，并告诉它：只读本 skill 的「角色与格式」「检索」「路径注意」「原文行形例」各节；它自己不再启动 subagent，也不走「无 Task 工具时的自动续译」。

**父 agent 预检**:
父 agent 用 Shell 只取原文的行数和字符数，不输出正文。字符数可用 `(Get-Content -LiteralPath $f.FullName -Raw -Encoding UTF8).Length`，与 VS Code 的统计口径相近。超过 100000 字符则停下，用 AskQuestion 问用户是否仍让 subagent 一次读完全文。本skill暂不指定超超长文本的阅读方式。
同目录已有 `句轴译文.txt` 时也先问用户：续译还是重来。

**派遣预探查subagent**:
> 此处的subagent不进行翻译，且为一次性使用，不参与后续翻译。
父agent拉起subagent 1, 要求其一次 Read 读完全文，再在 git 根 `context-cards/` 下用检索/正则链读找出与本场人物、圈名相关的卡片。
子agent只返回适配的context-cards的文件名列表（可各附一句理由），不返回原文摘录。
父agent要接收context-cards的文件名列表，之后不再 `resume` subagent 1。

**硬分块**:
父 agent 只凭行数切块，每块约 250–350 行，只记起止行号，不看正文。分块计划不一次性交给 subagent 2，而是每轮注入一块。

**初始化翻译subagent**:
父agent拉起subagent 2, 要求其一次 Read 读完全文（不要按块分段 Read），并加载subagent 1返回的context-cards。全文在这一步进入该会话，后续各块都复用它。
  > 虽然这样做原文被读了两遍，且就算加载所有各行各业的context-cards也便宜，deepseek缓存更是1/50的便宜，但我就是要排除无关context干扰。
同一个派遣 prompt 里给出第 1 块的行号区间，读完即译第 1 块。

派遣时用前台运行（`run_in_background: false`），父 agent 阻塞到 subagent 2 本轮结束，直接拿到完成通知。若处于 Multitask 模式必须后台运行，父 agent 就结束自己本轮，等系统通知 subagent 2 完成后再继续，不要轮询。

**翻译subagent逐块翻译**:
父agent每次向subagent 2发送一块分块计划；
subagent 2按照分块计划翻译对应的块，追加写入句轴译文.txt文件。块尾可在前后几行内挪到自然断句处。写入完成后，subagent 2 结束本轮，以回复作为完成通知，不开下一块。完成通知只含：
- 本块实际覆盖的原文起止行号与起止时间戳；
- 本次写入的译文行数（含空轴行）；
- 拿不准的专名，每个一行写原文写法与采用的译法，没有就省略。

不贴译文，也不贴原文。

**后续块**:
父 agent 收到完成通知后，用 Task 的 `resume`（值为 subagent 2 的 agent ID）往同一会话注入下一块，起点为上一块实际止行 +1，直到最后一块。`resume` 时不传 `model`。prompt 只有命令，例如「继续。翻译第 3 块，原文行 701–1050。正文已在会话中。」不要把原文或已完成的译文贴进 prompt。
subagent 2 仍在运行时 `resume` 会失败；不要用 `interrupt` 抢着注入。

**收尾**:
最后一块写入后，父 agent 用 Shell 只比对两个文件的时间戳列，输出两边行数和缺失的时间戳，不打印译文：

```powershell
$src = Get-Content -LiteralPath $srcFile.FullName -Encoding UTF8 | Where-Object { $_ } | ForEach-Object { ($_ -split ' ')[0] }
$dst = Get-Content -LiteralPath $dstFile.FullName -Encoding UTF8 | Where-Object { $_ } | ForEach-Object { ($_ -split ' ')[0] }
"src=$($src.Count) dst=$($dst.Count)"; Compare-Object $src $dst | Select-Object -First 20
```

有缺失或多余时，`resume` subagent 2 只修这些行。

### subagent 选型偏好
**在有人值守时**：
ask user to input model name hints.

**用户的偏好** as of 2026.11:
探查agent: deepseek flash
翻译agent: gemini flash // 备注： hydrogen -> flash, argon -> pro, carbon -> pro+


### 无 Task 工具时的自动续译

仅当当前环境无法派遣 subagent（工具列表里没有 Task）时，由当前 agent 自己翻译：按约数百行译完一块并追加写入 `句轴译文.txt`，结束本 turn，下一 turn 自动继续，直到原文耗尽。续译前核对文件末段与原文对齐。作为 subagent 被派遣时不要走这一节。

### 检索

- 不要用 WebSearch、WebFetch，也不要搜网页。
- 工具列表里没有推特搜索，因此也不要搜推特。专有名词以原文和 `context-cards` 为准。
- 本地只读本场原文和选用的 context-cards。不要读其他媒体目录或其他 agent 的记录，不要用 Shell 再输出一遍译文。

## 路径注意（Windows / CJK）

勿 `cd` 进含 CJK 的媒体目录。从父目录用 `Get-ChildItem` 取 `DirectoryInfo`/`FileInfo`，命令参数传 `.FullName` 属性（避免字符串拼接损坏路径）。`context-cards` 与 skill 在 git 根；媒体目录在 `transcription_result/<title>/`。

## 原文行形例

```text
{35.14} {36.98} 🐬はぁー
{38.61} {39.76} よしよしよし
```

译文行形例：

```text
{35.14} （海豚音）哈——
{38.61} 好啦好啦好啦
```
