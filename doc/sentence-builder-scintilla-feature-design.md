# Sentence Builder - QScintilla 编辑器功能设计

## 数据格式参考

```
start_cs +delta_cs text
15378 +56 なん
15434 +16 で
15450 +28 だ
15478 +44 よ
15522 +72 ー
15594 +0 " "
15594 +4 い
15598 +6 ろ
...
```

- `start_cs`: 开始时间（厘秒，centisecond）
- `delta_cs`: 持续时间（厘秒）
- `text`: 文字内容

---

## 功能需求与 QScintilla 实现评估

### Feature 1: 双编辑器时间轴同步滚动

**需求描述**：
- 两个编辑器 pane 之间绑定滚动
- 以每行文本的时间标签为参考，focus 一行时，另一编辑器光标跳转到对应时间的行
- 若无精确时间匹配，找相近时间
- 时间不保证单调递增（听写段落重叠处有小幅锯齿）

**QScintilla 可行性**: ✅ 可实现

**难度**: ⭐⭐⭐ 中等

**实现方案**:
```python
# 1. 解析两个文件，建立时间索引
time_to_line_map_A = {}  # {centisecond: line_number}
time_to_line_map_B = {}

# 2. 监听光标位置变化
editor_A.cursorPositionChanged.connect(on_cursor_change_A)

def on_cursor_change_A(line, col):
    target_time = get_time_from_line(editor_A, line)
    closest_line = find_closest_time_line(time_to_line_map_B, target_time)
    editor_B.setCursorPosition(closest_line, 0)
    editor_B.ensureLineVisible(closest_line)

# 3. 二分查找最近时间（处理非单调递增）
def find_closest_time_line(time_map, target_time):
    # 使用 bisect 或遍历找最近值
    ...
```

**注意事项**:
- 需要防止循环触发（A→B→A→B...），使用 flag 或 blockSignals
- 时间索引需预处理排序以支持二分查找

---

### Feature 2: 时间标签与文字内容 GUI 分栏显示

**需求描述**:
- 单行格式: `start_cs +delta_cs text`
- 左子栏显示时间（约 9-13 字符宽度）
- 右子栏显示 text
- 两栏对齐，互不影响

**QScintilla 可行性**: ⚠️ 部分可实现（需要变通）

**难度**: ⭐⭐⭐⭐ 较高

**方案对比**:

| 方案 | 优点 | 缺点 |
|------|------|------|
| A. Margin 显示时间 | 原生支持，性能好 | Margin 仅支持行号/符号，不支持任意文本 |
| B. 两个同步编辑器并排 | 完全分离，灵活 | 需要同步滚动和行高 |
| C. 固定宽度字体+Tab对齐 | 简单直接 | 依赖等宽字体，不够灵活 |
| D. 自定义渲染 Margin | 完美效果 | 需要继承重写，复杂度高 |

**推荐方案 B**: 使用两个 QScintilla 并排

```python
class DualPaneEditor(QWidget):
    def __init__(self):
        layout = QHBoxLayout()
        
        # 左侧：时间轴编辑器（只读，窄）
        self.time_editor = QsciScintilla()
        self.time_editor.setReadOnly(True)
        self.time_editor.setFixedWidth(120)  # 约13字符宽度
        
        # 右侧：文字编辑器
        self.text_editor = QsciScintilla()
        
        # 同步滚动
        self.time_editor.verticalScrollBar().valueChanged.connect(
            self.text_editor.verticalScrollBar().setValue
        )
        self.text_editor.verticalScrollBar().valueChanged.connect(
            self.time_editor.verticalScrollBar().setValue
        )
```

**备选方案 D**: 自定义 Margin 渲染
```python
# QScintilla 支持自定义 margin，但需要通过 SCI_SETMARGINTYPEN 设置
# 可使用 SC_MARGIN_TEXT 类型（Scintilla 3.x+）
editor.SendScintilla(QsciScintilla.SCI_SETMARGINTYPEN, margin_id, 
                     QsciScintilla.SC_MARGIN_TEXT)
editor.SendScintilla(QsciScintilla.SCI_MARGINSETTEXT, line, text.encode())
```

---

### Feature 3: 多重 Ruler 功能

**需求描述**:
- 在 text 区域设置多条垂直参考线
- 位置由 `list[int]` 指定（字符位置）

**QScintilla 可行性**: ✅ 可实现

**难度**: ⭐⭐ 较简单

**实现方案**:
```python
# QScintilla 原生支持 Edge（边缘线）
# 但仅支持单条，需要多条时使用 Multi-Edge 模式

# 方法1: Scintilla 3.7+ 的 Multi-edge
editor.SendScintilla(QsciScintilla.SCI_MULTIEDGEADDLINE, column, color)

# 方法2: 多条边缘线
def set_rulers(editor, columns: list[int]):
    # 清除现有
    editor.SendScintilla(QsciScintilla.SCI_MULTIEDGECLEARALL)
    # 添加新的
    for col in columns:
        editor.SendScintilla(QsciScintilla.SCI_MULTIEDGEADDLINE, 
                            col, 0xCCCCCC)  # 灰色

# 示例
set_rulers(editor, [40, 80, 120])
```

