# 班级关系

[所属模块](../README.md) · `classrooms`

管理任教、班级邀请、入班审批与退班。

**验收目标**　退班再加入会产生新的关系与授权范围。

教师资格由可信运维在核验身份后写入 `teacher_qualifications`，撤销时设置
`revoked_at`。登录教师端不会自动授予建班资格。资格表由 017 迁移创建，公开接口不能签发资格。

教师通过 `POST /v1/teacher/classes` 创建班级，并通过
`POST /v1/teacher/classes/{id}/invite` 轮换班码。家长通过
`POST /v1/parent/enrollments` 提交孩子、班码和授权用途。班主任通过
`POST /v1/teacher/enrollments/{id}/decision` 审批。家长通过
`POST /v1/parent/enrollments/{id}/leave` 退出并撤销本次授权。再次申请生成新的关系和授权。

班主任可通过 `POST /v1/teacher/classes/{id}/teachers/invite` 邀请已核验教师账号。受邀教师通过 `POST /v1/teacher/invitations/{id}/accept` 接受后获得本班权限。邀请七天有效。班主任通过 `POST /v1/teacher/classes/{id}/teachers/{teaching_id}/end` 结束任教，旧邀请不能恢复权限。
