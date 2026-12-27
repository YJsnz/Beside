# K1 Mini 离线中文语音合成

使用 [Sherpa-ONNX VITS](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/vits.html) 的 AISHELL-3 中文模型，CPU 推理。模型提供 174 个说话人，默认编号 10 仅为待试听的候选。模型、虚拟环境和原始音频不进入 Git。

在 Ubuntu 上准备 `python3`、`python3-venv`、支持 `--python` 的 `python3-pip`、`curl` 和 `sha256sum`。从仓库根目录安装到新的绝对路径。

```bash
bash ops/device/tts/setup.sh "$HOME/Code/BesideReader/.models/sherpa-tts-aishell3"
BESIDE_TTS_ROOT="$HOME/Code/BesideReader/.models/sherpa-tts-aishell3" \
  python3 -B -m unittest discover -s tests -p test_sherpa_tts.py -v
```

已存在的目录不会被覆盖。安装失败后保留现场供检查，重新安装时使用新目录。离线环境可提前准备匹配架构的 Python wheels 和上游模型，按脚本中的校验值和版本安装。脚本需要联网访问 GitHub 与 Python 包源。

模型来自 [上游发布包](https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models)，训练语料 [AISHELL-3](https://openslr.org/93/) 采用 Apache 2.0 许可。使用前核对上游模型及依赖的最新许可和署名要求。模型输出是合成音色，具体音色和自然度须现场试听。

本机验证使用 Ubuntu 24.04.5、CPU 两线程和 USB 声卡。模型报告 8 kHz 输出，播放端通过 ALSA `plughw` 转换。首次加载约 8 秒，建议常驻。长句会分段合成，具体延迟随文本和设备负载变化。
