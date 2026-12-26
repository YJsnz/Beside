# 音频播放

[所属模块](../README.md) · `player`

按段播放、调速、暂停和定位，报告实际时长。

**验收目标**　暂停期间不计时，变速后仍能正确恢复位置。

## 暂停与恢复

PlaybackController 接收 PCM WAV 和输出 sink，调用 start 后通过 step 分块输出。将短按监听键事件传给 handle_button 可切换暂停和恢复。position_frames 指向下一帧，played_frames 和 elapsed_seconds 只累计成功输出的帧。当前控制器使用注入的输出端，实际扬声器播放需接入音频输出适配器。

## 切段与结束

NavigationController 按有序段落复用 PlaybackController。短按前段或后段从相邻段开头播放，首尾边界保持当前位置。暂停状态切段后仍保持暂停。短按结束键先通过 ProgressStore 原子保存断点和事件，成功后停止输出，保存失败可重试。调用方需提供唯一事件 ID 和递增序号。
