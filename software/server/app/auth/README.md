# 账号与应用会话

账号使用已有 `accounts.auth_subject` 和本地密码登录。可信服务端通过 `passwords.set_account_password` 为已有账号设置或轮换密码。此函数不创建账号，也不对公网开放。首次账号开通流程由后续家庭业务接入。

| 接口 | 行为 |
| --- | --- |
| POST /v1/auth/{application}/login | 接收 auth_subject 和 password，返回 token、application、expires_at |
| GET /v1/auth/{application}/session | 使用 Authorization: Bearer 令牌查询当前会话 |
| POST /v1/auth/{application}/logout | 撤销当前应用的会话 |

application 仅允许 parent 和 teacher。登录不授予家庭或教师权限，业务接口仍需检查有效关系。令牌仅返回一次，数据库保存摘要。密码轮换和账号禁用会使旧会话失效。登录失败按应用与账号限速。生产部署必须使用 HTTPS，令牌和密码不得写入日志。

数据库迁移为 006。设置隔离库的 BESIDE_TEST_DATABASE_URL 后运行 `python -m unittest discover -s tests -p test_app_sessions.py`。未设置时数据库测试会跳过。
