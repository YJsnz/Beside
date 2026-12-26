# 本地持久化

[所属模块](../README.md) · `storage`

SQLite 保存断点、档案、资源索引和待发事件。

**验收目标**　断电恢复后，已落盘进度与待传队列保持一致。

## 阅读进度与待发事件

ProgressStore 使用 SQLite 事务同时保存断点和事件。调用 save 后可通过 get_checkpoint 查询断点，pending_events 获取未确认事件，ack 标记匹配的事件已确认。事件 ID 和会话序号用于去重，重复事件不能覆盖较新的断点。使用文件路径创建存储可在重启后恢复数据。