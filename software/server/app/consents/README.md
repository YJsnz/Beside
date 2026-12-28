# 授权记录

[所属模块](../README.md) · `consents`

按对象、用途、范围、版本和期限校验许可。

**验收目标**　撤销后迟到的事件不会恢复旧分享。

班级分享通过 `GET /v1/parent/enrollments/{id}/sharing-permissions` 查询，
通过 `PUT .../{purpose}` 提交 `enabled` 和 `expectedGrantId`。仅该孩子的监护人可管理，
提问文字、匿名班级展示和共读回放各自授权。撤回后再次允许会创建新许可编号。
任务反馈随入班关系管理。家庭语音和问题原音按接收成员另行授权。