---

### Feature 4: 快捷键发送选中内容到 AI Chat

**需求描述**:
- `Ctrl+I` 将选中文字（含行号、时间轴）发送给右侧 AI Chat 栏

**QScintilla 可行性**: ✅ 完全可实现

**难度**: ⭐ 简单

**实现方案**:
```python
from PyQt5.QtWidgets import QShortcut
from PyQt5.QtGui import QKeySequence

class SentenceBuilderTab(TabInterface):
    def setup_shortcuts(self):
        shortcut = QShortcut(QKeySequence("Ctrl+I"), self.editor)
        shortcut.activated.connect(self.send_selection_to_chat)
    
    def send_selection_to_chat(self):
        # 获取选中文本
        selected_text = self.editor.selectedText()
        
        if not selected_text:
            # 无选中时，获取当前行
            line, _ = self.editor.getCursorPosition()
            selected_text = self.editor.text(line)
        
        # 获取行号范围
        start_line = self.editor.SendScintilla(
            QsciScintilla.SCI_LINEFROMPOSITION,
            self.editor.SendScintilla(QsciScintilla.SCI_GETSELECTIONSTART)
        )
        end_line = self.editor.SendScintilla(
            QsciScintilla.SCI_LINEFROMPOSITION,
            self.editor.SendScintilla(QsciScintilla.SCI_GETSELECTIONEND)
        )
        
        # 发送到 Chat
        message = f"[Lines {start_line+1}-{end_line+1}]\n{selected_text}"
        self.chat_sidebar.receive_from_editor(message)
```

---

### Feature 5: 剃刀工具（行分割/合并）

**需求描述**:
- 自定义工具，鼠标 hover 图标为剃须刀刀片
- Hover 时显示虚线 cursor，指示分割位置
- 点击行为：
  - **A**: 产生新换行（无时间轴）
  - **B**: 合并到上一行（等同于从行首一直 backspace）
- 条件选择 A/B

**QScintilla 可行性**: ⚠️ 可实现但需要较多自定义

**难度**: ⭐⭐⭐⭐⭐ 高

**实现方案**:

```python
class RazorTool:
    def __init__(self, editor: QsciScintilla):
        self.editor = editor
        self.active = False
        self.virtual_cursor_line = -1
        
    def activate(self):
        self.active = True
        self.editor.setCursor(Qt.CrossCursor)  # 或自定义 cursor
        self.editor.mouseMoveEvent = self.on_mouse_move
        self.editor.mousePressEvent = self.on_mouse_click
        
    def on_mouse_move(self, event):
        # 计算鼠标所在行
        pos = self.editor.SendScintilla(
            QsciScintilla.SCI_POSITIONFROMPOINT,
            event.x(), event.y()
        )
        line = self.editor.SendScintilla(
            QsciScintilla.SCI_LINEFROMPOSITION, pos
        )
        
        # 绘制虚线指示器（使用 marker 或 indicator）
        self.update_virtual_cursor(line)
        
    def on_mouse_click(self, event):
        line = self.get_line_from_mouse(event)
        line_text = self.editor.text(line)
        
        # 判断条件：是否有时间轴
        has_timestamp = self.has_timestamp(line_text)
        
        if has_timestamp:
            # 条件A: 在当前位置插入新行（无时间轴）
            self.insert_new_line_without_timestamp(line)
        else:
            # 条件B: 合并到上一行
            self.merge_with_previous_line(line)
            
    def update_virtual_cursor(self, line):
        # 使用 Marker 显示虚线
        RAZOR_MARKER = 8
        self.editor.markerDeleteAll(RAZOR_MARKER)
        self.editor.markerAdd(line, RAZOR_MARKER)
```

**虚线 Cursor 实现**:
```python
# 定义自定义 marker 样式
RAZOR_MARKER_ID = 8
editor.markerDefine(QsciScintilla.HorizontalLine, RAZOR_MARKER_ID)
editor.setMarkerBackgroundColor(QColor("#FF6B6B"), RAZOR_MARKER_ID)

# 或使用 Indicator 绘制整行背景
RAZOR_INDICATOR = 0
editor.indicatorDefine(QsciScintilla.DotBoxIndicator, RAZOR_INDICATOR)
editor.setIndicatorForegroundColor(QColor("#FF6B6B"), RAZOR_INDICATOR)
```

---

### Feature 5.2: 无时间轴行高亮（1秒内）

**需求描述**:
- 剃刀工具点击后 1 秒内，对无时间轴的行号自定义颜色高亮

**QScintilla 可行性**: ✅ 可实现

**难度**: ⭐⭐ 较简单

