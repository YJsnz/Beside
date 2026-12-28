# APP-03 隔离演示桥接

本目录提供 Python 标准库 HTTP 服务和 K1 适配器。服务只监听 `127.0.0.1`，使用独立 SQLite 文件，不连接正式后端。演示账号固定为一个家长、一个教师和一台设备。任务重新发布后产生新 ID，旧任务事件不能更新新任务。

## 启动

在仓库根目录执行以下命令。Windows 可用 `py -3`，Linux 可用 `python3`。

```powershell
py -3 -m lab.apps.bridge.service --database beside-demo-sim.sqlite3
```

默认是模拟模式，教师发布后，家长依次执行 scan、qa、finish。阅读秒数根据实际经过的时间计算，按本地星期汇总。服务启动时向本地终端输出随机生成的角色令牌。也可分别设置 `BESIDE_DEMO_PARENT_TOKEN`、`BESIDE_DEMO_TEACHER_TOKEN`、`BESIDE_DEMO_DEVICE_TOKEN`，三者必须不同。不要将令牌写入仓库或日志。

真机模式使用单独的数据库，并只允许发布池塘纸船的童话版。

```powershell
py -3 -m lab.apps.bridge.service --hardware --database beside-demo-hw.sqlite3
```

设备端需配置同一设备令牌，并通过已有 SSH 回环转发访问服务。完成发布后，在有 PN532、音频设备及识别模型的 K1 上运行以下命令。模型路径和声卡名称使用板端实际配置。

```sh
python3 -m lab.apps.bridge.k1_adapter --run --model /path/to/model --device plughw:CARD=Device,DEV=0
```

如使用本地授权童声包，可指定私有包及现场调校的监听阈值。包仅在板端读取，不上传。

```sh
python3 -m lab.apps.bridge.k1_adapter --run --model /path/to/model --device plughw:CARD=Device,DEV=0 --prepared-pack /path/to/pond-child-v2-test.zip --monitor-floor 800 --monitor-multiplier 1.8
```

适配器调用现有 `lab.voice.full_reading_check.run`，等待实际 NFC 贴卡，采集阅读进度和已播放的回答，正常读完才发送结束。输出不含转写。令牌通过 `BESIDE_DEMO_DEVICE_TOKEN` 环境变量传入。设备每五秒发送状态查询，服务在十五秒内没有设备请求时显示离线。适配器把事件先写入本地队列，网络恢复后按原编号重试。可用以下命令单独重试，任务过期或被拒绝的记录保留在本地供检查。

```sh
python3 -m lab.apps.bridge.k1_adapter --flush-task TASK_ID
```

## 接口

所有请求携带 `Authorization: Bearer TOKEN`。请求体为 JSON。角色令牌由各端独立使用。

- `GET /demo/state` 返回 online、book、phase、seconds、questions、events、days、completed、total、version、taskId、hardware。seconds 为当前任务累计秒数，days 为当前周跨任务汇总，按周一至周日排列，单位为秒。phase 为 idle、assigned、reading、finished。
- `POST /demo/action` 接受 action、value、taskId。教师使用 publish，value 为书名。家长使用 version，value 为童话版、科普版或互动版。模拟模式下家长还可使用 scan、qa、finish，value 为空字符串。发布时携带当前 taskId，首次为空。
- `POST /demo/device-event` 仅真机设备令牌可用，接受 taskId、eventId、type、seconds、day。编号均为 32 位小写十六进制 UUID，type 为 open、progress、question、end，seconds 为本次累计整秒，day 为 0 至 6。相同事件重放不会重复计数，编号冲突、旧任务和倒退进度均被拒绝。

服务不接受录音、卡片 UID、问答文本或附加字段。接口是本机隔离演示用途，跨机器访问须通过受控隧道。模拟流程不证明硬件可用，真实 NFC、声卡和识别效果需要 APP-04 真机验证。

## 验证

```powershell
py -3 -B -m unittest discover -s tests -p test_app_bridge.py -v
```

测试覆盖角色权限、未审核书目、任务隔离、跨日模拟计时、设备在线状态、事件去重、乱序拒绝、隐私字段拒绝以及丢响应后的队列重试。测试不打开 NFC 或音频设备。
