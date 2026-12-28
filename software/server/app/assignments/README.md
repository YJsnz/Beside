# 教学分配

[所属模块](../README.md) · `assignments`

维护班级任务修订、个人分配与进度查询。

**验收目标**　教师查询不会包含学生家庭计划和自由阅读。

## 任务发布

教师通过 `POST /v1/teacher/tasks` 提交 classId、packId、requestKey，可选 childIds、segmentIds 和 dueDate（YYYY-MM-DD）。缺省选择有效授权学生和全书。服务端在事务中核对班级、出版许可、学生授权及片段；同一请求键重复提交相同内容返回原任务，内容变化返回冲突。截止日期随修订保存，完成条件为所选片段全部读完。

教师通过 `POST /v1/teacher/tasks/{task_id}/cancel` 撤销本班任务。撤销幂等，停止后续授权分发，个人分配和已读历史保留。看板只显示当前教师仍获授权的记录。
