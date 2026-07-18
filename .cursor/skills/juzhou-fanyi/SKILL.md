---
name: juzhou-fanyi
description: >-
  句轴翻译：将媒体工程目录中的句轴原文.txt（带起止秒数的听译分段）译为中文句轴，并参考
  context-cards/*.yaml。Use when the user asks for 句轴翻译, translates 句轴原文,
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
2. **原文**：对当前目录的 `句轴原文.txt` **一次读完整文件**（勿分段 Read）。
3. **翻译**：按上方角色与格式输出；最终交付放进 **一个** multiline code block。
4. **落盘**（若用户要文件）：写入同目录 `句轴译文.txt`，行形如 `{秒数} 译文`（或仅 `{秒数}` 的空轴行）。

### 长稿多轮续译（agent 连续运转）

单次 assistant turn 的生成受模型 max output 限制；**不要**为了凑进度在同一 turn 里堆多次无状态 tool call。应：

1. 按约 **8k tokens 译文规模**（或等价行数）译完一块后，追加写入 `句轴译文.txt`（或明确报出已覆盖的原文起止秒/行）。
2. **结束本 turn**，在下一 turn **自动继续**下一块，直到原文耗尽。
3. 续译前先核对已有 `句轴译文.txt` 末段与原文对齐，避免重复或跳段。

这是 agent 对话循环的多 turn 续写，不是「一个 turn 内 3 次 tool call」。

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
