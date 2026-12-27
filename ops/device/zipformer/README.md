# K1 Mini Zipformer RKNN 部署

本次使用 RK3568、Ubuntu 24.04、板载 RKNN Runtime 2.3.2。模型部署到
`~/Code/BesideReader/.models/zipformer-rk3568-v1`，包含官方示例程序、
`model/` 下的三个 RKNN 文件、词表和测试音频。模型与第三方二进制不提交 Git。
正式阅读程序可显式创建 `ZipformerRecognizer`，默认不会启动录音或访问云端。

## 重建

参考[瑞芯微 Zipformer 示例](https://github.com/airockchip/rknn_model_zoo/tree/837db8e992815ff8647eadb709f07067f4bc3a71/examples/zipformer)，
本次固定仓库提交 `837db8e992815ff8647eadb709f07067f4bc3a71`。转换使用
[RKNN Toolkit2 v2.3.2](https://github.com/airockchip/rknn-toolkit2/tree/v2.3.2)，
在 x86_64 Linux 或 WSL 的独立 Python 环境中安装对应 wheel。使用 Python 3.12、
NumPy 1.26.4、CPU 版 PyTorch 2.4.0、setuptools 75.8.2。安装其他依赖时遵守 wheel 的依赖要求。
准备三个 ONNX 文件，下载地址见上游 `examples/zipformer/model/download_model.sh`。

在仓库根目录运行以下命令，路径替换为本机实际目录。

```sh
RKNN_PYTHON=/path/to/venv/bin/python bash ops/device/zipformer/convert.sh /path/to/zoo /path/to/onnx /path/to/rknn
bash ops/device/zipformer/build.sh /path/to/zoo /path/to/build
```

编译需要 `aarch64-linux-gnu-gcc` 和 `aarch64-linux-gnu-g++`。可用
`CROSS_PREFIX` 指定其他编译器前缀。脚本链接上游静态音频和特征库，运行时使用板端
`librknnrt.so`。转换脚本遇到已有输出会停止，避免覆盖现有模型。

核对 SSH 目标和板卡型号后，将可执行文件放入独立模型目录根部，三个 RKNN 文件、
上游 `model/vocab.txt` 和 `model/test.wav` 放入其 `model/`。传输前后比较 SHA-256。
在模型目录运行以下命令检查样音。上游示例在部分错误下也会返回 0，必须检查输出文本标记。

```sh
./rknn_zipformer_demo model/encoder-epoch-99-avg-1.rknn model/decoder-epoch-99-avg-1.rknn model/joiner-epoch-99-avg-1.rknn model/test.wav
```

## 使用范围

`ZipformerRecognizer(root).transcribe(pcm)` 接受最多 30 秒、16 kHz 单声道
S16_LE PCM。WAV 通过 Linux 内存文件描述符交给示例程序，不写入录音文件。超时或缺少
结果标记时抛出异常。模型每次调用重新加载，适合验证和短句批处理。常驻流式识别、
端点检测、播放互斥和阅读会话接入仍待实现。识别文本可能有同音字错误，需经过证据检索。
