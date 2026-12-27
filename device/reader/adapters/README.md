# 硬件适配

[所属模块](../README.md) · `adapters`

把读卡、GPIO、音频及相机输入转换为统一事件。

**验收目标**　重复刷卡不重复开启阅读会话。

## PN532 只读适配器

在 K1 Mini 工程根目录运行 `python3 -Bu device/reader/adapters/pn532.py --seconds 30`。默认使用 `/dev/i2c-3`、地址 `0x24`，需要当前用户可访问总线。一次只启动一个读卡进程。依次放 A、移开、放 B、移开、放 A，预期匿名编号为 1、2、1。编号仅在该进程内有效。断线输出 offline，恢复输出 recovered，结束时仍离线返回 1。

会话层应在独立轮询线程复用同一个 `Reader`。同步调用 `poll()` 返回新出现的 UID 字节或 None，直接换卡立即上报，连续两次无卡后才允许同卡再次上报。遇到 OSError 应退避重试，下次调用自动重新打开，保留上次卡号。退出时调用 `close()`。不要记录 UID 或将其作为授权凭据。此入口只验证设备输入，尚未接入阅读会话。

## ALSA PCM 输出

`AlsaPcmOutput` 通过 aplay 向指定 ALSA 设备输出 S16_LE PCM，默认使用 USB 声卡。采样率和声道数必须与输入一致。将实例作为播放控制器的 sink，暂停时依次暂停控制器并调用输出的 `pause()`，恢复时先调用输出的 `resume()`，再恢复控制器。结束时调用 `close()` 或使用上下文管理器。

暂停会排空已写入的音频并关闭声卡，恢复会重新打开。写入失败会抛出异常，已写入管道不代表声音已到达扬声器。阅读导航已自动调用输出生命周期。可在离线阅读命令中指定 --alsa-device，默认采样率 22050、单声道，可用 --alsa-rate 和 --alsa-channels 调整。所有段落必须匹配配置。

## ALSA 麦克风采集

`AlsaPcmInput.capture(seconds, cancel=event)` 使用 arecord 从默认 USB 声卡采集 S16_LE PCM，默认 16 kHz 单声道。返回指定时长的完整帧，单次最长 30 秒，PCM 上限 32 MiB。可传入 threading.Event 取消。取消、超时或设备失败时丢弃部分音频并释放进程。采集结果仅返回内存字节，调用方负责及时丢弃，未经授权不得保存或上传。

这是有限时长采集接口。语音识别、实时流式处理、播放与收音互斥和回声验证仍需后续接入。
# ALSA 分块收音

`AlsaStreamingInput.chunks()` 从 ALSA 设备读取 16 kHz 单声道 S16_LE 的 100ms 分块。调用方提前结束时须关闭迭代器，可用 `contextlib.closing`。设备故障、停流超时和取消均抛出异常，录音仅驻内存。
