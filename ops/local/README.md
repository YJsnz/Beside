# 开发环境

[所属模块](../README.md) · `local`

管理临时数据库、对象存储与虚构账号的初始化。

**验收目标**　开发环境不会写入生产资源。

## 本机隔离运行

安装 `software/server/requirements.txt` 后，使用仅供开发的本机 PostgreSQL 数据库。通过环境变量 `DATABASE_URL` 和 `BESIDE_ASSET_STORE` 提供连接和仓库外的资源目录。不要把连接串写入仓库或提交终端记录。工具只接受显式的本机数据库地址，拒绝仓库内的资源目录。

在项目根目录运行 `python ops/local/stack.py --confirm-isolated --migrate --port 8000`。`--migrate` 会修改所配置的数据库，首次运行或升级前确认该库为隔离开发库。之后可省略此参数。API 仅监听 `127.0.0.1`，后台运行通知消费者。前台输入 `status` 查看 API、后台心跳、资源读写和迁移校验状态，输入 `restart` 重启两个进程，输入 `stop` 停止。关闭输入流也会停止子进程。输出为不含凭据的 JSON。

该入口用于本机开发和演练，子进程输出被抑制以避免凭据进入日志。排查时使用隔离环境中的单独 API 和后台命令。Windows 终止子进程时可能中断正在执行的事务，PostgreSQL 会回滚未提交事务。生产部署仍需单独配置服务管理、日志和 HTTPS。
