# 后端部署

[所属模块](../README.md) · `server`

维护 API、后台进程、数据库迁移与健康检查。

**验收目标**　验证旧版客户端同步和发布后的健康状态。

完成数据库迁移后，在 `software/server` 下分别启动 API 和通知消费者。
消费者使用与 API 相同的 `DATABASE_URL` 环境配置，运行 `python -m app.worker`。
`python -m app.worker --once` 可检查一条待处理记录。多进程可以并行领取，
收件箱写入和终态更新在同一事务完成。外部推送尚需单独配置适配器。
