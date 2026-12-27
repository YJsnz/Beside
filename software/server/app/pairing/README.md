# 设备配对挑战

可信运维流程为已有设备调用 `credentials.issue_factory_credential`，仅一次取得原始出厂凭据。数据库保存摘要，设备编号和 bootstrap_ref 不能用于认证。可按凭据或设备撤销出厂凭据。

服务端设置至少 32 字节的随机 `PAIRING_CODE_HMAC_KEY`。部署时通过秘密配置注入，禁止写入仓库和日志。POST /v1/pairings 使用出厂 Bearer 凭据，返回一次性八位短码、挑战编号、到期时间与私有确认令牌。设备本地播报短码，保管私有令牌。挑战有效期两分钟，每设备五分钟最多签发五次。重新签发会使旧挑战失效。

`service.claim_pairing_code` 供后续家庭认领流程在验证家长会话后调用，核对有效家庭管理员，失败计数必须提交。达到五次后挑战失效。成功认领不会创建设备绑定，后续仍需本机确认。

隔离数据库设置 BESIDE_TEST_DATABASE_URL 后运行 `python -m unittest discover -s tests -p test_pairing_challenges.py`。


## 家长认领与设备确认

POST /v1/pairings/claim 使用 parent 会话，提交 family_id、device_id、code。服务端重新校验家庭管理员并提交错误次数。成功只记录认领。

设备在本机确认键触发后，使用出厂凭据调用 POST /v1/pairings/{challenge_id}/confirm，提交 confirmation_token。服务端原子建立绑定和设备凭据。响应中的 device_token 由设备安全保存，重试同一挑战可取回同一有效凭据。撤销或解绑后不能重放。凭据不写日志。

运行 `python -m unittest discover -s tests -p test_pairing_confirmation.py` 验证确认、并发、重试和撤销。数据库测试需要 BESIDE_TEST_DATABASE_URL。
