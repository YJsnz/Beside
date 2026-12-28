# 家校讨论

每个讨论只绑定一名监护人、一名任课教师和一个个人任务或获准问题。
创建、列表和后续读写都重新检查孩子关系、任教关系及对应授权。
家长可通过 `/v1/app/parent/discussion-candidates` 查询可联系事项，
通过 `POST /v1/app/parent/discussions` 提交 `kind`、`sourceId`、`teacherId`。
同一事项和参与者重复创建返回同一讨论。
两端通过 `GET /v1/app/{role}/discussions` 查看当前仍获准的讨论。

家长可通过 `GET /v1/children/{child_id}/discussion-history?from=YYYY-MM-DD&to=YYYY-MM-DD`
查询该孩子在 UTC 日期范围内创建的讨论。续页使用 `before=nextBefore`。
列表仅包含书名、班级、讨论类型和最后一条消息的发送或阅读状态。
打开正文仍使用已有的讨论消息接口，服务端重新检查参与者和授权。

监护人可通过 `POST /v1/parent/enrollments/{id}/revoke-question` 撤回提问授权。
服务端立即拒绝对应问题讨论的读写，保留独立的任务授权。两端仅在内存保留讨论，
前后台切换时清理正文，前台定期重新鉴权，网络失败时清理。通知使用当前获准列表生成。
