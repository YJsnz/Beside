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
结果标记时抛出异常。批处理适配器每次调用重新加载模型，适合验证和短句批处理。
常驻增量接口见下节。识别文本可能有同音字错误，需经过证据检索。

## 常驻增量识别

构建脚本同时生成 `rknn_zipformer_stream`。将它放到模型目录根部并赋予执行权限。
程序复用上游 RKNN 缓存和贪心解码函数，因此构建时须使用上面固定的上游提交。
Python 调用 `ZipformerStream(root)` 后用 `start()` 开始一轮，按顺序
`feed(pcm)`，最后 `finish()`。每次 feed 返回累计候选文本，结束时补齐尾块。
`cancel()` 丢弃本轮状态。使用上下文管理器或调用 `close()` 释放模型进程。

输入为 16 kHz 单声道 S16_LE PCM，单轮最长 30 秒。模型只在工作进程启动时加载。
超时或协议错误会关闭工作进程，调用方需重新创建实例。接口同步串行执行，取消不能
打断正在执行的 feed。端点检测、会话轮次校验和播放互斥由会话层负责。

在 K1 Mini 上设置 `BESIDE_ZIPFORMER_ROOT` 为模型目录，然后运行
`python3 -B -m unittest discover -s tests -p test_zipformer_stream.py -v`。
未设置环境变量时跳过 NPU 样音测试。测试使用上游样音，验证取消后重开、不同分块和
批处理结果一致。
