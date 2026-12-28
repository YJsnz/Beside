# 跨端协议草案 v1

[项目总览](../README.md) · [设备](../device/README.md) · [服务端](../software/server/README.md)

机器人、鸿蒙家长 App、鸿蒙教师 App 分别主动连接同一个服务端。设备有出网能力即可，家长和老师可在外地使用。手机与设备之间不要求同一局域网，不在家庭路由器上开放端口。[角色与绑定流程](../software/server/relationships.md) 决定每一次连接可以获取的数据。

## 通道分工

| 通道 | 承载 | 失效时 |
| --- | --- | --- |
| HTTPS JSON | 登录、配对、授权、发布任务、变更拉取、批量事件和回执 | 带幂等标识重试，设备先落 SQLite |
| WSS（加密 WebSocket） | 机器人常连、两款 App 前台连接。双向传心跳、在线状态、变更提示及临时问答控制 | 退避重连并补拉；长连接不可用但 HTTPS 可用时，建议每 30 秒拉一次，关键操作立即拉 |
| HTTPS 文件传输 | 通过短时受限地址下载 StoryPack、断点续传及上传获准媒体 | 分块恢复并校验，损坏或过期重新申请，完整安装后才切换 |
| 鸿蒙后台通知 | App 不在前台时，建议通过 Push Kit 提醒有新任务、待答或留言 | 通知只是提示，打开 App 重新鉴权、同步收件箱 |

