# 设备变更页协议草案

设备通过 `GET /v1/changes?cursor=…` 以当前绑定范围拉取变更。游标过期返回 410，设备以原游标和 `snapshot=1` 请求完整快照。服务端须根据当前凭据确定 `scope`，不得信任客户端声明的范围。版本 1 的页包含 `version`、`scope`、`mode`、`fromCursor`、`nextCursor`、`changes`。

`delta` 中每项含 `kind`、`id`、`value`，空值表示撤销。`snapshot` 包含完整当前授权集合，设备原子替换元数据。支持的类型为 `grant`、`plan`、`pack`、`answer`、`reminder`、`permission`。同页同一对象只能出现一次，单页最多 1000 项。游标为不透明字符串，首次请求使用空游标。快照也须携带客户端当前游标，避免覆盖较新的本地状态。

设备在同一事务内应用变更并推进游标。未确认的阅读事件保存在独立日志表中。业务使用缓存前须重新查询当前授权，补传前须先完成撤销检查。此文档定义设备侧待联调协议，服务端接口和分页快照仍需实现。

## 提醒交付

设备端当前约定 `reminder` 值包含 `profileId`、`status`（`pending` 或 `completed`）、`dueAtMs`、`expiresAtMs` 和 `audioId`。时间使用 UTC Unix 毫秒。变更项 ID 是不可复用的交付 ID。服务端实现时须校验接收人和音频许可，并按交付 ID 幂等接收 `played` 或 `interrupted` 回执。设备在重连完成权限同步和进度补传后才检查提醒。播放开始前记录交付，异常退出后报告中断并避免自动重播。实际音频由获许可的本地资源提供。
