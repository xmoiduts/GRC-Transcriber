新增ad-hoc transcribe功能，用于听写单段短小音频，无需复杂打轴功能，人工打。


现在 webm/opus 音频格式不支持copy, 需要占用编码时间，原因：
1. 白名单未开放opus编码格式和webm容器格式；
2. webm/opus 不一定带有音频码率信息，无法简易四则运算获得每个切片的音频尺寸；
需要重新设计面向vad/手切的音频重编码判定器。
# 修复方法：
对每个切片：
纲要：音质码率不低于128kbps（soft limit），上不封顶；音频时长不超过~10分钟（soft limit）; 音频大小不超过25MB（hard limit）和不超过15MB（soft limit）
  估算切片最长时长： soft limit / 音质码率 = ~15min
  切片超此时长：... （不应该在音频判断器中实现处理逻辑，这是切片器的事）
  切片不超此时长：
    遍历真实音频帧，计算真实音频体积：
      超hard limit：直接重编码；
      不超hard limit：直接copy：
        aac: -> m4a
        opus: -> webm # mp3 格式可能被whisper api拒绝，虽然文档显示支持。