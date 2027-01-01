# 安全主题学习记录

可信内容维护流程在核对主题内容后，将标题、摘要、版本和审核引用写入
`safety_topics`。新版本使用新修订号，撤回时填写 `withdrawn_at`。
当前没有自动公开的内置课程。未审核内容不得写入发布表。

设备使用设备凭据调用 `GET /v1/device/safety-topics` 获取有效主题。
孩子完成学习并明确确认后，向 `POST /v1/device/safety-completions` 提交
`profileId`、`topicId`、`revision` 和稳定的 `clientId`。
服务核对当前设备绑定、儿童档案和主题版本。相同请求重试返回同一编号，
同一编号对应不同主题时拒绝。完成时间取服务端接收时间。
记录表示设备报告的完成情况，不能证明孩子掌握了知识。

家长通过 `GET /v1/children/{child_id}/safety-history?from=YYYY-MM-DD&to=YYYY-MM-DD`
查询 UTC 日期范围内的记录。续页使用 `before=nextBefore`。
主题撤回后不能新增记录，已有完成记录保留对应的历史版本。
设备端界面和离线补传需独立接入与验收。

## 消息风险提示

`message_risk.classify_message` 对调用方已合法取得的单条消息做本地规则提示，仅返回风险类别。它不保存、转发或阻断消息，也不验证平台接入权限。结果需要人工判断，引用对话可能误报，隐晦索财可能漏报。平台权限与实际拦截分别验证。

运行 `python -B -m unittest discover -s tests -p test_message_risk.py -v` 可用合成消息检查索财、催转账、凭据和正常对话的混淆矩阵。样本仅用于回归，不能代表真实场景准确率。
