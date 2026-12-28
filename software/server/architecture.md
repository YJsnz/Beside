# 后端与数据库设计

[双端正式服务联调步骤](../../docs/formal-app-integration.md)

[角色与绑定](relationships.md) · [接口与同步](../../contracts/README.md) · [业务规则](README.md)

## 首版部署

机器人、家长鸿蒙 App、教师鸿蒙 App 分别主动访问同一服务端。部署一个 FastAPI 应用和一个同代码库的后台进程，先用单个实时网关。PostgreSQL 保存关系、事件、权限与变更。StoryPack、源码素材和家庭语音进入分区隔离的私有对象存储，数据库只存对象键、版本和访问策略。设备 SQLite 保存离线包索引、被授权的档案、断点、同步游标和未确认事件。

- **API 与实时连接**　HTTPS 处理读写，WSS 处理在线变更提醒、心跳和短时交互。推送只让客户端刷新。服务端从已验证的账号与应用身份、设备绑定解析访问范围，不能信任客户端声称的家庭或班级。
- **后台进程**　消费待通知记录，做资源编译、下载准备、周报和过期清理。首版数据库轮询到期任务，按行锁领取、超时释放、幂等处理。后台工作与孩子正在等待的实时问答分开调度。在线网关也可轮询已提交 changes。扩容到多实例再引入跨实例分发。
- **文字模型**　通过单独的服务端适配器调用 DeepSeek V4.1 Flash，使用[官方模型别名](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)和[示例配置](config.example.json)。实时改写和追问默认关闭思考、流式接收，完整短句核对后再播，不直接透传输出。未命中知识库转真人，超时使用本地审核内容。凭据只留在后端，原始音频、儿童身份、桌面影像不进入文字请求。别名可能升级，记录服务返回的可用版本信息并定期复测。
- **应用共享**　两款鸿蒙应用共享接口类型、网络重试、资源下载、绘本查看等源码。账号系统共用，访问令牌按应用和角色区分，分别管理设备登录会话、缓存与推送。教师 App 批量上传和审核书稿遵循独立的内容权限。

## 首批数据库对象

[001_core.sql](db/001_core.sql) 是可在空 PostgreSQL 库运行的首批结构。服务产生不透明 ID，所有跨端时间按 UTC 传输。关系结束后保留历史行，新关系用新 ID。程序只允许服务端访问数据库，绝不向客户端开放数据库连接。

| 领域 | 表 | 关键约束 |
| --- | --- | --- |
| 家庭 | accounts、families、family_members、children、child_access、family_invitations、invitation_children | 同一账号同一家庭一条有效成员关系，每户至多一位管理员；成人与孩子必须同户，邀请按孩子细分。 |
| 设备 | devices、pairing_challenges、device_bindings、device_profiles | 历史绑定可多条，活动绑定最多一条；冻结或待擦除拒绝新绑定。每位儿童分别启用。 |
| 学校 | schools、classrooms、teaching、class_invites、enrollments、class_grants | 允许独立阅读班。孩子在同班最多一条申请中或生效的关系，授权按入班批次和用途区分。 |
| 任务 | story_packs、tasks、task_revisions、assignments、deliveries | 书包和任务版本固定。个人分配关联同班、同一孩子的入班记录和任务反馈授权。每台可用设备独立回执。 |
| 阅读 | reading_sessions、reading_events | 自由阅读允许没有任务。有任务时校验孩子和内容版本一致。事件按设备和事件 ID 去重，并限制会话序号唯一。 |
| 同步 | sync_heads、changes、notification_outbox | 为账号应用范围或绑定批次分配独立游标。通知仅存资源引用，实际读取再检查权限。 |

教师任务列表基于 teaching_progress 视图，查询必须增加已认证教师账号和所选班级条件。视图排除失效任教关系、退班、取消任务和失效授权。名单所需的班内称呼通过班级接口单独提供，不能直接把家庭档案序列化给老师。

设备凭据由 [credentials.py](app/devices/credentials.py) 校验。003 迁移保存随机令牌摘要、绑定、有效期和撤销时间。每次认证重查设备状态与有效绑定。签发仅供受信任的服务端配对流程调用，原令牌只返回一次。

### 必须在服务事务中完成的检查

