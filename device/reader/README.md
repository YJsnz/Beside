# 机器人运行程序

[设备需求与五键规则](../README.md) · [通信](../../contracts/README.md) · [模拟器](../simulator/README.md)

规划为一个 Linux 用户态应用，Python 负责会话与调度。语音、定位或播放中的性能瓶颈经测量后再决定是否下沉 C++。入口只负责装配以下模块。

| 规划模块 | 职责 |
| --- | --- |
| adapters | PN532、GPIO、灯、音频和摄像头适配，输出刷卡、按键和采集事件 |
| session | 唯一负责当前儿童、绘本、阅读来源、段落、模式和打断恢复。切换孩子先关闭旧会话 |
| library | 书贴与版次映射、资源下载、校验、安装、回滚及离线可用性 |
| player | 播放、变速、切段、断点和暂停，统一报告实际播放时长 |
| location | 融合播放位置、朗读对齐及静默翻页结果。低置信时保持原位置，允许按键修正 |
| speech | 语音端点检测、识别、朗读对齐、普通音色合成和录音。受 session 协调使用音频设备 |
| dialogue | 依据当前页段检索、按证据请求改写、离线回答、记录待答和取消过期轮次 |
| planner | 解析家庭计划和班级分配，提供可选来源。后续增加周计划、未读和休息提醒 |
| storage | SQLite 事务保存档案、资源索引、断点、会话和待发队列 |
| sync | HTTPS 拉取变更与补传，WSS 处理通知。先应用授权变更再恢复投递 |

首个可验证流程是让模拟器加载《小舟等风》，选定孩子和阅读来源，读第二页、暂停、断网、恢复并结束。硬件输入只触发事件，不能自行改写任务完成状态。
# 设备运行协调

`runtime.ReaderRuntime` 在阅读线程接收 PN532 原始 UID，通过登记表查书并复核当前孩子和书版权限。调用方提供可信书版解析、每次打开生成唯一会话 ID 的 `OfflineReader` 工厂、待答存储、采集取消和同步播放回调。未登记的卡不会自动绑定。换书保存旧进度，恢复时由 `choose()` 明确选择。每次阅读和语音识别边界复核权限，撤权后停止当前书。

宿主循环调用 `step()` 输出正文，使用 `set_mode()` 切换听读和跟读，调用 `ask()` 处理主动提问。播放回调应在音频排空后返回，动态客户端负责服务端问答。所有操作须在同一阅读线程串行执行。设备采集、回声消除、选定童声音频和实际网络配置仍由宿主接入并单独真机验收。

`ask()` 默认从当前安装包装配选定童声答案播放器。正文音色标识、答案索引和音频摘要须匹配。动态答案也须命中同音色录音；缺失时抛出明确错误并恢复正文。其他经过授权的输出设备可通过 `answer_player_factory` 注入。

宿主可通过 `answer_player_factory` 注入 `make_hybrid_answer_player`，显式传入已授权的常驻 `tts` 和匹配的 `tts_voice_id`。播放器优先使用审核录音，缺少对应录音时流式合成回答。书包 `narrationId`、所选 `voice_id` 和合成器声明的音色编号须一致。宿主须实际核验模型音色及使用授权，编号本身无法证明音色。没有匹配模型时保持预录模式。损坏的录音和播放错误不会触发重复播报。

可通过 `knowledge_cache` 注入 `KnowledgeCache`，在联网时调用 `refresh_knowledge()` 获取当前授权书版的已发布问答。配置缓存后，提问只使用未过期的缓存。书版撤权会清空缓存。刷新可能阻塞，应由宿主安排在适合的时机执行。

`loop.ReaderLoop` 将 NFC 轮询、正文步进和主动提问串行调度。宿主选定孩子后，传入 PN532、识别器及创建 `SpeechMonitor` 的工厂，调用 `run(stop_event)`。监听音频只保存在有界内存，检测到发声后保留起音并交给提问流程，换书会丢弃旧触发。循环退出关闭 NFC 和阅读会话，识别器及合成器由宿主管理。能量阈值需要在实际音频设备上校准，当前不提供声学回声消除，误触发和漏检须现场验收。

登记的孩子身份卡可通过 `scan()` 选择已授权孩子。切换时关闭旧书并保存进度，重新刷书卡后选择续读。未知或未授权身份不会改变当前会话。

`host.make_alsa_reader_factory()` 创建可传给 `ReaderRuntime.reader_factory` 的工厂。它按书包验证 S16_LE 格式，为每次阅读创建独立会话和 ALSA 输出，关闭阅读器时释放输出。每包各段须使用相同采样率和声道。暂停会排空 ALSA 缓冲，实际暂停延迟需用扬声器测量。

逐句跟读时可为 `ReaderLoop` 传入 `follow_microphone`。每句播完后先排空正文，再异步采集跟读；只在规范化文本完全一致时自动进入下一句。识别器未提供置信度时不生成发音评分。超时、换书和切换模式会取消旧采集。未传麦克风时仍可由宿主调用 `submit_follow()` 提交带置信度的结果。

## 可选的同步回声处理

`audio_pipeline.EchoAudioPipeline` 将带时间戳的 ALSA 播放、采集、SpeexDSP 和 `SpeechMonitor` 装配在一起。宿主测得偏移后，创建 `EchoAudioPipeline(capture_device=..., capture_offset=..., output_offset=...)`。将其 `output_factory` 传给 `make_alsa_reader_factory` 和 `make_hybrid_answer_player`，将 `monitor_factory` 传给 `ReaderLoop`。答案播放也须使用同一输出工厂。默认运行路径保持原有音频设备配置。

偏移单位为秒，使用单调时钟。K1 Mini 已验证合成回声的时间轴到 SpeexDSP 的衰减。实际 USB 设备的漂移、回声路径、双讲、漏检和误触发需现场测量后启用。缺少参考时采集直通，不能据此认定现场回声验收通过。

## 伴读宿主启动

[配置示例](../../ops/device/reader-config.example.json)仅含虚构标识。复制到本机 `*.local.json` 后填写实际路径、已登记卡片及声卡名称。相对路径以配置文件目录为准。卡片登记只识别身份，阅读许可仍由同步副本决定。

先运行 `python3 -m device.reader.serve --config /path/device.local.json --check` 检查已授权书包、音色标识和识别模型文件。随后用 `--run` 开启设备。可加 `--control-stdin`，在本地终端输入 `listen`、`follow`、`pause`、`resume` 或 `stop`。跟读需要每段对应一句的书包。有历史进度时自动续读。NFC 断线会退避重试。

同步副本须由可信认证流程按[阅读授权约定](sync/README.md)提供。现有服务端同步协议仍需联调。默认离线使用已审核录音及可复用正文。配置 `api_url` 并通过环境变量 `BESIDE_DEVICE_TOKEN` 提供设备凭据后，可请求在线答案。只有已核验授权与音色一致的本地模型才配置 `tts`，字段为 `python`、`model_dir`、`speaker`、`voice_id`。现有 Sherpa 适配器使用 AISHELL-3 格式，所选童声尚无可用的动态模型。

`echo` 默认为空。现场测得时钟偏移后可设置 `capture_offset` 和 `output_offset`，单位秒。回声消除的双讲效果仍须用真实声卡验收。日志仅输出状态，不包含问题文本和卡片 UID。
