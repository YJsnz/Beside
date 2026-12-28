# 家庭互动

[所属模块](../README.md) · `family_interaction`

管理亲子脚本、朗读摘要、媒体许可和语音留言。

**验收目标**　未获许可时不返回录音或播放地址。

## 每日阅读提醒上限

监护人通过 `GET /v1/children/{child}/daily-reading-limit` 查看设置和当日有效阅读时长，
通过同一路径 PUT 提交 `limitMinutes`、`timeZone`、`expectedRevision`。
上限可为 1–1440 分钟或 null 以关闭提醒。重复保存相同设置可重试，过期修改返回冲突。
设备通过 `GET /v1/device/profiles/{profile}/daily-reading-limit` 获取对应孩子设置。
服务按有效进度累计值的增量统计，忽略提问和覆盖事件。跨午夜的增量归入事件发生日，
因此未同步或跨午夜的进度存在短时偏差。上限只用于提醒，不锁定阅读。

## 家庭语音分享

监护人通过 `GET /v1/children/{child}/family-voice/grants` 查看当前接收成员及分用途许可，
通过 `PUT .../grants/{member}/{purpose}` 提交 `{"enabled":true|false}`。
用途为 `family_voice` 或 `question_audio`，仅授权对应孩子当前家庭成员。
设备读取 `GET /v1/device/profiles/{profile}/family-voice/grants` 后，在孩子明确同意后向
`PUT .../grants/{grant}/sessions/{session}/shares/{action}` 发送最长 10 秒的 WAV。
同一授权、会话和动作编号重试须使用相同音频。只接受已结束的对应设备阅读会话。

接收成员通过 `GET /v1/children/{child}/family-voice/shares` 查看自己的消息，
通过 `/{id}/audio` 获取音频。每次读取重新核对成员、监护人及用途许可。
撤回清除对应音频，重新授权产生新编号，旧地址不能恢复。

## 教师任务页段练习

监护人通过 `GET /v1/children/{child_id}/task-practice` 查看当前孩子仍获授权的
教师任务及其指定页段。每项包含任务分配编号、朗读或背诵类型、页段原文和该监护人
已保存的选择。通过 `PUT /v1/children/{child_id}/task-practice/{assignment_id}`
提交 `expectedRevision` 与按原书顺序排列的 `segmentIds`，每次最多 50 段。
初次版本为 0，保存后递增。重复提交相同选择返回原版本，过期修改返回 409。
服务重新核对孩子关系、班级授权、任务状态和书包版本，拒绝范围外页段与额外文本。
撤权或取消任务后不再展示或接受选择。选择按监护人和任务分配分别保存。

## 朗读摘要和短录音

设备凭据可向 `PUT /v1/device/profiles/{profile}/reading-practice/{session}/{segment}/summary`
提交完成度、文字速率、关键词、低置信范围、重读及停顿次数。服务核对当前孩子、
任务页段和书版，摘要不包含音频。监护人通过
`GET /v1/children/{child}/reading-practice/reports` 查看摘要和本人授权状态。

监护人对具体会话页段通过 `POST /v1/children/{child}/reading-practice/{session}/consents`
提交 `segmentId`，可选 `maxSeconds` 默认为 10，范围为 1–10 秒。
设备通过 `GET /v1/device/profiles/{profile}/reading-practice/consents` 获取待采集授权，
响应包含绑定的书包、任务和原句，用于设备在采集前核对并提示跟读。
再向同一路径下的 `/{id}/audio` 上传 16 kHz 单声道 16 位 PCM WAV。
服务限制文件大小和实际帧数，存储时去除附加元数据。
监护人通过 `GET /v1/children/{child}/reading-practice/consents/{id}/audio` 获取音频，
通过同一路径去掉 `/audio` 并使用 DELETE 撤回。撤回立即清除音频并拒绝后续访问。
关系或班级授权失效时同样拒绝访问。录音只可在获得单独授权后采集。

