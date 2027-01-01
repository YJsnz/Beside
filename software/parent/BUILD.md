# 家长端工程与联调

本目录是独立 HarmonyOS Stage 工程，包名为 `com.beside.parent`。使用 DevEco Studio 打开本目录。首页、绘本库、周报采用演示稿的蓝橙卡片样式，默认使用本地模拟数据。模拟刷书、切换讲解、提问和结束阅读均可离线操作。大象巴巴尚未审核，无法开读。模拟数据保存在页面内，应用重启后重置。

## 构建与测试

使用支持 HarmonyOS 26.0.0 SDK 的 DevEco Studio。Windows 命令示例如下，安装路径按本机调整。

```powershell
$env:DEVECO_SDK_HOME = 'D:/DevEco Studio/sdk'
$env:JAVA_HOME = 'D:/DevEco Studio/jbr'
$env:PATH = 'D:/DevEco Studio/tools/node;' + $env:JAVA_HOME + '/bin;' + $env:PATH
Set-Location software/parent
& 'D:/DevEco Studio/tools/hvigor/bin/hvigorw.bat' assembleHap --no-daemon
node --experimental-strip-types --test tests/demo-state.test.mjs
```

测试需要 Node 22.6 及以上版本。未配置签名时生成 unsigned HAP。真机安装前在 DevEco 中配置自己的调试签名，签名材料不提交仓库。构建输出位于 `entry/build/`，已被 Git 忽略。

## 联调

正式账号的「模拟孩子提问」可选择绘本和段落，生成或重新生成带模拟标记的问法及参考回答。切换孩子、书版或段落时清除旧结果。请求仅使用家长授权范围内的段落，结果不写入真实阅读记录。

首页的「正式账号」连接 FastAPI 家长登录、授权看板和家庭计划接口。登录后可切换授权孩子、查看周报和阅读历史，从公开绘本库选择开始和结束日期并创建全书计划，计划列表显示保存的日期和修订。服务按 UTC 周一划分周报。看板每 15 秒刷新，退出时请求注销，密码和令牌仅保留在运行内存。

本机联调可将鸿蒙设备的 8000 端口反向映射到服务的 8000 端口。服务启动和迁移见[后端说明](../server/architecture.md)。公网使用 HTTPS。原型演示入口与正式账号隔离。

首页打开「连接设置」，输入服务基址和家长角色令牌。默认地址为 `http://127.0.0.1:8765`，令牌只在当前页面运行期间保留。支持 HTTPS 和本机 HTTP，禁止向公网明文地址发送令牌。连接后每 3 秒读取状态。失败时保留最近一次状态并提示，恢复后自动刷新。切换回本地模拟可继续离线体验。

服务接口为 `GET /demo/state` 和 `POST /demo/action`，使用 `Authorization: Bearer <令牌>`。操作体包含 `action`、`value`、`taskId`。模拟动作包括 `scan`、`qa`、`finish` 和 `version`，前三者的 value 为空字符串，版本值为童话版、科普版或互动版。服务返回完整状态。真机状态只展示，禁止模拟控制。

若通过 HDC 连接设备，可先核对设备与服务端口，再按本机 HDC 版本使用反向端口映射，将设备的 8765 端口映射到开发机的 8765 端口。开发机直接调试可使用端口转发。映射结束后清理对应规则。设备安装、授权及实际端口映射需在可用设备上验证。
