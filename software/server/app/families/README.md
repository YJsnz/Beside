# 家庭创建与监护关系

`service.create_family` 在一个事务中创建家庭、管理员成员、首个孩子及其监护权限。相同账号和幂等键重试相同内容返回原编号，内容不同返回冲突。幂等记录保留创建结果。

| 接口 | 输入与行为 |
| --- | --- |
| POST /v1/families | parent Bearer 会话、Idempotency-Key、family_label、child_nickname |
| DELETE /v1/families/{family_id}/children/{child_id}/guardians/{member_id} | 当前孩子的有效监护人可移除指定监护关系，最后一位不可移除 |

接口在事务内锁定账号与会话后重新鉴权。移除关系不会删除家庭成员或其他孩子的权限。迁移 007 增加幂等表及监护关系保护，成员和授权身份字段不可转移。账号禁用仍可执行，家庭恢复与管理员移交由后续业务处理。

在隔离 PostgreSQL 中设置 BESIDE_TEST_DATABASE_URL 后运行 `python -m unittest discover -s tests -p test_family_creation.py`。
## 添加孩子

`POST /v1/families/{family_id}/children` 接受家长会话、`Idempotency-Key` 和 `child_nickname`。仅当前家庭管理员可创建儿童及其监护关系。相同账号、家庭和请求键重试返回同一档案，内容变化返回 409。撤销的监护权限不会因重试而恢复。
