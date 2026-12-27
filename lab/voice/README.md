# 本地语音问答探针

探针用于 K1 Mini 的离线基线验证，使用虚构书段和内存中的待答队列。正式阅读程序尚未接入此探针。

在项目根目录运行以下命令可先检查文本问答。

```sh
python3 -B lab/voice/probe.py --text '小船为什么停下来'
python3 -B lab/voice/probe.py --text '月亮上有几只大象'
```

现场测试需要本机安装 Vosk、准备中文模型、安装 ALSA 的 arecord 和 aplay，并连接 USB 声卡。模型可参考 [Vosk 官方模型表](https://alphacephei.com/vosk/models) 中的 `vosk-model-small-cn-0.22`。将依赖安装在隔离环境中，通过该环境的 Python 运行。

```sh
python3 -B lab/voice/probe.py --record --model /path/to/vosk-model-small-cn-0.22
```

模型加载后播放短提示音，随后采集 5 秒。听到提示音再说“小船为什么停下来”。录音仅在内存中处理，不上传。终端会显示转写文本和问答状态，请勿用真实儿童信息进行测试。可用 `--device` 指定 ALSA 设备。该测试在录完后转写，未测流式端点或语音播报。未匹配问题只进入本次运行的内存队列。

## K1 Mini 阅读闭环实测

```sh
python3 -B lab/voice/loop_check.py --run --model .models/zipformer-rk3568-v1
```

需在有完整项目和 USB 声卡的 K1 Mini 上运行。先播放原创测试故事，听到短提示音后说“纸船漂向哪里”，保持安静等待答案和正文续读。录音只在内存处理。答案使用测试书包中与审核文本一致的预录音频，未命中时不播答案。运行结束输出端点、识别文本、检索状态和续读位置。临时书包与数据库在退出时清理。

要验证动态答案，先按[部署说明](../../ops/device/tts/README.md)安装本地合成模型，再增加参数。

```sh
python3 -B lab/voice/loop_check.py --run \
  --model .models/zipformer-rk3568-v1 \
  --tts-root .models/sherpa-tts-aishell3 --speaker 10
```

合成期间正文保持暂停。切换阅读身份或段落时丢弃答案，播放期间检测到变化会停止输出。试听音色只针对当前候选说话人。

## 选定童声的预生成音频实测

```sh
python3 -B lab/voice/loop_check.py --run --approved-voice \
  --model .models/zipformer-rk3568-v1
```

先听开场，提示音后说“小船在哪里”，随后保持安静。测试包从已确认的合成参考音频提取连续片段，播放匹配答案后从原位置续读。由于测试参考只有两句，答案与续读会重复部分内容。未命中时保留待答结果并续读，不自动切换音色。录音仅在板端内存处理。此模式不能合成新的答案文本。

## NFC 到朗读问答的现场检查

```sh
python3 -B lab/voice/full_reading_check.py --run \
  --model .models/zipformer-rk3568-v1
```

贴近一张测试圆贴后临时绑定书包并开始朗读。登记仅在本次进程内有效，不改写标签。默认播放已有的完整三页《池塘纸船》，约 15 秒，使用该书原有合成音色。可直接问当前页，例如“纸船漂向哪里”。识别命中后播放该页对应的预录正文作为答案，再从原位置续读。其他问题进入待答。录音仅在内存处理，测试书包与数据库在退出后清理。

此检查在朗读时同时采集麦克风，先测量约 1.2 秒的声学泄漏，再用持续能量超阈值触发打断。该实验门限无法消除回声或区分所有环境声音。现场需验证误触发、漏检和恢复效果。增加 `--story reference` 可运行先前的童声参考测试，两句会重复三遍。

## 完整故事逐句跟读录音计划

运行 `python lab/voice/prepare_full_story.py <新目录> --mode follow --rights-scope <实际授权范围> --expires-at <实际到期时间>` 生成独立跟读版。每句单独录音，保留原页码。`knowledge.json` 的段落编号与该版书包一致，可用于内部验证。默认 `listen` 模式保留原分段。录音、审核和授权仍需按实际来源完成，计划不会生成童声音频。
