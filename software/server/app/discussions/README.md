# 家校讨论

每个讨论只绑定一名监护人、一名任课教师和一个个人任务或获准问题。
创建、列表和后续读写都重新检查孩子关系、任教关系及对应授权。
家长可通过 `/v1/app/parent/discussion-candidates` 查询可联系事项，
通过 `POST /v1/app/parent/discussions` 提交 `kind`、`sourceId`、`teacherId`。
同一事项和参与者重复创建返回同一讨论。
两端通过 `GET /v1/app/{role}/discussions` 查看当前仍获准的讨论。
