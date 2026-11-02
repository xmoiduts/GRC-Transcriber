Vocal extract and visualization for aligning
======

# goal: 
Progress forward the sentence aligner tab to enable audio playback, voice extraction and overlaid voice strength visualization.

# Current status:
作用域：sentence aligner tab
当前：具备加载音频、字幕并显示音频波形图的功能，功能较为基础
需要：
- 添加时间线指针功能，即非线工具里的“时间轴”当前时间点功能，是一条可被鼠标拖动的垂直线。
    - 当处于可以自由navigate时间点的模式时，将允许音频波形图上的单独图层叠加指针虚影，鼠标点击后将实体指针放置在点击的横坐标。
    - 可查看 VAD-exp tab 中的手动切片功能来参考指针行为和样式，但注意VAD功能中我们pin了整数秒数作为可选的指针虚影candidate, 在aligner tab 中我们不吸附整点秒数。
- 添加语音强度可视化功能，即在音频波形图上叠加语音强度图层，语音强度图层将显示当前时间点语音强度。语音强度是位置叠加在音频波形图上层的单独图层（需要可toggle）。
- 添加控制按钮：toggle on/off 语音强度可视化图层
- 添加控制按钮：播放/暂停音频 （播放时音频指针随音频播放进度移动，暂停时指针静止）
    - 当前只做状态切换，不做实际放音的实现，不加载音频库。
- 需注意我们本强度界面的设计是“一张图片”，其专为短音频设计，无需考虑单句过长带来的负担，所以图片时间轴本身不要滚动，沿用当前的“整个界面横向滚动”设计。
- layout: 在音频强度上方加一条控制条，时间点数值显示 (1:26:45.321 h:m:s.ms)、控制条上放置播放/暂停按钮、语音强度可视化图层toggle按钮。

## 语音强度获取： 
- another vocal extraction tool is in sibling git repo folder `msst-vocal-win-pyqt`, may refer it but our implementation will be different.
- refer to its hidolen (model author) execution path, but keep in mind that, in our scenario we need to persist model weight in mem to avoid repeated loading, as our typical usage will be 1000-2000 sentence lines per media project.
    - [question] under such many entries, can we batch inference to overlap? i.e. infer 8 items in one run? can we gain speedup for this? e.g. 2h audio 1 inference or 15min audio 8-batch inference? infer per sentence or per 1/8 file? typ. single infer speed: 4060 laptop GPU 24x.
    - [预留] 推导出的单句干声存储在哪？磁盘里？两千个音频片段文件？能不能单文件+indexing，或者只存音频强度数值, 而让人声只存储在内存里，对于超出典型的（8小时级别）超超长媒体项目靠swap硬扛？如果使用文件+indexing, 能否让未存储数据的音频帧不占或占据相当压缩的空间？ 例如 0-3s 尚未存储音频则占近0空间，3-6s已推理完成则占128kbps空间？