1. **配对与解绑**　按设备加锁，校验出厂凭据、私有挑战、绑定状态、申请人的管理员关系、有效期与尝试次数。本机确认时一次消费挑战并插入绑定。解绑时同一事务设置 wipe_pending 或 lost 并结束绑定和档案授权，停用旧令牌。设备完成清理并核验后才能恢复 ready。数据库还用[唯一部分索引](https://www.postgresql.org/docs/current/indexes-partial.html)防止并发重复归属。
2. **家庭与教学**　接受邀请时重查接收人、过期、撤销、审批人及监护资格。锁定家庭和儿童，防止最后一位管理员或监护人被移除。班主任通过申请才激活入班和相应授权。撤回先失效旧授权，重新许可创建新 ID，保留之前的内容不可见，除非明确重新分享。过期项先关闭再建新授权。
3. **发布与投递**　锁定任务并比较预期修订号。验证任教、内容许可、有效入班和反馈许可后，写入不可变修订、个人分配、多设备投递、变更与通知。发布重试使用幂等键。已取消任务不能由晚到的设备回执恢复。
4. **事件上报**　逐项比对凭据对应的 deviceId、bindingId、profileId、childId、任务、书包和有效许可。依赖的会话未到时要求重传开读事件。唯一键冲突时比较规范化业务字段，相同回已重复，内容不同返回冲突并隔离。按连续序号更新汇总，缺口补齐前不把旧进度覆盖新状态。任务完成用带前置状态的条件更新，只有首次变更才通知。教师投递另查当前授权，不仅按采集时间判断。
5. **变更与通知**　按固定顺序锁定受影响范围，递增 sync_heads.last_cursor 并在同一事务写 changes 和 notification_outbox。客户端可以多次收到相同通知。各安装实例独立保存游标，不能因爸爸已读就跳过妈妈的同步。丢失历史时取授权快照并删除失效本地资源。
6. **隔离**　数据库的外键和视图只负责部分约束。服务层还要校验操作人、实时关系、资源所有权、角色资格和用途。设备凭据或儿童档案被撤销后，要同时处理长连接、对象访问和排队数据。默认拒绝未授权操作，日志不写原音和验证码。

## 后续迁移边界

本轮 SQL 聚焦绑定、任务、阅读和同步。以下表是后续 API 开发的设计目标，还未建表。

**M1.1 优先补家庭计划。** 现有 tasks、assignments 和 deliveries 都依赖班级教学关系，不能直接表示家庭计划。保留现有班级约束，新建家庭计划及投递关系。reading_sessions 增加可空的家庭计划和修订引用，要求二者同时有值或同时为空。与 assignment_id 至多选一种，两者都空表示自由阅读。复合外键核对孩子与书包版本，投递还需对应有效的设备档案。现有 teaching_progress 只读取班级分配。

| 模块 | 拟建表及关键关系 |
| --- | --- |
| 账号和审计 | app_sessions、device_credentials、teacher_verifications、audit_log、idempotency_keys。凭据仅存受保护的引用或摘要，审计记录操作者、对象、动作与时间。 |
| 家庭计划 | family_plans 关联家庭、孩子、创建监护关系。family_plan_revisions 固定书包、页段、起止日期和完成规则。family_plan_deliveries 按修订与设备档案去重，取消时停投递，保留原修订历史。 |
| 私有制包 | pack_ownership、pack_grants 记录书包归属和可用对象。私有版本用独立标识，所属家庭与授权范围由服务端校验。制作草稿与可下载版本隔离。 |
| 家长助手和推荐 | assistant_sessions、assistant_turns 按家庭、监护人及孩子隔离。plan_suggestions 仅保存建议，确认时校验来源和权限并幂等创建家庭计划。 |
| 答疑与内容 | questions 按源事件唯一，question_deliveries 分开记录家庭和指定班级接收范围及授权版本，answer_drafts、reviews、knowledge_revisions 记录补答和审核。 |
| 家校留言 | school_threads 关联个人班级分配或授权问题投递，school_messages、thread_reads 保存双方讨论和已读位置。 |
| 资源和家庭媒体 | pack_assets、checkpoints、consents、media_assets、family_messages、recitation_summaries。授权按用途、对象、接收范围、时效和版本检查。 |
| 教学与成长 | level_changes、weekly_reports、reminders、memory_nodes、shared_excerpts、class_plans。共享副本与个人记录分离，编排按引用重新校验。 |

## 验证

在一次性空库中依次执行下列脚本，第二个脚本成功后回滚样例数据。测试使用固定 ID，不用于线上库。

```powershell
psql -X -v ON_ERROR_STOP=1 -d beside_test -f software/server/db/001_core.sql
psql -X -v ON_ERROR_STOP=1 -d beside_test -f lab/database/check_core.sql
```

已用 PGlite 0.6.3 的 PostgreSQL 19.0 内存实例验证 27 张表和教师进度视图，连续执行两次[约束测试](../../lab/database/check_core.sql)。未验证真实并发、生产数据库部署、认证、推送、真实模型或真机通信。
