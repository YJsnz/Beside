# 讨论期演示与测试归档

[项目首页](../README.md) · [正式验收计划](../tests/README.md)

以下资料用于回看设计过程，页面使用虚构数据。可直接用浏览器打开下表中的 HTML。保留整个目录即可使用相对路径，不需要部署服务器。

| 内容 | 入口 | 可以验证什么 |
| --- | --- | --- |
| 家长端和教师端 | [双端原型](apps/preview.html) · [操作说明](apps/README.md) | 两端留言、模拟任务发布和撤回问题授权。保留与样书目录的相对位置 |
| 《小舟等风》 | [离线试听](storypack/boat/preview.html) · [样包与重建](storypack/README.md) | 三页样书、合成语音、问答和预设追问分支 |
| 一次伴读 | [七步情景演示](visuals/reading-preview.html) · [原始片段](visuals/reading-flow.html) | 切换教师答疑授权，观察家庭、机器人和老师各自收到的内容 |
| 桌面机器人 | [镜头摆位试算](visuals/desk-robot-test.html) · [原始片段](visuals/desk-robot.html) | 拖动参数观察理论取景范围。尺寸和视场仍需真机测量 |
| 联调过程 | [演练脚本](scenarios/README.md) · [离线事件 JSON](scenarios/question.unanswered.json) | 断网、重复上报、补答与撤回的预期结果 |
| 首批数据库约束 | [测试 SQL](database/check_core.sql) · [空库执行方法](../software/server/architecture.md#验证) | 在一次性空库执行正式基线后运行，脚本回滚示例数据 |

visuals 中的两个原始片段依赖原可视化宿主的样式，日常浏览使用对应的完整演示页面。[流程检查截图](visuals/reading-check.png)仅用于对照。演示、测试数据和生成物不参与正式打包、数据库迁移或客户部署。
