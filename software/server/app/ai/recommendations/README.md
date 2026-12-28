# 选书推荐

[所属模块](../README.md) · `recommendations`

仅在候选书目内给出理由和待确认计划草稿。

**验收目标**　无候选书时不虚构版本或直接写计划。

## 候选书库

`GET /v1/children/{child_id}/recommendations/catalog` 仅向当前监护人返回
已发布、未过期且属于公共或该家庭范围的版本。读取前校验清单摘要。
候选包含书包编号、类别、音频段落总时长和该孩子的阅读次数与最近时间。
无法核对完整音频段落时，时长为空，后续计划生成需排除此类版本。
当前接口按版本编号最多返回 500 项。

## 推荐草稿

`POST /v1/children/{child_id}/recommendations/drafts` 接受 `requestId`、
`startDate`、`endDate` 和 `dailyMinutes`。日期从 UTC 当日开始，最多覆盖 30 天，
每日上限为 1 至 120 分钟。按书中片段顺序检查每日容量。
候选按阅读次数和时长预筛，模型只能从至多 30 个有效版本中选取至多三个。
理由根据实际阅读次数生成。相同请求重试返回同一批草稿，内容变化返回冲突。
没有合适候选时返回空列表。生成草稿不会创建家庭计划。

## 家长确认

`GET /v1/children/{child_id}/recommendations/drafts` 返回当前监护人的最近一批草稿，
过滤已失效或撤权版本。`POST .../recommendations/{id}/confirm` 接受有序的
`segmentIds`、`startDate`、`endDate`、`dailyMinutes`，重新检查权限、日期和每日容量，
在同一事务内创建 P01 计划。相同内容重试返回原计划，修改已确认内容返回冲突。
`POST .../recommendations/{id}/discard` 放弃草稿且不创建计划，重复放弃安全。
每日分钟数用于确认时的容量检查，P01 计划保存所选段落及起止日期。
