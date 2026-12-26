# 音频播放

[所属模块](../README.md) · `player`

按段播放、调速、暂停和定位，报告实际时长。

**验收目标**　暂停期间不计时，变速后仍能正确恢复位置。

## 暂停与恢复

PlaybackController 接收 PCM WAV 和输出 sink，调用 start 后通过 step 分块输出。将短按监听键事件传给 handle_button 可切换暂停和恢复。position_frames 指向下一帧，played_frames 和 elapsed_seconds 只累计成功输出的帧。当前控制器使用注入的输出端，实际扬声器播放需接入音频输出适配器。