当前隔离实现使用 PostgreSQL 私有字段保存短片段。生产部署需配置数据库加密、
备份保留与清除策略，并通过 HTTPS 访问。设备采集仅在明确发起且授权有效时运行。

监护人可向 `PUT /v1/children/{child}/reading-practice/reports/{session}/{segment}/replies/{key}`
发送本人主动录制的 WAV 回复，重复请求须使用相同内容。服务仅向该孩子当前绑定的
设备投递。设备从 `/v1/device/profiles/{profile}/reading-practice/replies` 获取待办，
读取 `/{id}/audio` 后通过 `/{id}/receipt` 分别报告 delivered、played 或 interrupted。
监护人通过 `/v1/children/{child}/reading-practice/replies/{id}` 查询状态或撤回。
撤回后清除音频，拒绝后续下载。已送达数量包含已播放和中断的设备。

## 亲子脚本

监护人通过 `POST /v1/children/{child_id}/family-reading/script` 提交
`packId` 和按原书顺序排列的 `segmentIds`，每次选择 1–50 个片段。
服务重新校验孩子关系、书包范围和清单完整性，按片段返回问题、提示和参考答案。
优先使用仍有效且与原文一致的审核知识。没有可用知识时提供基于该段原文的开放问题。
脚本生成不会写入阅读事实或创建工单。

家长端可创建、列出并继续自己的共读会话。通过
`/v1/children/{child_id}/family-reading/sessions` 创建或列出会话，
在会话路径下读取详情、向 `/answers` 提交本轮口答要点或文字及反馈，
或通过 `/exit` 退出。创建和答复使用客户端请求标识去重。
每次读取和答复重新校验权限与脚本，审核知识变化后旧脚本不可继续使用。
共读答复独立保存，不写入设备独立阅读事件。

## 历史鼓励

监护人通过 `POST /v1/children/{child_id}/history-encouragements` 提交
`kind`、`sourceId`、`phrase`、`requestKey`。类型为 `reading`、
`discussion` 或 `safety`，短句从服务端提供的三种固定鼓励中选择。
请求绑定当前孩子和原记录，重复请求返回同一编号。设备离线时保持待送达。
监护人通过同一路径下的 `/{id}` 查询各设备待送达、已播放或中断数量。

设备使用凭据从 `GET /v1/device/profiles/{profile_id}/history-encouragements`
获取当前仍获准的短句，实际播放后向 `/{id}/receipt` 提交
`outcome`，取值为 `played` 或 `interrupted`。服务重新检查来源和监护关系，
撤权后停止下发和回执。设备播放及本地重试需单独接入和验收。

周报的 `familyReading` 单独汇总当前监护人已完成或退出的共读，
按 UTC 结束时间归周，包含答复反馈分布和最近记录入口。
陪伴成员不返回该私有统计。独立阅读时长、提问和分类统计保持原口径。

## 每日阅读上限

监护人可读取和修改孩子的每日分钟上限与时区，使用版本号检测并发修改，空值表示关闭。
设备接口 `GET /v1/device/profiles/{profile_id}/daily-reading-limit` 返回当前当地日期、
有效毫秒数、该档案各会话当日增量和 24 小时许可截止时间。时长来自连续校验通过的阅读事件，
按事件发生日期归日。服务端再次检查设备与档案的授权关系。

## 长期未读

设备在授权同步后报告当天在线观察和日志是否完成对账。服务仅将每台当前有效设备均有在线记录、
且在次日完成对账的日期纳入未读统计。未知日期中断连续计数，任何有效阅读增量立即重置计数。
监护人可查询计数并设置 1 至 30 天阈值。时区沿用每日阅读设置，默认上海时区。
通知消费者每分钟检查已确认的连续未读。同一孩子在最近一次有效阅读日期之后的周期内，
每位获准监护人只收到一条站内记录。恢复阅读后再次达到阈值可生成新记录，打开时重新核权。
