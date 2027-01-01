# 动态追问

[所属模块](../README.md) · `followup`

根据主问题、当前回答和已有提示组织下一轮。

**验收目标**　孩子选择跳过后迟到的回答无效。

## 模拟问法

`generate_simulated_questions` 接收已授权的书版、段落编号和文本模型适配器。仅向模型发送选定段落，校验原文引用与书版，返回带 `simulated` 标记的临时结果。模型失败或超时可重试，取消会向上游传播。

`POST /v1/children/{child_id}/simulated-questions` 接收家长 Bearer 凭据及 `packId`、`segmentId`。服务复核监护关系、发布权限和书版摘要，模型返回后再次校验。响应含 `simulated` 和 `items`，失败可重试。仅将选定段落发送给配置的模型。

结果不写入真实问题、阅读记录、报告或教学分层，家长页面应明确展示模拟标记。家长页面接入仍待 R05-02 验收。
