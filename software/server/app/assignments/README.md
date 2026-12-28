# 教学分配

[所属模块](../README.md) · `assignments`

维护班级任务修订、个人分配与进度查询。

**验收目标**　教师查询不会包含学生家庭计划和自由阅读。

## 分层目标

当前任教教师可通过 `GET /v1/teacher/classes/{class_id}/tiers` 查看档位，
通过 `PUT .../tiers/{basic|advanced|high}` 保存 `expectedRevision`、`difficulty`、
`targetMinutes` 和 `questionCount`。新档位版本为 0，更新需匹配当前版本。
发布任务可同时提交 `tier` 和 `tierRevision`，服务端保存当时的档位目标快照。
后续修改档位不会改变已发布任务，任务修订保留原快照。目标值用于教学配置，
实际阅读完成条件仍由所选页段决定。

`GET /v1/teacher/tasks/{task_id}/revisions/{revision}/evidence` 返回当前任教且
反馈许可仍有效的个人分配汇总，包含有效时长、提问次数、完成状态、会话数、
任务难度快照及绘本类别。未配置难度或未审核类别明确显示未知。
数据按任务修订隔离，撤回授权后不再返回对应分配。

`GET .../revisions/{revision}/tier-advice` 返回建议档位、理由和样本量，
不会修改任务或分组。仅统计有结束且无无效序列的会话的授权分配，每个分配计一个样本。
少于三个样本或没有原档位时保留原档。完成比例达到 80% 且平均提问达到目标时建议上调，
低于 40% 时建议下调，其余保留。该规则是教师参考线，需人工判断。

`POST /v1/teacher/tasks/{task_id}/groups` 接受 `requestKey`、`sourceRevision`、
`assignmentIds`、`tier`、`tierRevision`、`segmentIds` 和 `reason`。仅调整仍有授权且
尚未开始的分配，所选页段须保持原顺序且属于原分配。服务取消旧投递，创建新修订与
设备投递，保存前后档位快照及原因。同一请求重试返回原结果，档位变更或已开始时返回冲突。
`GET .../groups` 返回当前许可仍覆盖全部成员的调整历史。自动建议只读，不改人工决定。
普通任务修订保留人工分组的页段和档位。有待开始的人工分组时，更换绘本需撤销任务后重新发布，避免跨版错配。

`POST .../revisions/{revision}/capacity` 接受 `assignmentId`、`days` 和 `dailyMinutes`，
按已授权分配的有效覆盖区间计算剩余页段。已过去的日期不参与分配，日期不可重复。
响应按日返回源片段时间区间，并在 `overflow`、`overflowMs` 单列无法安排的部分。
这是计算预览，不修改已下发任务。覆盖重叠只扣除一次。

`GET/PUT .../revisions/{revision}/cycle` 查看或保存任务修订的阅读周期。
保存需要 `expectedRevision`、`startDate`、`endDate`、`dailyMinutes`，周期最多 31 天。
响应同时给出所选页段的资源时长，供教师核对。

## 任务发布

教师通过 `POST /v1/teacher/tasks` 提交 classId、packId、requestKey，可选 childIds、segmentIds 和 dueDate（YYYY-MM-DD）。缺省选择有效授权学生和全书。服务端在事务中核对班级、出版许可、学生授权及片段；同一请求键重复提交相同内容返回原任务，内容变化返回冲突。截止日期随修订保存，完成条件为所选片段全部读完。

教师通过 `POST /v1/teacher/tasks/{task_id}/cancel` 撤销本班任务。撤销幂等，停止后续授权分发，个人分配和已读历史保留。看板只显示当前教师仍获授权的记录。

通过 `PATCH /v1/teacher/tasks/{task_id}` 提交 expectedRevision、packId、segmentIds、childIds、dueDate。服务端锁定任务并检查当前修订、班级授权及出版许可。未开始的旧分配取消，所选且未开始的学生获得新修订。已开始和完成的学生保留原分配与版本。版本冲突返回 409，刷新后重新核对。

## 未读候选

`GET /v1/teacher/tasks/{task_id}/revisions/{revision}/reminder-candidates`
仅返回当前任教且仍获反馈许可的待读分配。所有有效档案均须已准备书包，
且绑定设备在最近 15 分钟确认过同步快照。已开始、完成、取消、过期、
最近 24 小时已提醒或状态未知的分配均排除。离线未上传的阅读无法提前获知，
因此发送前仍须复核，设备播放前也须核对本地进度。

## 听法规则

当前任教教师通过 `GET /v1/teacher/classes/{class_id}/narration-rules` 查看规则，
通过 `PUT .../narration-rules/{basic_pack_id}` 保存三个公开版次、细节和思考的前置条件、
启用状态及 `expectedRevision`。前置条件为空表示直接开放，细节可要求完成基础，思考可要求完成基础或细节。
服务核验同书、不同版次和页段锚点一致，规则与教学档位独立。停用保留版本和原配置。
设备同步按孩子当前有效班级授权签发听法许可。完成指定任务或完整覆盖已授权的自由听法后，
后续听法才可开放。自由听法阅读不自动完成班级任务。下载和事件上传均重新核对授权。
离线许可最长一小时，且不超过出版、设备凭据和班级许可有效期。撤销在下次同步或许可到期时生效。
