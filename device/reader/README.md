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

`ask()` 默认从当前安装包装配选定童声答案播放器。正文音色标识、答案索引和音频摘要须匹配。缺少匹配录音和合成器时报告 `answer_audio_unavailable` 并恢复正文。其他播放错误继续显式抛出。经过授权的输出设备可通过 `answer_player_factory` 注入。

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

先运行 `python3 -m device.reader.serve --config /path/device.local.json --check` 检查已授权书包、音色标识和识别模型文件。随后用 `--run` 开启设备。可加 `--control-stdin`，在本地终端输入 `listen`、`follow`、`pause`、`resume` 或 `stop`。跟读需要每段对应一句的书包。有历史进度时自动续读。NFC 断线会退避重试。 同书有多个授权来源时，使用 source_next、source_previous、source_confirm、source_cancel 选择或取消。终端显示来源类型和序号，确认时重新核对授权。

首次接入时，设置 `api_url`、设备凭据环境变量 `BESIDE_DEVICE_TOKEN`，并令 `scope` 等于设备绑定 ID。运行同一入口的 `--prepare` 刷新阅读授权并下载、校验和安装对应书包。家庭计划书包校验成功后向服务端确认该次投递就绪，确认失败可重新执行。再执行 `--check`。只刷新授权可用 `--sync`。准备须单进程执行，失败保留已安装版本及可续传缓存。授权到期后拒绝阅读。

同步副本须由可信认证流程按[阅读授权约定](sync/README.md)提供。自由阅读、家庭计划和班级任务来源已接入宿主，同书多来源需明确选择。启动前需配置已选孩子或扫描身份卡。默认离线使用已审核录音及可复用正文。配置 `api_url` 并通过环境变量 `BESIDE_DEVICE_TOKEN` 提供设备凭据后，可请求在线答案。只有已核验授权与音色一致的本地模型才配置 `tts`，字段为 `python`、`model_dir`、`speaker`、`voice_id`。现有 Sherpa 适配器使用 AISHELL-3 格式。配置 `remote_voice: true` 可启用同音色远程回答，须同时配置 `api_url`。设备仅在书包音色与 `voice_id` 一致时请求票据。播放器优先使用审核录音及正文，缺少音频时使用本次动态回答票据流式合成。完整流可在有界内存中复用，每次复用仍须重新问答取得票据。没有票据时可使用已配置的同音色本地模型。网络失败或断流会停止播放，未完成的音频不会缓存。

`echo` 默认为空。现场测得时钟偏移后可设置 `capture_offset` 和 `output_offset`，单位秒。回声消除的双讲效果仍须用真实声卡验收。日志仅输出状态，不包含问题文本和卡片 UID。

可选的 `speech_monitor` 用于调整主动提问的检测阈值。纸船样例在本次 K1 Mini 和 USB 声卡联测时使用 `{"floor": 800, "multiplier": 1.8, "consecutive_blocks": 4}`。`floor` 为 PCM RMS 下限，`multiplier` 为校准基线倍数，`consecutive_blocks` 为连续超阈值的采集块数。默认分别为 650、2.5、4。更换声卡、音量或摆位后需重新验证误触发和漏检。该配置同样作用于启用回声处理的路径。

宿主将开书、累计进度、覆盖区间、提问次数和结束事件写入 `state_dir/reading-journal.sqlite3`。跟读示范不计入阅读时间。队列仅保存事件元数据，重启后可继续读取。运行 `--upload` 会先刷新授权，再补传一个批次。事件关联开书时的授权 ID，撤销后重新授权也不会上传旧会话。未获准事件留在本地等待处理。默认使用手动同步。

配置 `sync_interval_seconds` 为 30 至 300 秒可启用后台刷新和补传。网络失败会退避重试，阅读线程继续使用未过期授权。退出时等待同步任务释放资源。未配置时保持手动同步。
# 设备首次配对

服务端先由可信运维流程为已登记设备签发出厂凭据，凭据仅保存到设备私有文件。服务端须配置随机的 `PAIRING_CODE_HMAC_KEY`。设备输入需先映射到 Linux input event 和确认键码，实际接线与键码需在板端核验。

在设备仓库根目录运行以下命令，替换路径和设备编号。数字音频目录包含同一音色的 `0.wav` 至 `9.wav`。家长在正式看板的家庭设备页输入设备编号和播报的八位码，随后按设备确认键。

```bash
python3 -m device.reader.pairing --api-url https://服务域名 \
  --device-id 设备编号 --factory-token-file /私有目录/factory-token \
  --credential-file /私有目录/device.json --input-device /dev/input/eventX \
  --key-code 设备键码 --digits-dir /数字音频目录 --audio-device default
```

台架调试可用 `--console` 显示配对码，正式设备应配置数字音频。确认成功后设置 `BESIDE_DEVICE_CREDENTIAL_FILE` 为上述凭据文件路径，再启动已有 `serve` 的准备、同步和阅读命令。读取时使用绑定编号作为本地作用域。私有文件权限应为 0600，所在目录为 0700。不要将凭据提交到仓库或粘贴到日志。已有凭据的设备须先走解绑与清理流程。
