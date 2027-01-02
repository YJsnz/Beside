# 绘本答疑

[所属模块](../README.md) · `reader_qa`

依据可用页段和审核知识组织短答。

**验收目标**　没有证据时返回待补答信号。

## 动态回答

`dynamic_answer.answer_with_context` 使用配置的文本适配器，依据当前及已读原文回答。原句命中使用一次调用，改写在同一总时限内进行独立证据核验。核验失败、越界或缺少依据时转待答。服务端先重新鉴权并从可信书包构建上下文。

设备通过 `POST /v1/reader/answer` 发送 Bearer 设备凭据和 JSON。必填字段为 `profile_id`、`pack_id`、`segment_id`、`read_segment_ids`、`question_text`，可选 `assignment_id` 或 `delivery_id`，两者互斥。最多 64 个已读段编号、500 字问题和 8192 字节请求体。服务端从授权清单重建原文，在回答后再次检查权限。返回 `answered`、`pending` 或 `unavailable`，以及文本、引用编号和模型耗时。设备仍须核对当前会话后播报。接口不接收录音，已读编号来自设备报告。


## 审核知识存取

`reader_qa.reviewed_knowledge` 提供发布、撤销和检索函数，使用调用方提供的 PostgreSQL 连接，事务由调用方管理。迁移 005 保存精确书包、段落、原文、引文偏移和审核引用。发布方必须先从已校验的书包清单取得原文并确认审核权限。数据库验证引文与登记原文一致，不能独立证明首次提交的原文来自可信清单。

检索优先当前段，未命中时搜索同一书包其他段。不同答案冲突时返回澄清状态，未命中返回待补答状态。预约条目到发布时间才可检索，撤销后不能恢复，修订使用新编号。接口调用方负责身份与书包访问权限检查。

在隔离 PostgreSQL 中设置 `BESIDE_TEST_DATABASE_URL`，运行 `python -m unittest discover -s tests -p test_reviewed_knowledge.py` 验证。未配置数据库时数据库测试会跳过。

## 设备同步审核知识

`POST /v1/reader/knowledge` 接收设备凭据及 `profile_id`、`pack_id`，可选互斥的 `assignment_id` 或 `delivery_id`。服务端在同一事务中核对书包权限、已发布状态和段落原文，返回当前有效的审核条目。超出导出上限时拒绝返回不完整结果。发布与撤销仍须由可信审核流程调用内部函数。

设备 `KnowledgeCache` 按孩子、书版、包和来源隔离缓存。刷新后删除已撤销条目，权限拒绝时清空对应缓存。离线期间设备无法即时获知服务端撤销，缓存默认一小时到期，使用前仍须核对本地同步的书包权限。正文朗读可独立离线运行。
通过核验的改写响应额外携带 `answer_kind=grounded_rewrite`，并保留引用。模型核验可能误判，仍需真实问题集评估。
## 动态回答语音部署

设备端开启 `remote_voice`，服务端将 `BESIDE_TTS_VOICE_ID` 绑定至当前书包的音色标识。仅在授权范围内使用对应音色。语音流协议见 [跨端约定](../../../../../contracts/README.md)。采用单进程或按设备固定路由，避免 90 秒单次票据跨进程失效。

本地合成使用 `BESIDE_TTS_BACKEND=zipvoice`。在服务 Python 环境另外安装 `sherpa-onnx==2.0.4` 和 `numpy`。从 [ZipVoice 官方说明](https://k2-fsa.github.io/sherpa/onnx/tts/zipvoice.html) 获取 distill int8 中英模型及 Vocos。配置以下变量。

| 变量 | 用途 |
| --- | --- |
| BESIDE_ZIPVOICE_MODEL_DIR | 解压后的模型目录，含 encoder.int8.onnx 和 decoder.int8.onnx |
| BESIDE_ZIPVOICE_VOCODER | vocos_24khz.onnx 文件路径 |
| BESIDE_ZIPVOICE_REFERENCE | 私有参考 JSON 路径，含 id、audio、text、sha256、sampleRate、channels、sampleWidth、frames。audio 指向同目录内 PCM16 WAV，text 与录音一致 |
| BESIDE_ZIPVOICE_REFERENCE_SHA256 | 可选的独立 SHA-256 固定值，64 位十六进制。配置后参考音频和清单必须与该值一致，部署时从已核验的授权文件计算 |
| BESIDE_ZIPVOICE_THREADS | 1 至 16，开发机实测使用 6 |
| BESIDE_ZIPVOICE_STEPS | 2 或 4，先比较延迟与听感再选用 |
| BESIDE_ZIPVOICE_CACHE_PHRASES | 可选 JSON 字符串数组，例如 `["我们一起读故事。", "继续读故事吧。"]`。最多 32 条，每条为不超过 48 字的通用单句。仅这些短句允许在内存缓存和启动后预合成。 |

### 固定参考版本

`ops/server/zipvoice-reference-profile.json` 记录 `pond-child-v2` 测试样音摘要、原始已确认试听摘要和从原声截取的 2.90 秒参考摘要。第二版只替换纸船答案第二段，合成条件仍使用原始试听的前缀。此关联用于复现实验，不能证明模型输出与选定童声完全一致。

在项目根目录用实际持有的私有第二版样音创建新目录。工具校验两个输入和派生音频摘要，拒绝覆盖已有目录。

```powershell
python -B ops/server/provision_zipvoice_reference.py --source lab/voice/reference/approved-storyteller.wav --review-sample private/pond-child-v2/answers/answer-002.wav --output private/zipvoice/profile-pond-child-v2
```

将 `BESIDE_ZIPVOICE_REFERENCE` 指向新目录的 `reference.json`，将 `BESIDE_ZIPVOICE_REFERENCE_SHA256` 固定为配置文件中的 `referenceSha256`。私有样音不提交仓库。该工具不授予发布权，真实音色和完整朗读仍需现场验收。

配置的短句、参考音频和文本、模型文件信息、线程数或合成步数变化时，下一次请求会清空旧短句缓存。未配置的回答和失败的合成结果不进入缓存。使用四步和固定的 2.90 秒参考时，可在独立进程运行 `python -m software.server.app.ai.reader_qa.zipvoice_benchmark` 比较预热模型的未命中和预合成命中耗时。该计时不包含网络、设备播放和人工听感验收。

从仓库根目录执行 `python -m software.server.app.ai.reader_qa.zipvoice_preview --text "纸船漂向荷叶旁边。" --output private/preview.wav`。使用新路径。按句生成后分帧发送，首句长度会影响首声。原生推理超时后可能继续占用模型锁，直至本句计算完成。

若已有兼容语音服务，选择 `BESIDE_TTS_BACKEND=http`，配置完整 HTTPS 语音接口地址 `BESIDE_TTS_URL`、密钥 `BESIDE_TTS_KEY`、模型名 `BESIDE_TTS_MODEL` 和获授权的声音编号 `BESIDE_TTS_VOICE`。此模式会向配置的服务发送回答文本。供应商须输出 24 kHz 单声道 PCM16LE。密钥及私有音频均不入库。