**实现方案**:
```python
from PyQt5.QtCore import QTimer

class RazorTool:
    def highlight_no_timestamp_lines(self):
        NO_TS_MARKER = 9
        
        # 定义高亮样式
        self.editor.markerDefine(QsciScintilla.Background, NO_TS_MARKER)
        self.editor.setMarkerBackgroundColor(QColor("#FFEB3B"), NO_TS_MARKER)
        
        # 标记所有无时间轴的行
        for line in range(self.editor.lines()):
            text = self.editor.text(line)
            if not self.has_timestamp(text):
                self.editor.markerAdd(line, NO_TS_MARKER)
        
        # 1秒后清除
        QTimer.singleShot(1000, lambda: self.editor.markerDeleteAll(NO_TS_MARKER))
```

---

### Feature 6: 按时间搜索行 + grep 式 -A -B 上下文

**需求描述**:
- 给定 `int centisecond` 时间，搜索并读取对应行
- 仅搜索有时间轴标记的行
- 支持 `-A n`（后n行）和 `-B n`（前n行）上下文

**QScintilla 可行性**: ✅ 完全可实现

**难度**: ⭐⭐ 较简单

**实现方案**:
```python
class TimeSearcher:
    def __init__(self, editor: QsciScintilla):
        self.editor = editor
        self.time_index = []  # [(line_num, start_cs, delta_cs, text), ...]
        
    def build_index(self):
        """构建时间索引"""
        self.time_index.clear()
        for line in range(self.editor.lines()):
            text = self.editor.text(line).strip()
            parsed = self.parse_line(text)
            if parsed:
                start_cs, delta_cs, content = parsed
                self.time_index.append((line, start_cs, delta_cs, content))
    
    def parse_line(self, text: str):
        """解析行格式: start_cs +delta_cs text"""
        import re
        match = re.match(r'^(\d+)\s+\+(\d+)\s+(.*)$', text)
        if match:
            return int(match.group(1)), int(match.group(2)), match.group(3)
        return None
    
    def search_by_time(self, target_cs: int, before: int = 0, after: int = 0):
        """
        按时间搜索行
        
        Args:
            target_cs: 目标时间（厘秒）
            before: -B 参数，返回前N行
            after: -A 参数，返回后N行
        
        Returns:
            list of (line_num, start_cs, delta_cs, text)
        """
        # 找到最接近的时间
        closest_idx = self._find_closest_time_index(target_cs)
        
        if closest_idx < 0:
            return []
        
        # 收集上下文
        start_idx = max(0, closest_idx - before)
        end_idx = min(len(self.time_index), closest_idx + after + 1)
        
        return self.time_index[start_idx:end_idx]
    
    def _find_closest_time_index(self, target_cs: int) -> int:
        """二分查找最接近的时间"""
        if not self.time_index:
            return -1
            
        import bisect
        times = [t[1] for t in self.time_index]
        pos = bisect.bisect_left(times, target_cs)
        
        if pos == 0:
            return 0
        if pos == len(times):
            return len(times) - 1
            
        # 比较左右哪个更接近
        left_diff = target_cs - times[pos - 1]
        right_diff = times[pos] - target_cs
        return pos - 1 if left_diff <= right_diff else pos
    
    def search_by_time_range(self, start_cs: int, end_cs: int):
        """按时间范围搜索"""
        return [
            entry for entry in self.time_index
            if start_cs <= entry[1] <= end_cs
        ]

# 使用示例
searcher = TimeSearcher(editor)
searcher.build_index()

# 搜索 153.78 秒附近，前后各2行
results = searcher.search_by_time(15378, before=2, after=2)
for line_num, start_cs, delta_cs, text in results:
    print(f"L{line_num}: [{start_cs/100:.2f}s +{delta_cs/100:.2f}s] {text}")
```

---

## 总结

| Feature | 可行性 | 难度 | 关键技术点 |
|---------|--------|------|-----------|
| 1. 双编辑器时间同步 | ✅ | ⭐⭐⭐ | cursorPositionChanged + 二分查找 |
| 2. 时间/文字分栏 | ⚠️ | ⭐⭐⭐⭐ | 双编辑器并排 或 SC_MARGIN_TEXT |
| 3. 多重 Ruler | ✅ | ⭐⭐ | SCI_MULTIEDGEADDLINE |
| 4. Ctrl+I 发送到 Chat | ✅ | ⭐ | QShortcut + selectedText() |
| 5. 剃刀工具 | ⚠️ | ⭐⭐⭐⭐⭐ | 自定义鼠标事件 + Marker/Indicator |
| 5.2 无时间轴行高亮 | ✅ | ⭐⭐ | Marker + QTimer |
| 6. 时间搜索 + -A/-B | ✅ | ⭐⭐ | 预建索引 + bisect |

## 建议实现顺序

1. **Phase 1** (基础): Feature 4, 6 — 快捷键和搜索功能
2. **Phase 2** (编辑器): Feature 2, 3 — 分栏显示和 Ruler
3. **Phase 3** (同步): Feature 1 — 双编辑器同步
4. **Phase 4** (高级): Feature 5, 5.2 — 剃刀工具

## 依赖

```
pip install QScintilla
```

PyQt5 + QScintilla 版本兼容性：
- PyQt5 >= 5.12
- QScintilla >= 2.11





