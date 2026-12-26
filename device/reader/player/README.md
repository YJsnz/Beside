# 音频播放

[所属模块](../README.md) · `player`

按段播放、调速、暂停和定位，报告实际时长。

**验收目标**　暂停期间不计时，变速后仍能正确恢复位置。

## 暂停与恢复

PlaybackController 接收 PCM WAV 和输出 sink，调用 start 后通过 step 分块输出。将短按监听键事件传给 handle_button 可切换暂停和恢复。position_frames 指向下一帧，played_frames 和 elapsed_seconds 只累计成功输出的帧。当前控制器使用注入的输出端，实际扬声器播放需接入音频输出适配器。

## 切段与结束

NavigationController 按有序段落复用 PlaybackController。短按前段或后段从相邻段开头播放，首尾边界保持当前位置。暂停状态切段后仍保持暂停。短按结束键先通过 ProgressStore 原子保存断点和事件，成功后停止输出，保存失败可重试。调用方需提供唯一事件 ID 和递增序号。
## 长按调速与语音提示

长按前段键降低一档，长按后段键提高一档。档位为 0.75、1.0、1.25、1.5 倍，默认 1.0 倍，达到边界后保持不变。调速保留原段、源音频位置及暂停状态，切段后保留当前档位。播放按固定输出采样率进行 PCM 最近邻重采样，音高会随速度变化。输出时长按实际输出帧累计，断点按源音频位置记录。

`SpeedPromptPlayer(play_wav)` 加载 `prompts/` 下对应的离线中文 PCM WAV。将实例传给 `NavigationController` 的 `speed_callback`，即可在档位实际变化时调用 `play_wav(bytes)`。调用方负责连接音频输出、协调提示音与正文播放以及处理输出异常。四条提示由 Windows Microsoft Huihui Desktop 合成，可替换为同名 PCM WAV。
