# 绘本答疑

[所属模块](../README.md) · `reader_qa`

依据可用页段和审核知识组织短答。

**验收目标**　没有证据时返回待补答信号。

## 动态回答

`dynamic_answer.answer_with_context` 使用配置的文本适配器，依据当前及已读原文回答。原句命中使用一次调用，改写在同一总时限内进行独立证据核验。核验失败、越界或缺少依据时转待答。服务端先重新鉴权并从可信书包构建上下文。

设备通过 `POST /v1/reader/answer` 发送 Bearer 设备凭据和 JSON。必填字段为 `profile_id`、`pack_id`、`segment_id`、`read_segment_ids`、`question_text`，可选 `assignment_id` 或 `delivery_id`，两者互斥。最多 64 个已读段编号、500 字问题和 8192 字节请求体。服务端从授权清单重建原文，在回答后再次检查权限。返回 `answered`、`pending` 或 `unavailable`，以及文本、引用编号和模型耗时。设备仍须核对当前会话后播报。接口不接收录音，已读编号来自设备报告。


## 审核知识存取

`reader_qa.reviewed_knowledge` 提供发布、撤销和检索函数，使用调用方提供的 PostgreSQL 连接，事务由调用方管理。迁移 005 保存精确书包、段落、原文、引文偏移和审核引用。发布方必须先从已校验的书包清单取得原文并确认审核权限。数据库验证引文与登记原文一致，不能独立证明首次提交的原文来自可信清单。

检索优先当前段，未命中时搜索同一书包其他段。不同答案冲突时返回澄清状态，未命中返回待补答状态。预约条目到发布时间才可检索，撤销后不能恢复，修订使用新编号。接口调用方负责身份与书包访问权限检查。

在隔离 PostgreSQL 中设置 `BESIDE_TEST_DATABASE_URL`，运行 `python -m unittest discover -s tests -p test_reviewed_knowledge.py` 验证。未配置数据库时数据库测试会跳过。

## 设备同步审核知识

`POST /v1/reader/knowledge` 接收设备凭据及 `profile_id`、`pack_id`，可选互斥的 `assignment_id` 或 `delivery_id`。服务端在同一事务中核对书包权限、已发布状态和段落原文，返回当前有效的审核条目。超出导出上限时拒绝返回不完整结果。发布与撤销仍须由可信审核流程调用内部函数。

设备 `KnowledgeCache` 按孩子、书版、包和来源隔离缓存。刷新后删除已撤销条目，权限拒绝时清空对应缓存。离线期间设备无法即时获知服务端撤销，缓存默认一小时到期，使用前仍须核对本地同步的书包权限。正文朗读可独立离线运行。
通过核验的改写响应额外携带 `answer_kind=grounded_rewrite`，并保留引用。模型核验可能误判，仍需真实问题集评估。
