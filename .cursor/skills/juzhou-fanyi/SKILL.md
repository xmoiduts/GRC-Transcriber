---
name: juzhou-fanyi
description: >-
  句轴翻译：将媒体工程目录中的句轴原文.txt（带起止秒数的听译分段）译为中文句轴，并参考
  context-cards/*.yaml。长稿由父 agent 硬分块，subagent 一次读完后按 resume 逐块续译。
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
不过，为了语义连贯，可以在小范围内调整把译文放在哪一段, 但要记得大多数翻译要匹配对应的原文行号，不要长期翻译与原文的序号差几行。如果实在对不上，在对应时间的译文处放置：只带有时间轴的空行
output to multiline code block.

## 工作流

1. **背景**：读 git 根下 `context-cards/*.yaml`（相对媒体目录多为 `../../context-cards/`）。用内容检索/正则链读即可；文件可能非严格 YAML。按本场媒体人物/圈名选用相关卡片。
2. **对齐审查**：先找当前目录的 `句轴原文_aligned.txt`（`cdgz-aligner` 产物）。存在则以它为原文；不存在则**停下**，用 AskQuestion 问用户：先跑 `cdgz-aligner`，还是直接用未对齐的 `句轴原文.txt` 翻译。用户回答前不开始翻译。
3. **原文**：对选定的原文文件 **一次读完整文件**（勿分段 Read）。
4. **翻译**：按上方角色与格式。短稿可放进一个 multiline code block。长稿改走下面的分块流程，译文只写入文件。
5. **落盘**（若用户要文件）：写入同目录 `句轴译文.txt`，行形如 `{秒数} 译文`（或仅 `{秒数}` 的空轴行）。回复里只报本块起止行号/时间戳，不要把整块译文再贴进回复。

### 长稿：父 agent 硬分块，同一 subagent 逐块续译

长稿用这一方式。父 agent 与翻译 subagent 可以是不同模型。会话会随块数变长，这是预期的。

1. **硬分块**：父 agent 按原文行切块，每块数百行，只记下每块的起止行号。分块是以后注入的命令，不含正文。
2. **一次加载**：启动一个翻译 subagent。译第一块之前，它一次按分块计划进行多步 Read，读完选定原文全文（勿在多步交互式执行中interleaved分段 Read），并读相关 `context-cards`。全文在这一步进入该会话。
3. **第一块**：紧接着只译第 1 块，追加写入 `句轴译文.txt`，然后结束本轮。回复报告本块起止行号，并询问是否继续。不要开下一块。
4. **后续块**：subagent 本轮结束后，父 agent 用 Task 的 `resume`（值为该 agent ID）往**同一会话**追加命令，直到最后一块。`resume` 时不要传 `model`。prompt 只有命令，例如「继续。翻译第 3 块，原文行 701–1050。正文已在会话中。」不要把原文或已完成的译文贴进 prompt。
5. **收尾**：最后一块写入后，核对 `句轴译文.txt` 的行数与时间戳覆盖全文。

正在跑的会话不能写入。`resume` 只在该轮结束后生效。subagent 必须自己结束本轮并问是否继续，父 agent 收到完成通知后再注入下一块。

### 无人注入时的自动续译

仅当翻译就发生在当前会话、没有父 agent 用 `resume` 注入时：按约数百行译完一块并追加写入 `句轴译文.txt`，结束本 turn，下一 turn 自动继续，直到原文耗尽。续译前核对文件末段与原文对齐。有父 agent 时不要自动开下一块。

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
