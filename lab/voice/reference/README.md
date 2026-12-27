# 已确认的童声试听参考

用户确认此段连续原声收尾自然可用。原始试听末尾的重复“摇呀摇”较生硬，保留第一个“摇”并淡出。文本、格式、摘要和编辑参数记录在 [清单](approved-storyteller.json)。

这是 Sound 生成的合成试听音频。其继续生成所需的私有参考文件保留在开发机，未提交到仓库。K1 Mini 可以直接离线播放 WAV。设备端 AISHELL-3 模型无法据此复制此音色，动态答案仍需另行解决音色一致性。参考文件仅用于实验室试听，正式业务不得依赖 `lab`。

在 K1 Mini 上从仓库根目录试听。

```sh
aplay -q -D plughw:CARD=Device,DEV=0 lab/voice/reference/approved-storyteller.wav
```

运行 `python3 -B -m unittest discover -s tests -p test_voice_reference.py -v` 可校验参考文件。

## 预生成答案测试包

从项目根目录运行以下命令，生成新的本地测试 ZIP。

```sh
python3 -B lab/voice/build_prepared_demo.py /tmp/approved-voice-demo.zip
```

测试包正文使用完整参考音频，固定答案取两句之间停顿后的连续原声。答案文本为“你看，小船在河面上轻轻摇。”。构建时核对参考文件摘要与音频格式，输出已存在时拒绝覆盖。安装后可通过[预生成答案索引](../../../content/storypack/prepared-answers.md)播放。此包仅供链路验证，未提供任意文本合成能力，也未获得正式内容发布授权。
