# 设备同步

[所属模块](../README.md) · `sync`

拉取变更、更新授权、补传事件及上报设备回执。

**验收目标**　重复补传不会增加阅读时长或复活已撤销的权限。

`SyncReplica` 按绑定范围保存变更游标和授权元数据。应用失败时事务回滚，快照替换不触碰阅读事件日志。调用方使用缓存前须查询当前授权，协议见[设备变更页](../../../contracts/device-sync.md)。

`ChangePullClient.pull_once()` 通过 HTTPS 拉取一页，收到游标过期响应后请求快照。接口目前按协议草案使用，需服务端实现后进行真实联调。

`RealtimeSync.tick()` 驱动 WSS 心跳、重连和变更通知。连接与重连后先调用注入的 `pull` 补拉并复核权限，通知仅提示刷新。`last_sync` 为最近成功补拉的单调时钟值。WSS 依赖见 `requirements.txt`，连接要求 TLS 校验并禁用重定向。协议消息仅含 `type`，取 `heartbeat` 或 `changed`。

`SyncCoordinator` 在长连接失效时定期通过 HTTPS 补拉，默认间隔 30 秒。关键操作前调用 `request_refresh()`，由同步线程执行 `tick()`。注入的 `pull` 必须完成全部分页和权限复核后才返回。失败不会更新最近同步时间。设备使用缓存时仍须核验其授权。