首版统一用 WSS 处理在线双向交互，替换早期 SSE 方案。暂不部署独立消息代理。所有业务写入以 PostgreSQL 提交结果为准。实时通知可丢，已提交的任务可以重新拉取。参考 [WebSocket 协议](https://www.rfc-editor.org/rfc/rfc6455)、[连接鉴权与消息校验](https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html) 和 [华为 Push Kit](https://developer.huawei.com/consumer/cn/hms/huawei-pushkit/)。

### 示例 · 老师布置一本书

```mermaid
sequenceDiagram
  participant T as 教师鸿蒙 App
  participant S as 业务服务
  participant D as 机器人
  participant P as 家长鸿蒙 App
  T->>S: HTTPS 发布任务和目标班级
  S->>S: 校验任教关系，保存任务修订、个人分配、变更与待通知记录
  S-->>T: 已发布，返回修订号
  S-->>D: WSS 提示有变更
  S-->>P: 前台提示或后台通知
  D->>S: HTTPS 按游标取任务、版本和资源清单
  D->>D: 下载、校验、安装并保存本地游标
  D->>S: 回报该设备已准备
  D->>S: 选定孩子后上报开读、进度与结束
  S-->>T: 本班任务进度变化
  S-->>P: 家庭阅读记录变化
```

一份任务分配可以投递到多台已启用设备，分别记录已收到、下载中、已准备和失败。孩子的进度另计未开始、进行中、完成。只有设备回执才算送达，发布成功和在线状态都不能证明已经下载或读过。

### 在线、重连和即时问答

1. 设备通过 HTTPS 获取短期访问凭据，WSS 建连时认证，服务端按当前绑定分配可见范围。客户端不得自行订阅任意家庭或班级。账号、权限或绑定失效时终止对应订阅。推送及日志不带儿童姓名、问题原文、录音、令牌或签名地址。
2. 初始建议每 30 秒心跳，90 秒没有心跳则标记连接未知并显示最后同步时间。暂时断线按 1、2、4、8 秒递增并加随机抖动，上限 60 秒。在线状态和阅读事实分开，连接断开不触发未读判定。
3. 连接恢复后先验证绑定，接受撤销、权限和任务变更，再补传本地未确认事件，最后刷新提醒。旧绑定或被撤销的档案不得通过改写 ID 重投。每次建立连接、App 回到前台、收到提示和定期校准均按游标补拉。
4. 实时改写和追问使用独立 turnId。设备仅在本地命中证据且需要模型时发送必要文字、书籍版次和证据引用。服务端复核材料及权限后调用模型。收到取消、换书、换人或超时立即忽略迟到内容。断网不排队补播已过期的对话。儿童原音不随文字请求上传。

示意消息只通知需要刷新，不包含业务详情。

```json
{"type":"changes.available","scope":"assignments","notificationId":"notice-17"}
```

## 身份、版本和时间

- 设备语音读出短时有效配对码，管理员在 App 确认家庭，再通过设备实体键确认。每次配对产生新 bindingId，每个启用的儿童档案对应 profileId。设备身份从凭据解析，事件自带 ID 必须与当前授权关系一致。书贴 UID 仅作本地映射。
- 教师发布 taskId + revision，为具体孩子生成 assignmentId。会话固定任务修订和内容版。位置由 bookId、editionId、segmentId 定位，播放恢复另带 packRevision、语言、朗读版本和 offsetMs。共创引用相同正文锚点。
- 家庭计划用 familyPlanId + planRevision，与班级 assignmentId 互斥。自由阅读不带这两种来源。设备由同一下载器准备资源，按来源分别回执，阅读开始时固定来源。监护人确认推荐后走创建家庭计划接口，模型不能直接投递。
- 每次会话有独立 sessionId。事件的 eventId 首次生成后持久化，重试不变。服务端按 deviceId + eventId 去重，按 sessionId + seq 发现缺口。时间戳按 UTC 传输，服务器另记接收时间。设备时钟异常时标记待校正。
- 断点按家庭、儿童、书、版本和听法隔离。换设备时选最近可信记录，有冲突时保留候选让家庭选择。不能按最大页码覆盖主动重读。

## 最小接口

路径均相对 `/v1`，厂商和框架可换。以下是待实现的契约。

| 方法与路径 | 发起方 | 行为 |
| --- | --- | --- |
| POST /families，POST /families/{id}/children | 家长 | 建立家庭和孩子，同时创建管理员、监护关系。 |
| POST /families/{id}/invitations，POST /invitations/accept | 管理员、受邀成人 | 确定孩子范围、权限和接收人，接受时重查发起人资格。 |
| POST /v1/pairings，POST /v1/pairings/claim，POST /v1/pairings/{id}/confirm | 设备、家长、设备 | 发起、认领、本机按键确认。失败限次，过期须重来，只有本机完成最后一步才发绑定凭据。 |
| DELETE /v1/bindings/{binding_id} | 家庭管理员 | 无请求体。关闭指定绑定和档案，撤销凭据与书包授权，返回 binding_id 和 wipe_pending 状态。清理确认前禁止重新绑定。 |
| POST /v1/bindings/{binding_id}/wipe-confirmation | 原设备出厂凭据 | 设备完成本地清理后无请求体确认指定绑定批次，返回 binding_id 和 confirmed。旧确认重放不会改变后续绑定或清理状态。 |
| PUT /v1/bindings/{binding_id}/profiles/{child_id} | 家庭管理员且为该儿童监护人 | 请求仅含布尔值 enabled，返回 enabled 和 profile_id。重复启用返回原 ID，禁用返回空 ID；再次启用生成新 ID，旧档案不可补传。要求绑定有效且设备就绪。 |
| POST /classes，POST /classes/{id}/invites | 已核实教师、班主任 | 建班，生成可轮换的限时班码。 |
| POST /enrollments，POST /enrollments/{id}/approve，DELETE /enrollments/{id} | 监护人、班主任 | 申请、确认、退班。退班后关闭该次入班的可见范围。 |
| POST /tasks，PATCH /tasks/{id}，DELETE /tasks/{id} | 教师 | 按班级授权，更新带预期修订号，冲突时返回 409 和现版供确认。 |
| POST /v1/children/{id}/family-plans，GET /children/{id}/family-plans | 监护人创建、获准家人查看 | 无需班级，核验孩子、书包许可、页段和日期。带幂等标识，返回计划 ID 及修订。 |
| PATCH /v1/family-plans/{id}，DELETE /family-plans/{id} | 监护人 | 按当前修订更新或取消，历史会话保留原修订，变更经游标同步。 |
| GET /changes?cursor=… | 设备、应用 | 分页获取权限变更、任务、书目版本、答复及撤销标记。本地事务完成才推进游标。游标过期重新拉快照，保留未确认事件。 |
| GET /v1/packs/{pack_id}/assets/{sha256}?profile_id=… | 设备 | 仅下载授权清单内的摘要资源，支持单段 Range 续传，校验文件后返回。可带 assignment_id 限定班级任务，或 delivery_id 限定家庭投递，两者互斥。 |
| GET /v1/packs/{pack_id}/manifest?profile_id=… | 设备 | 返回已审核且未过期的清单。自由阅读须有该档案的精确书包授权；带 assignment_id 核对班级任务，带 delivery_id 核对家庭计划的当前有效投递，两者互斥，失败不回退自由阅读。家庭私有书包须匹配绑定家庭。 |
| POST /events/batches | 设备 | 逐条返回已接收、已重复、可重试、禁止或格式错误。前两种才视为同步成功。 |
| POST /v1/questions | 设备 | Bearer 设备凭据。JSON 包含 source_event_id、profile_id、pack_id、segment_id、question_text，可选 assignment_id。成功返回 question_id 和 created；同内容重传返回原 ID，冲突 409。权限失效 401 或 404，失败不确认出队。 |
| GET /v1/family-plan-deliveries?profile_id=… | 设备 | Bearer 设备凭据，分页返回当前有效家庭投递的 delivery_id、pack_id 和 next_cursor。可选 cursor、limit，下载时重新鉴权。 |
| POST /v1/family-plan-deliveries/{id}/ack | 设备 | Bearer 设备凭据，JSON 仅含 profile_id、pack_id。校验当前有效家庭投递后返回 delivery_id 和 status=ready；重复确认不更新时间。 |
| WSS /realtime，POST /deliveries/{id}/ack | 设备、应用 | 心跳、变更提示和临时会话；资源准备回执走 HTTPS，重复回执不回退状态。 |
| GET /questions，POST /questions/{id}/drafts，POST /drafts/{id}/review | 家长、教师、审核员 | 按范围列待办、提交补答、审核发布或退回。相同问题只建一个工单。 |
| POST /school-threads，GET /school-threads | 监护人、在任教师 | 按个人任务 assignmentId 或授权问题投递 questionDeliveryId 二选一，校验双方关系，返回或创建双方在该事项下的讨论。列表仅含当前有权参与的讨论。 |
| GET /school-threads/{id}/messages，POST /school-threads/{id}/messages | 讨论双方 | 分页读取、发送文字。按发送人和 clientMessageId 去重，任务取消后只读，撤回问题授权后拒绝访问。机器人无权读取。 |
| PUT /school-threads/{id}/read | 讨论双方 | 各自更新最后已读序号，旧序号不回退进度。已读不代表答复已审核。 |
| PUT /consents/{id}，DELETE /consents/{id} | 监护人 | 更新或撤回，返回新版本及受影响范围。同时使旧授权下的分享失效。 |
| GET /children/{id}/timeline，GET /children/{id}/weeks/{week} | 家长 | 时间线按日期、类型筛选和分页，报告提供时区、统计口径、数据截止时间。 |

只向已获许可的家庭服务同步问题文字。服务端独立判断能否给教师投递，不能信任设备声明的接收人。音频使用独立受控上传，禁止将原音、书贴 UID、密钥或孩子姓名写入通用事件和诊断日志。

[查看断网事件样例和八步联调脚本](../lab/scenarios/README.md)

### 阅读事件批量接收

服务端接收核心位于 [reading/events.py](../software/server/app/reading/events.py)。调用方必须先认证设备，使用凭据解析的 deviceId，禁止从请求体取设备身份。当前核心要求自动提交连接，每条事件独立提交。HTTP 鉴权与路由尚待接入。

事件字段为 event_id、session_id、profile_id、seq、kind、occurred_at、payload。标识为不含空白的可打印 ASCII，最长 128 字符。时间必须带时区，服务端转换为 UTC。每批最多 100 条。

| kind | 序号与负载 |
| --- | --- |
| started | seq 为 1，payload 包含 pack_id。可选 assignment_id 或 family_delivery_id，两者互斥。均未提供时须通过独立的自由阅读书包授权检查。家庭投递须匹配当前档案、孩子、家庭、书包和最新有效计划修订，且已就绪。后续事件重新核验家庭来源，撤销或修订后拒绝。 |
| coverage | seq 大于 1，payload 包含 segment_id、start_ms、end_ms，表示实际播放的段内音频区间，左闭右开。服务端核对已发布书包的段和时长，合并重叠区间。有效收听时长仍由 progress 或 ended 的累计 effective_ms 记录。 |
| progress、ended | seq 大于 1，payload 包含 segment_id、offset_ms、effective_ms，时间为非负整数。 |
| question | seq 大于 1，payload 为空对象。问题正文通过独立授权流程处理。 |

逐条返回 event_id 和 status。accepted、duplicate 可确认出队。retry 保留重试，forbidden 停止投递并检查权限，invalid 隔离排查，conflict 保留冲突记录。相同事件 ID 或会话序号的业务内容不一致时返回 conflict。会话汇总与结束状态由后续顺序处理负责。

服务端按会话序号重放连续事件前缀。缺号之后的事件先保存，补齐后重算。累计有效时长不能下降，位置允许后退。结束后继续上报、时长倒退或结束早于开始会标记异常序号，汇总保留异常前的有效状态。汇总与事件写入在同一事务中完成。

设备通过 POST /v1/events/batches 发送包含 events 数组的 JSON，使用 Authorization: Bearer 设备令牌。请求体上限 256 KiB，最多 100 条。接口返回 results 数组。凭据失效返回 401，格式错误返回 400，超限返回 413，服务不可用返回 503。部署时由 HTTPS 入口终止 TLS。每条写入事务再次核查凭据有效性。自由阅读须有当前设备档案对该精确书包版本的有效授权。每次补传重查授权，撤销后停止上报。授权由可信服务流程签发。

### 故障和冲突

事件存在缺口时先存已收项并请求补齐，汇总按序重算。重复 ID 携带不同内容时拒绝并记录冲突。暂时异常退避重试，授权拒绝停止投递并丢弃被撤回的敏感负载，格式错误隔离并显示可诊断原因。重连先收授权和任务撤销，再补传事件，最后核对提醒。离线期间已取消任务的阅读可保留家庭历史，不自动算作新任务完成。
# 伴读动态问答上下文

`reader_context.py` 从已授权且校验过的书包清单构建当前段和已读段上下文，保留书版与修订身份。模型输入只包含问题、段落编号和原文。当前段必须完整容纳，其他段按距离和字符预算整段加入。

设备只应发送书包标识、当前段、已读段编号和问题。服务端须重新鉴权，从可信书包重建原文。已读编号仅限制上下文，不能授予书包访问权。文本属于待分析数据，模型提示须要求忽略其中的指令。

## 伴读回答语音

启用远程语音的设备在 `POST /v1/reader/answer` 附带当前书包的 `voice_id`。只有已核验的回答、已授权的书包音色与已配置的服务音色一致时，响应才可附带 `voice_id` 和短期 `voice_ticket`。设备不能自行提交待朗读的文本。未启用时沿用原文本协议。

设备以相同的 Bearer 凭据向 `POST /v1/reader/voice` 提交仅含这两个字段的 JSON。服务端复核授权，返回 `application/octet-stream`，响应头 `X-Beside-Voice-Id` 必须匹配。每帧使用 4 字节无符号大端长度，后跟对应字节数的 24 kHz 单声道有符号 16 位小端 PCM。数据长度为偶数且不超过 32768。零长度表示正常结束，提前断流不得缓存。

票据仅存于服务进程内存，部署时将同一设备的两次请求路由到同一进程。反向代理须关闭该语音路由的响应缓冲和缓存。禁止记录请求正文、凭据或票据。
