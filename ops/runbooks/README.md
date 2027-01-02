# 运维手册

[所属模块](../README.md) · `runbooks`

维护备份恢复、同步积压及设备断连排查步骤。

**验收目标**　恢复后再次核对撤回记录与资源授权。

## 数据库与资源联合恢复演练

使用与服务器版本匹配的 PostgreSQL `pg_dump` 和 `pg_restore`。默认从 PATH 查找，也可通过 `BESIDE_PG_DUMP`、`BESIDE_PG_RESTORE` 指定可执行文件。连接信息仅通过环境变量 `DATABASE_URL` 和 `BESIDE_RESTORE_DATABASE_URL` 提供。备份时另设 `BESIDE_ASSET_STORE`。所有备份与恢复资源目录必须位于仓库外。

运行 `python ops/runbooks/recovery.py backup --directory <新备份目录>`。工具使用同一个数据库快照导出数据库、登记书包版次和待审资源，并校验内容摘要。目录包含数据库归档、资源和清单。备份含儿童及家庭数据，须使用受控的加密存储和独立的完整性保护。清单内的摘要只能发现损坏，无法证明备份来源可信。

创建一个名称以 `beside_restore_` 开头的空本机数据库，设置 `BESIDE_RESTORE_DATABASE_URL`。保持 `DATABASE_URL` 指向同一来源的当前数据库，用于核对撤销和关系变化。执行 `python ops/runbooks/recovery.py restore-drill --directory <备份目录> --assets <新资源目录> --confirm-isolated`。工具拒绝非空目标，核对资源和迁移版本，报告与现库不同的旧授权数量，并禁用账号、退役密码、撤销会话和设备凭据。源库不做修改。

恢复目标始终处于隔离状态。不得直接接入在线服务。需要恢复业务时，先核对现行监护、任教、授权、撤回和资源保留记录，重新核验身份并签发新凭据和授权。若恢复中途失败，保留目标隔离，检查后由运维处置该演练库，使用新的空库重试。源库不可访问或身份不匹配时停止演练。
